"""Anuncios de la voz guía de LibreTracks con la misma voz, tono y volumen que los de
fábrica, a partir de un texto («Todos arriba», «Última vez coro»…).

La receta es la de LibreTracks (scripts/voice-guide/clone-cues.py, pick-cue-takes.py y
conform-cue.mjs), que es como se hicieron sus propios anuncios nuevos:
  1. Referencia: varias guías del paquete unidas (medio segundo solo clona mal).
  2. F5-TTS clona esa voz (en español, el ajuste F5-Spanish; en inglés, F5TTS_v1_Base)
     con varias semillas.
  3. Whisper escucha cada toma y se queda con la que dice exactamente el texto.
  4. Se recorta el silencio, se pasa al formato del paquete (44,1 kHz, 16 bits, estéreo,
     al menos 1,28 s) y se lleva, con ganancia limpia, a la sonoridad mediana (LUFS) de
     las guías de ese idioma.

Se ejecuta como proceso aparte (`python voice_cues.py texto idioma salida.wav`) con el
Python donde está F5-TTS (STEM_VOICE_PYTHON): así sus dependencias no tocan las del
separador. Imprime líneas JSON de avance: {"progress": 0.4, "stage": "..."}.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
REF_DIR = HERE / "voice_ref"
SEEDS = (1, 2, 3, 4)
MAX_CHARS = 80


def say(**kw) -> None:
    print(json.dumps(kw, ensure_ascii=False), flush=True)


def ffmpeg(*args: str) -> str:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg: {r.stderr[-500:]}")
    return r.stderr


def lufs(path: Path) -> float:
    log = ffmpeg("-i", str(path), "-af", "ebur128=framelog=quiet", "-f", "null", "-")
    return float(re.search(r"I:\s+(-?[\d.]+) LUFS", log[log.rfind("Summary"):]).group(1))


def build_ref(lang: str, names: list[str], out: Path) -> None:
    """Las guías de referencia sin silencios, separadas 0,35 s, en una sola pista (24 kHz mono)."""
    inputs, parts = [], []
    for i, name in enumerate(names):
        inputs += ["-i", str(REF_DIR / lang / f"{name}.wav")]
        parts.append(f"[{i}:a]aresample=24000,aformat=channel_layouts=mono,"
                     "silenceremove=stop_periods=-1:stop_duration=0.1:stop_threshold=-50dB,"
                     f"apad=pad_dur=0.35[a{i}]")
    graph = ";".join(parts) + ";" + "".join(f"[a{i}]" for i in range(len(names))) + \
        f"concat=n={len(names)}:v=0:a=1[out]"
    ffmpeg("-y", *inputs, "-filter_complex", graph, "-map", "[out]", str(out))


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9ñ ]", " ", t)).strip()


def conform(take: Path, out: Path, target: float) -> float:
    """Formato y sonoridad del paquete (conform-cue.mjs). Devuelve los LUFS finales."""
    def shape(gain_db: float) -> str:
        return ",".join([
            "silenceremove=start_periods=1:start_threshold=-50dB",
            "areverse,silenceremove=start_periods=1:start_threshold=-50dB,areverse",
            "aresample=44100",
            "aformat=sample_fmts=s16:channel_layouts=stereo",
            f"volume={gain_db:.2f}dB",
            "apad=whole_dur=1.28",
        ])
    ffmpeg("-y", "-i", str(take), "-af", shape(0.0), "-c:a", "pcm_s16le", str(out))
    gain = target - lufs(out)
    ffmpeg("-y", "-i", str(take), "-af", shape(gain), "-c:a", "pcm_s16le", str(out))
    return lufs(out)


def _patch_torchaudio_load() -> None:
    """F5-TTS lee la referencia con torchaudio.load, que en versiones nuevas necesita
    torchcodec con la misma versión de torch; con soundfile no hace falta."""
    import soundfile as sf
    import torch
    import torchaudio

    def load(path, *a, **k):
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        return torch.from_numpy(data.T.copy()), sr

    torchaudio.load = load


def _model_kwargs(lang: str) -> dict:
    if lang == "es":
        from huggingface_hub import hf_hub_download
        return dict(model="F5TTS_Base",
                    ckpt_file=hf_hub_download("jpgallegoar/F5-Spanish", "model_1250000.safetensors"),
                    vocab_file=hf_hub_download("jpgallegoar/F5-Spanish", "vocab.txt"))
    return dict(model="F5TTS_v1_Base")


def download(lang: str) -> None:
    """Deja en caché los modelos (paso de descarga del cuaderno)."""
    _model_kwargs(lang)
    if lang == "en":
        from cached_path import cached_path
        cached_path("hf://SWivid/F5-TTS/F5TTS_v1_Base/model_1250000.safetensors")
    from huggingface_hub import snapshot_download
    snapshot_download("charactr/vocos-mel-24khz")
    from faster_whisper import WhisperModel
    WhisperModel(os.environ.get("STEM_VOICE_WHISPER", "medium"), device="cpu", compute_type="int8")


def generate(text: str, lang: str, out: Path) -> dict:
    pack = json.loads((REF_DIR / "pack.json").read_text())
    if lang not in pack:
        raise ValueError(f"idioma sin voz de referencia: {lang}")
    text = " ".join(text.split())[:MAX_CHARS]
    if not norm(text):
        raise ValueError("el texto está vacío")
    cfg = pack[lang]
    import torch
    _patch_torchaudio_load()
    from f5_tts.api import F5TTS

    device = "cuda" if torch.cuda.is_available() else "cpu"
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        ref = tmp / "ref.wav"
        build_ref(lang, cfg["ref"], ref)
        say(progress=0.1, stage="Cargando la voz")
        tts = F5TTS(device=device, **_model_kwargs(lang))
        # Un punto final, como las guías del paquete: entonación de instrucción.
        spoken = text if text[-1] in ".!?" else text + "."
        takes = []
        for i, seed in enumerate(SEEDS):
            path = tmp / f"take_{seed}.wav"
            tts.infer(str(ref), cfg["ref_text"], spoken, file_wave=str(path), seed=seed,
                      remove_silence=True, show_info=lambda *a, **k: None)
            takes.append(path)
            say(progress=0.15 + 0.55 * (i + 1) / len(SEEDS), stage=f"Generando toma {i + 1} de {len(SEEDS)}")
        del tts
        if device == "cuda":
            torch.cuda.empty_cache()

        say(progress=0.75, stage="Comprobando que se entiende")
        from faster_whisper import WhisperModel
        import numpy as np
        import soundfile as sf
        import librosa
        asr = WhisperModel(os.environ.get("STEM_VOICE_WHISPER", "medium"), device="cpu", compute_type="int8")
        want = norm(text)
        best, best_score, heard_best = None, -1.0, ""
        for path in takes:
            y, sr = sf.read(str(path), dtype="float32", always_2d=True)
            y = librosa.resample(y.mean(axis=1), orig_sr=sr, target_sr=16000).astype(np.float32)
            segments, _ = asr.transcribe(y, language=lang)
            heard = norm(" ".join(s.text for s in segments))
            score = difflib.SequenceMatcher(None, heard, want).ratio()
            if score > best_score:
                best, best_score, heard_best = path, score, heard
            if heard == want:
                break
        say(progress=0.9, stage="Igualando volumen y formato")
        final = conform(best, out, cfg["target_lufs"])
    return {"text": text, "lang": lang, "heard": heard_best, "exact": heard_best == want,
            "score": round(best_score, 3), "lufs": round(final, 2), "target_lufs": cfg["target_lufs"]}


if __name__ == "__main__":
    if sys.argv[1:2] == ["--download"]:
        for lang in sys.argv[2:] or ["es", "en"]:
            download(lang)
        print("ok")
        sys.exit(0)
    text, lang, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    try:
        info = generate(text, lang, out)
        say(progress=1.0, stage="Listo", result=info)
    except Exception as e:  # el servidor muestra este mensaje
        say(error=f"{type(e).__name__}: {e}")
        sys.exit(1)
