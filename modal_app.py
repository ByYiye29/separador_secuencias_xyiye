"""El separador en Modal (modal.com): GPU por segundos, sin cola ni pestañas abiertas,
con un enlace FIJO para LibreTracks. Separa, analiza tempo/compás/tono/partes y crea
anuncios de la voz guía con IA, igual que los cuadernos de Kaggle.

Instalación (una vez, desde tu computadora; lo hace modal/instalar.sh):
    python3 -m pip install --user modal
    python3 -m modal setup                       # inicia sesión en tu cuenta de Modal
    python3 -m modal secret create separador STEM_API_TOKEN=<clave>
    python3 -m modal run modal_app.py::descargar # modelos al volumen (una vez, ~10 min)
    python3 -m modal deploy modal_app.py         # da el enlace https://…modal.run

En LibreTracks se pega `https://<tu-enlace>.modal.run/?token=<clave>`.

Calidad «ultra» por defecto (más modelos promediados que en Kaggle; ver STEM_QUALITY abajo).
GPU: H100 por defecto (la más rápida que vale la pena aquí: ≈6–8 veces una T4 de Kaggle, con
80 GB para tener todos los modelos cargados a la vez), con 8 núcleos y 32 GB para las partes que
no son de GPU (audio, análisis, exportar). Para otra, al desplegar:
    SEPARADOR_GPU=A10G bash modal/instalar.sh    # más barata por hora, ~3 veces más lenta
    SEPARADOR_GPU=B200 bash modal/instalar.sh    # aún más nueva; aquí apenas gana, cuesta más
Solo se paga mientras la GPU está encendida: se apaga sola tras unos minutos sin uso.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import modal

HERE = Path(__file__).resolve().parent
GPU = os.environ.get("SEPARADOR_GPU", "H100")
# Con una GPU de 80 GB caben todos los modelos a la vez: no se recargan entre etapas.
BIG_GPU = GPU.upper().startswith(("H100", "H200", "B200", "A100-80"))
# Minutos encendida sin peticiones antes de apagarse (se paga mientras está encendida).
# LibreTracks la apaga en cuanto termina de descargar; esto es solo el respaldo (si se cierra antes).
IDLE_MINUTES = int(os.environ.get("SEPARADOR_MINUTOS_ENCENDIDA", "2"))

app = modal.App("separador")
# Modelos (≈7 GB): se descargan una vez y quedan en tu cuenta.
models = modal.Volume.from_name("separador-modelos", create_if_missing=True)

ENV = {
    "STEM_MODEL_DIR": "/models/separador",
    "HF_HOME": "/models/hf",                    # All-In-One, F5-TTS, Whisper
    "TORCH_HOME": "/models/torch",              # Beat This!
    "CACHED_PATH_CACHE_ROOT": "/models/cached_path",
    "STEM_DATA_DIR": "/tmp/separador-data",     # trabajos: duran lo que la máquina esté encendida
    "STEM_STRUCTURE": "1",                      # tempo, compás, tono y partes en el paquete
    "STEM_VOICE_CUES": "1",                     # anuncios de la voz guía con IA
    "STEM_VOICE_PYTHON": "/opt/f5env/bin/python",
    "STEM_CORS_ORIGINS": "*",                   # LibreTracks (protegido por la clave)
    "STEM_OPEN_LIBRETRACKS": "0",
    "STEM_CACHE_MODELS": "1" if BIG_GPU else "0",
    "STEM_MULTI_GPU": "0",
    # Voz de dos modelos gemelos promediada, como el cuaderno completo en Kaggle (allí va en la
    # segunda GPU; aquí añade 1–2 min con una sola). "0" para ir más rápido.
    "STEM_VOCALS_ENSEMBLE": os.environ.get("SEPARADOR_VOZ_DOBLE", "1"),
    # Calidad «ultra»: voz/instrumental con 4 modelos promediados y voz principal/coros
    # con 3, ventanas solapadas ×8 (menos ruidos y restos de una pista en otra). Añade
    # unos 2–3 min por canción en la H100. "max" para la de los cuadernos de Kaggle.
    "STEM_QUALITY": os.environ.get("SEPARADOR_CALIDAD", "ultra" if BIG_GPU else "max"),
    "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
    "PYTHONUNBUFFERED": "1",
}

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "git")
    .pip_install(
        "torch", "torchaudio", "audio-separator[gpu]", "fastapi", "uvicorn[standard]", "python-multipart",
        "numpy", "soundfile", "audioread", "librosa", "soxr", "pyyaml", "requests",
        "beat-this", "all-in-one-infer",
        # YouTube para el móvil (allí yt-dlp no corre): yt-dlp con Deno, que YouTube exige,
        # y curl_cffi para hacerse pasar por Chrome (TikTok y otras rechazan con 403 si no)
        "yt-dlp[default,curl-cffi]", "deno",
    )
    # Voz IA (F5-TTS + Whisper) en su propio entorno, que ve el PyTorch de arriba: sus
    # dependencias no cambian las del separador (como en los cuadernos).
    .run_commands(
        "python -m venv --system-site-packages /opt/f5env",
        "/opt/f5env/bin/python -m pip install -q f5-tts faster-whisper",
    )
    .env(ENV)
    .add_local_dir(
        str(HERE), remote_path="/app",
        ignore=["models", "data", ".git", "__pycache__", "*.pyc", ".venv", "colab", "clients", "docs"],
    )
)


@app.function(image=image, volumes={"/models": models}, timeout=3 * 3600)
def descargar():
    """Descarga todos los modelos al volumen (una vez; sin GPU, no gasta GPU)."""
    env = {**os.environ}
    subprocess.run([sys.executable, "download_models.py"], cwd="/app", check=True, env=env)
    subprocess.run(["/opt/f5env/bin/python", "voice_cues.py", "--download", "es", "en"],
                   cwd="/app", check=True, env=env)
    models.commit()
    print("Modelos listos en el volumen «separador-modelos».")


@app.function(
    image=image,
    gpu=GPU,
    volumes={"/models": models},
    secrets=[modal.Secret.from_name("separador")],
    cpu=8.0,
    memory=32768,
    timeout=3600,
    scaledown_window=IDLE_MINUTES * 60,
    # Una sola máquina: los trabajos viven en su memoria y LibreTracks pregunta por ellos.
    max_containers=1,
)
@modal.concurrent(max_inputs=64)
@modal.asgi_app()
def web():
    os.chdir("/app")
    sys.path.insert(0, "/app")
    import app as servidor  # la misma API que en los cuadernos

    def apagar() -> None:
        """Deja de aceptar peticiones y apaga la máquina al terminar las que están en curso."""
        import modal.experimental
        modal.experimental.stop_fetching_inputs()

    servidor.SHUTDOWN_HOOK = apagar
    return servidor.app
