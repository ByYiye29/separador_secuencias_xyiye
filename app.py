"""Separador de secuencias: servidor web + API.

Arranque:  uvicorn app:app --host 0.0.0.0 --port 8000

- Interfaz web:            http://localhost:8000/
- API v1 (para otras apps): http://localhost:8000/api/v1/...
- Documentación interactiva: http://localhost:8000/docs
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import unicodedata
import uuid
import zipfile
from pathlib import Path
from typing import Literal

import numpy as np
import soundfile as sf
from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.background import BackgroundTask

import separator_pipeline as sp

VERSION = "2.0.0"
BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("STEM_DATA_DIR", BASE / "data"))
JOBS = DATA / "jobs"
MODELS = Path(os.environ.get("STEM_MODEL_DIR", BASE / "models"))
MAX_UPLOAD_MB = int(os.environ.get("STEM_MAX_UPLOAD_MB", "300"))
KEEP_DAYS = float(os.environ.get("STEM_KEEP_DAYS", "7"))
# Calidad de las previsualizaciones MP3 que se escuchan en la web (las descargas usan el formato elegido)
PREVIEW_BITRATE = os.environ.get("STEM_PREVIEW_BITRATE", "192k")
# Token opcional: si se define, toda la API lo exige (cabecera "Authorization: Bearer <token>" o ?token=)
API_TOKEN = os.environ.get("STEM_API_TOKEN", "").strip()
# Orígenes que pueden llamar a la API desde otra app web/escritorio (CORS). "*" = cualquiera.
_DEFAULT_ORIGINS = "tauri://localhost,http://tauri.localhost,https://tauri.localhost,http://localhost:1420,http://127.0.0.1:1420"
CORS_ORIGINS = [o.strip() for o in os.environ.get("STEM_CORS_ORIGINS", _DEFAULT_ORIGINS).split(",") if o.strip()]

DEVICE = sp.device_name()
# Permitir que "Enviar a LibreTracks" abra el paquete en este equipo (solo para peticiones locales)
# Tempo, compás, tono y partes de la canción en el paquete (notebook «Estructura»).
STRUCTURE_DEFAULT = os.environ.get("STEM_STRUCTURE", "0").lower() in ("1", "true", "yes", "on")
# Buscar un click grabado en el audio y sacarlo de las pistas (por defecto con la calidad «ultra»).
CLICK_DEFAULT = os.environ.get("STEM_CLICK", "1" if sp.ULTRA else "0").lower() in ("1", "true", "yes", "on")
OPEN_ENABLED = os.environ.get("STEM_OPEN_LIBRETRACKS", "1") not in ("0", "false", "no")
# Anuncios de la voz guía con IA (cuaderno «Voz IA»): F5-TTS en su propio Python.
VOICE_CUES = os.environ.get("STEM_VOICE_CUES", "0").lower() in ("1", "true", "yes", "on")
VOICE_PYTHON = os.environ.get("STEM_VOICE_PYTHON") or sys.executable
# En Modal (modal_app.py), la máquina se apaga cuando LibreTracks lo pide (POST /shutdown) al
# terminar de descargar: así no se paga GPU encendida sin uso. En Kaggle o en casa no hay.
SHUTDOWN_HOOK = None

for d in (JOBS, MODELS):
    d.mkdir(parents=True, exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

TAGS = [
    {"name": "Información", "description": "Capacidades del servidor y catálogo de pistas y opciones."},
    {"name": "Trabajos", "description": "Crear, consultar, cancelar y borrar separaciones."},
    {"name": "Análisis", "description": "Analizar qué suena en una canción para elegir pistas antes de separarla."},
    {"name": "Descargas", "description": "Pistas individuales, ZIP y manifiesto para importar en otra app."},
]
app = FastAPI(
    title="Separador de secuencias",
    version=VERSION,
    description="Separa una canción en pistas (voces, instrumentos, batería pieza a pieza, percusión y efectos). "
                "Pensado para integrarse con DAWs y reproductores multipista como LibreTracks.",
    openapi_tags=TAGS,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["Content-Disposition"],
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.middleware("http")
async def _guard_outside_api(request: Request, call_next):
    """Bajo demanda (Modal) con claves: fuera de la API (la web, /docs) no se entra sin
    clave; una visita así a una máquina recién encendida la apaga."""
    if (SHUTDOWN_HOOK is not None and API_TOKENS and request.method != "OPTIONS"
            and not request.url.path.startswith("/api/") and _owner(_token_of(request)) is None):
        _unauthorized_wake()
        return JSONResponse({"detail": "No encontrado"}, status_code=404)
    return await call_next(request)


# ---------------------------------------------------------------------------
# Opciones de un trabajo
# ---------------------------------------------------------------------------
FORMATS = {
    "wav24": {"label": "WAV 24 bits (recomendado)", "ext": "wav", "format": "WAV", "subtype": "PCM_24", "mime": "audio/wav"},
    "wav16": {"label": "WAV 16 bits", "ext": "wav", "format": "WAV", "subtype": "PCM_16", "mime": "audio/wav"},
    "wav32f": {"label": "WAV 32 bits float (sin ajuste de ganancia)", "ext": "wav", "format": "WAV", "subtype": "FLOAT", "mime": "audio/wav"},
    "flac": {"label": "FLAC 24 bits (sin pérdida, ~50% del tamaño)", "ext": "flac", "format": "FLAC", "subtype": "PCM_24", "mime": "audio/flac"},
}
SAMPLE_RATES = [44100, 48000]


class JobOptions(BaseModel):
    """Opciones de separación y exportación (todas opcionales)."""
    mode: Literal["max", "fast"] = Field("max", description="max = máxima calidad; fast = rápido (voces en una sola pista)")
    stems: list[str] | None = Field(None, description="Pistas a generar (claves del catálogo). Vacío/null = todas las del modo")
    combined: list[str] = Field(default_factory=list, description="Pistas combinadas: vocals_all, drums_all, percussion_all, instrumental")
    extras: bool = Field(False, description="Añadir instrumentos individuales extra (violín, trompeta, guitarra acústica…). Más lento")
    extras_list: list[str] | None = Field(None, description="Solo estos instrumentos extra (claves x_* o nombres de Mega). Implica extras")
    format: Literal["wav24", "wav16", "wav32f", "flac"] = "wav24"
    sample_rate: Literal[44100, 48000] = 44100
    names: Literal["es", "en"] = Field("es", description="Idioma de los nombres de archivo")
    ascii_names: bool = Field(False, description="Quitar acentos y símbolos de los nombres (necesario para LibreTracks)")
    number_prefix: bool = Field(True, description="Anteponer el número de pista: '03 Bajo'")
    song_prefix: bool = Field(True, description="Anteponer el nombre de la canción: 'Canción - 03 Bajo'")
    include_silent: bool = Field(False, description="Incluir en ZIP/manifiesto las pistas casi vacías")
    auto_mono: bool = Field(False, description="Guardar en mono las pistas que ya son mono (los dos lados iguales: "
                            "bajo, bombo, voz…): suenan igual y pesan la mitad")
    title: str | None = Field(None, description="Nombre de la canción (por defecto, el del archivo)")
    structure: bool | None = Field(None, description="Analizar tempo (siguiendo al baterista), compás, tono y partes "
                                   "para el paquete de LibreTracks. null = según STEM_STRUCTURE")


PRESETS = {
    "recomendado": {"label": "Recomendado", "description": "Todas las pistas en WAV 24 bits a 44,1 kHz, con nombres en español.",
                    "options": {}},
    "libretracks": {"label": "LibreTracks", "description": "WAV 24 bits a 48 kHz, nombres sin acentos ni prefijos: cada archivo se importa como una pista con nombre limpio.",
                    "options": {"sample_rate": 48000, "ascii_names": True, "number_prefix": False, "song_prefix": False}},
    "karaoke": {"label": "Karaoke / ensayo", "description": "Solo voz principal, coros e instrumental. Mucho más rápido: se saltan las etapas de instrumentos.",
                "options": {"stems": ["lead_vocals", "backing_vocals"], "combined": ["instrumental"]}},
    "secuencias": {"label": "Secuencias en vivo", "description": "Pistas por familias para directo: voces, bajo, guitarra, teclas, batería completa, percusión completa y efectos.",
                   "options": {"stems": ["lead_vocals", "backing_vocals", "bass", "guitar", "piano", "synth", "organ", "strings", "brass", "woodwind", "fx"],
                               "combined": ["drums_all", "percussion_all"], "sample_rate": 48000,
                               "ascii_names": True, "number_prefix": False, "song_prefix": False}},
    "todo": {"label": "Todo", "description": "Todas las pistas, las combinadas y los instrumentos individuales extra.",
             "options": {"combined": ["vocals_all", "drums_all", "percussion_all", "instrumental"], "extras": True}},
}


def normalize_options(raw: dict) -> JobOptions:
    """Valida opciones y resuelve la lista de pistas según el modo."""
    try:
        o = JobOptions(**raw)
    except ValidationError as e:
        raise HTTPException(422, f"Opciones no válidas: {e.errors()[0].get('msg')} ({'.'.join(map(str, e.errors()[0].get('loc', [])))})")
    allowed = sp.MODE_ALLOWED[o.mode]  # las derivadas (overhead/guitarra L-R) solo si se piden
    if o.extras_list:
        names = []
        for x in o.extras_list:
            name = sp.EXTRA_BY_KEY.get(x, x)
            if name not in sp.EXTRAS:
                raise HTTPException(422, f"Instrumento extra desconocido: {x}")
            if name not in names:
                names.append(name)
        o.extras_list, o.extras = names, True
    if o.structure is None:
        o.structure = STRUCTURE_DEFAULT
    if o.stems is None:
        o.stems = list(sp.MODE_STEMS[o.mode])
    else:
        stems = []
        for k in o.stems:
            if k == "vocals" and o.mode == "max":
                o.combined = sorted(set(o.combined) | {"vocals_all"})
                continue
            if k in ("lead_vocals", "backing_vocals") and o.mode == "fast":
                k = "vocals"
            if k not in sp.STEMS or k == "other":
                raise HTTPException(422, f"Pista desconocida: {k}")
            if k not in stems:
                stems.append(k)
        o.stems = [k for k in allowed if k in stems]
    bad = [c for c in o.combined if c not in sp.COMBINED]
    if bad:
        raise HTTPException(422, f"Pista combinada desconocida: {bad[0]}")
    if not o.stems and not o.combined and not o.extras:
        raise HTTPException(422, "No has pedido ninguna pista")
    return o


# ---------------------------------------------------------------------------
# Estado de trabajos (persistido en data/jobs/<id>/job.json)
# ---------------------------------------------------------------------------
_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_queue: "queue.Queue[str]" = queue.Queue()
_pending: list[str] = []
_cancel: set[str] = set()
_gpu_lock = threading.Lock()  # separaciones y análisis, de uno en uno en la GPU
JOB_ID_RE = re.compile(r"^[a-f0-9]{12}$")


class JobCancelled(Exception):
    pass


def _job_dir(job_id: str) -> Path:
    if not JOB_ID_RE.match(job_id):
        raise HTTPException(404, "Trabajo no encontrado")
    return JOBS / job_id


def _save(job: dict) -> None:
    d = JOBS / job["id"]
    tmp = d / "job.json.tmp"
    tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1))
    tmp.replace(d / "job.json")


def _update(job_id: str, **kw) -> dict:
    with _lock:
        job = _jobs[job_id]
        job.update(kw)
        _save(job)
        return job


def _check_cancel(job_id: str) -> None:
    if job_id in _cancel:
        raise JobCancelled()


def _set_stage(job_id: str, key: str, status: str) -> None:
    with _lock:
        job = _jobs[job_id]
        for s in job["stages"]:
            if s["key"] == key:
                s["status"] = status
                if status == "running":
                    s["started_at"] = time.time()
                elif status in ("done", "error"):
                    s["ended_at"] = time.time()
        _save(job)
    if status == "running":
        _check_cancel(job_id)


def _set_progress(job_id: str, key: str, frac: float) -> None:
    _check_cancel(job_id)
    with _lock:
        job = _jobs[job_id]
        for s in job["stages"]:
            if s["key"] == key:
                frac = max(0.0, min(1.0, frac))
                # evita escribir a disco por cambios mínimos
                if abs(frac - s.get("progress", -1)) < 0.004 and frac < 1:
                    return
                s["progress"] = frac
        _save(job)


def _load_existing() -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    for d in JOBS.iterdir():
        # macOS crea archivos ocultos "._*" en discos externos exFAT: se ignoran
        if d.name.startswith(".") or not d.is_dir():
            continue
        f = d / "job.json"
        if not f.exists():
            shutil.rmtree(d, ignore_errors=True)
            continue
        try:
            job = json.loads(f.read_text())
        except Exception:
            continue
        if job.get("created_at", 0) < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            continue
        if job["status"] in ("queued", "running"):
            job["status"] = "error"
            job["error"] = "El servidor se reinició mientras se procesaba esta canción. Vuelve a subirla."
            for s in job["stages"]:
                if s["status"] == "running":
                    s["status"] = "error"
            _save(job)
        _jobs[job["id"]] = job


_load_existing()
for _old in (DATA / "libretracks").glob("*.ltpkg") if (DATA / "libretracks").is_dir() else []:
    if _old.stat().st_mtime < time.time() - KEEP_DAYS * 86400:
        _old.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Utilidades de audio y nombres
# ---------------------------------------------------------------------------
_SAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_name(s: str) -> str:
    s = _SAFE.sub("-", s).strip(" .")
    return s[:120] or "cancion"


def ascii_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9 ()&+-]+", " ", s)
    return re.sub(r"\s+", " ", s).strip() or "Pista"


def ffmpeg(*args: str) -> None:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg falló: {p.stderr.strip()[-800:]}")


def probe_duration(path: Path) -> float:
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(p.stdout.strip())
    except ValueError:
        return 0.0


def compute_peaks(data: np.ndarray, buckets: int = 1200) -> np.ndarray:
    mono = np.abs(data).max(axis=1) if data.ndim == 2 else np.abs(data)
    n = len(mono)
    if n == 0:
        return np.zeros(buckets, dtype=np.float32)
    edges = np.linspace(0, n, buckets + 1).astype(int)
    edges[-1] = n
    return np.array([mono[a:b].max() if b > a else 0.0 for a, b in zip(edges[:-1], edges[1:])], dtype=np.float32)


def output_plan(opts: JobOptions, produced: dict[str, Path]) -> list[dict]:
    """Lista ordenada de pistas a exportar: {key, kind, label, name_es, name_en, group, color, sources}."""
    items = []
    for k in opts.stems:
        if k in produced:
            label, group, color = sp.STEMS[k]
            items.append({"key": k, "kind": "stem", "label": label, "name_es": label, "name_en": sp.LABELS_EN[k],
                          "group": group, "color": color, "hint": sp.HINTS.get(k, ""), "sources": [k]})
    for c in opts.combined:
        es, en, group, color, parts = sp.COMBINED[c]
        src = [p for p in parts if p in produced]
        if c == "vocals_all" and "vocals" in src:
            src = ["vocals"]
        if src:
            items.append({"key": c, "kind": "combined", "label": es, "name_es": es, "name_en": en,
                          "group": "combined", "color": color, "hint": "suma exacta de " + ", ".join(
                              sp.STEMS[p][0] if p in sp.STEMS else "mezcla − voces" for p in src), "sources": src})
    if "click" in produced:  # solo si la grabación lo traía
        label, group, color = sp.STEMS["click"]
        items.append({"key": "click", "kind": "stem", "label": label, "name_es": label, "name_en": sp.LABELS_EN["click"],
                      "group": group, "color": color, "hint": sp.HINTS.get("click", ""), "sources": ["click"]})
    if opts.extras:
        for name, (es, en) in sp.EXTRAS.items():
            k = sp.extra_key(name)
            if k in produced:
                items.append({"key": k, "kind": "extra", "label": es, "name_es": es, "name_en": en,
                              "group": "extras", "color": "#868e96",
                              "hint": "instrumento individual: se solapa con las pistas principales", "sources": [k]})
    return items


def estimate_bpm(mix: Path) -> float | None:
    """BPM aproximado (para la rejilla y el metrónomo de LibreTracks). Editable allí."""
    try:
        import librosa
        y = sf.read(str(mix), dtype="float32", always_2d=True)[0].mean(axis=1)
        y = librosa.resample(y, orig_sr=44100, target_sr=22050)
        tempo, _ = librosa.beat.beat_track(y=y, sr=22050)
        bpm = float(np.atleast_1d(tempo)[0])
        return round(bpm, 1) if 30 <= bpm <= 300 else None
    except Exception as e:  # nunca debe romper una separación
        log.warning("No se pudo estimar el BPM: %s", e)
        return None


LT_GROUP_NAMES = {
    "vocals": ("Voces", "Vocals"), "instruments": ("Instrumentos", "Instruments"),
    "drums": ("Batería", "Drums"), "percussion": ("Percusión", "Percussion"),
    "fx": ("Efectos", "FX"), "combined": ("Combinadas", "Combined"),
    "extras": ("Instrumentos individuales", "Individual instruments"),
    "guide": ("Click y guía", "Click & guide"),
}


def structure_manifest(st: dict | None, tag: str) -> dict:
    """Tempo, compás, tono y partes en los campos del SongPackageManifest de LibreTracks.

    Las marcas van desde el inicio de la canción (el cero del paquete); al importar,
    LibreTracks las coloca donde entra la canción en la sesión."""
    if not st or st.get("error") or not st.get("tempo_markers"):
        return {}
    out = {
        "baseBpm": float(st["tempo_markers"][0]["bpm"]),
        "baseTimeSignature": st["signature_markers"][0]["signature"],
        "tempoMarkers": [{"id": f"sep_{tag}_tempo_{i}", "startSeconds": m["start"], "bpm": m["bpm"]}
                         for i, m in enumerate(st["tempo_markers"])],
        "timeSignatureMarkers": [{"id": f"sep_{tag}_sig_{i}", "startSeconds": m["start"], "signature": m["signature"]}
                                 for i, m in enumerate(st["signature_markers"])],
        "sectionMarkers": [dict(m, id=f"sep_{tag}_section_{i}") for i, m in enumerate(st.get("section_markers", []))],
    }
    if st.get("key"):
        out["regionKey"] = st["key"]
        out["regionKeyChanges"] = [dict(c, id=f"sep_{tag}_key_{i}") for i, c in enumerate(st.get("key_changes", []))]
    return out


def build_ltpkg(job: dict, jd: Path, out_path: Path) -> Path:
    """Paquete de canción de LibreTracks (.ltpkg) con el audio dentro.

    Formato: ZIP con `manifest.json` (SongPackageManifest de
    crates/libretracks-project/src/package.rs) y `audio/<archivo>`.
    Al abrirlo, LibreTracks importa la canción en la sesión abierta, como una
    entrada más del setlist. Una pista por stem, agrupadas en carpetas; las
    pistas que duplicarían sonido (combinadas que se solapan con sus partes y
    los instrumentos extra) entran silenciadas para que la mezcla suene igual
    que la original.
    """
    opts = job.get("options", {})
    lang = 1 if opts.get("names") == "en" else 0
    tracks_out = [s for s in _exported(job)]
    if not tracks_out:
        raise HTTPException(409, "El trabajo no tiene pistas con sonido")
    keys = {s["key"] for s in tracks_out if s.get("kind", "stem") == "stem"}

    def overlaps(s: dict) -> bool:
        kind = s.get("kind", "stem")
        if s["key"] == "click":  # el click grabado: se puede escuchar, pero entra silenciado
            return True
        if kind == "extra":
            return True
        if s["key"] in sp.DERIVED:  # overhead/guitarra L-R: suenan doble con sus pistas de origen
            return bool(set(sp.DERIVED[s["key"]][0]) & keys)
        if kind != "combined":
            return False
        src = set(sp.COMBINED.get(s["key"], ("", "", "", "", []))[4])
        if s["key"] == "instrumental":
            return bool(keys - sp.VOCAL_KEYS)
        return bool(src & keys)

    tag = job["id"]
    tracks, clips, folders = [], [], {}
    duration = float(job.get("duration") or 0.0)
    for s in tracks_out:
        g = s.get("group", "instruments")
        if g not in folders:
            fid = f"sep_{tag}_folder_{g}"
            folders[g] = fid
            names = LT_GROUP_NAMES.get(g, (g, g))
            tracks.append({"id": fid, "name": names[lang], "kind": "folder", "parentTrackId": None,
                           "volume": 1.0, "pan": 0.0, "muted": False, "solo": False, "monoDownmix": False})
        tid = f"sep_{tag}_{s['key']}"
        name = (sp.LABELS_EN.get(s["key"]) if lang else None) or s.get("label") or s["key"]
        if lang and s.get("kind") == "combined":
            name = sp.COMBINED[s["key"]][1]
        if lang and s.get("kind") == "extra":
            name = sp.EXTRAS.get(sp.EXTRA_BY_KEY.get(s["key"], ""), (name, name))[1]
        tracks.append({"id": tid, "name": name, "kind": "audio", "parentTrackId": folders[g],
                       "volume": 1.0, "pan": 0.0, "muted": overlaps(s), "solo": False, "monoDownmix": False,
                       "color": s.get("color")})
        fpath = jd / "stems" / f"{s['key']}.{s.get('ext', 'wav')}"
        info_ = sf.info(str(fpath))
        dur = info_.frames / info_.samplerate
        duration = max(duration, dur)
        clips.append({"id": f"sep_{tag}_clip_{s['key']}", "trackId": tid,
                      # Ruta que no existe en el destino: así LibreTracks coloca la copia
                      # que viaja en el paquete (se empareja por nombre de archivo).
                      "filePath": f"separador-{tag}/{s['filename']}",
                      "timelineStartSeconds": 0.0, "sourceStartSeconds": 0.0, "durationSeconds": dur,
                      "gain": 1.0, "fadeInSeconds": None, "fadeOutSeconds": None, "color": s.get("color")})
    manifest = {
        "songTitle": job.get("title") or Path(job["filename"]).stem,
        "baseBpm": float(job.get("bpm") or 120.0),
        "baseTimeSignature": "4/4",
        "durationSeconds": duration,
        "tracks": tracks,
        "clips": clips,
        "bundledAudio": True,
    }
    manifest.update(structure_manifest(job.get("structure"), tag))
    tmp = out_path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", allowZip64=True) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1),
                   compress_type=zipfile.ZIP_DEFLATED)
        for s in tracks_out:
            z.write(jd / "stems" / f"{s['key']}.{s.get('ext', 'wav')}", arcname=f"audio/{s['filename']}",
                    compress_type=zipfile.ZIP_STORED)
    tmp.replace(out_path)
    return out_path


def _is_local(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return host in ("127.0.0.1", "::1", "localhost")


def open_with_os(path: Path) -> None:
    """Abre un archivo con la app asociada del sistema (LibreTracks para .ltpkg)."""
    import platform
    system = platform.system()
    if system == "Windows":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif system == "Darwin":
        subprocess.run(["open", str(path)], check=True, timeout=20)
    else:
        if not shutil.which("xdg-open"):
            raise RuntimeError("este sistema no tiene un abridor de archivos (xdg-open)")
        subprocess.run(["xdg-open", str(path)], check=True, timeout=20)


GROUPS = sp.GROUPS + [
    {"key": "combined", "label": "Pistas combinadas"},
    {"key": "extras", "label": "Instrumentos individuales (extra)"},
]


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------
# Cuántas pistas se guardan a la vez (cada una: sumar, remuestrear, codificar).
EXPORT_WORKERS = max(1, int(os.environ.get("STEM_EXPORT_WORKERS", "0")) or min(4, os.cpu_count() or 1))
# Previsualizaciones MP3 por adelantado: "0" (por defecto) = solo si alguien pide escucharla.
EAGER_PREVIEWS = os.environ.get("STEM_PREVIEWS", "0") == "1"


# Una pista «es mono» si su diferencia entre lados queda por debajo de esto respecto al centro
# (-40 dB: un 1 %, inaudible). Las de una mezcla estéreo normal tienen -18 a -30 dB: se quedan
# en estéreo; el bajo, el bombo o la voz principal suelen estar por debajo de -45 dB.
MONO_SIDE_DB = float(os.environ.get("STEM_MONO_SIDE_DB", "-40"))


def is_mono(audio: np.ndarray) -> bool:
    if audio.ndim < 2 or audio.shape[1] < 2:
        return True
    mid = (audio[:, 0] + audio[:, 1]) * 0.5
    side = (audio[:, 0] - audio[:, 1]) * 0.5
    rm = float(np.sqrt(np.mean(np.square(mid)))) if mid.size else 0.0
    rs = float(np.sqrt(np.mean(np.square(side)))) if side.size else 0.0
    if rm < 1e-6:
        return rs < 1e-6  # silencio
    return 20 * np.log10(max(rs, 1e-12) / rm) < MONO_SIDE_DB


def export_tracks(opts: "JobOptions", produced: dict, mix: Path, out: Path, job: dict,
                  check_cancel=lambda: None, on_progress=lambda f: None) -> tuple[list[dict], float, float]:
    """Guarda cada pista en el formato pedido y su forma de onda, varias a la vez.

    Devuelve (pistas, ganancia aplicada, ganancia común). Mismo resultado que
    guardarlas una a una: cada pista se calcula por separado.
    """
    from concurrent.futures import ThreadPoolExecutor

    items = output_plan(opts, produced)
    n = len(sp.read(mix))

    def render(item) -> np.ndarray:
        acc = None
        for s_ in item["sources"]:
            x = sp._fit(sp.read(produced[s_]), n)
            acc = x if acc is None else acc + x
        return acc

    def peak_of(item) -> float:
        check_cancel()
        return float(np.abs(render(item)).max())

    pool = ThreadPoolExecutor(max_workers=EXPORT_WORKERS)
    try:
        # Pico máximo entre todas las pistas (pueden superar 1.0 por cancelaciones de fase)
        gmax = max([0.0, *pool.map(peak_of, items)]) or 1.0
        # Ganancia COMÚN para formatos que no admiten > 0 dBFS: evita recortar sin alterar el balance.
        common = min(1.0, 0.989 / gmax)
        fmt = FORMATS[opts.format]
        gain = 1.0 if fmt["subtype"] == "FLOAT" else common
        done = {"n": 0}
        lock = threading.Lock()

        def save(it) -> dict:
            check_cancel()
            data = render(it)
            name = it["name_en"] if opts.names == "en" else it["name_es"]
            name = ascii_name(name) if opts.ascii_names else safe_name(name)
            audio = data * gain
            if opts.sample_rate != 44100:
                import soxr
                audio = soxr.resample(audio, 44100, opts.sample_rate, quality="VHQ").astype(np.float32)
            if fmt["subtype"] != "FLOAT":
                audio = np.clip(audio, -1.0, 1.0)
            mono = bool(opts.auto_mono and is_mono(audio))
            if mono:  # los dos lados iguales: uno solo (suena igual, pesa la mitad)
                audio = audio.mean(axis=1, keepdims=True)
            sf.write(str(out / f"{it['key']}.{fmt['ext']}"), audio, opts.sample_rate,
                     format=fmt["format"], subtype=fmt["subtype"])
            del audio
            if EAGER_PREVIEWS:
                make_preview(out, it["key"], fmt["ext"], common / gain)
            vis = np.sqrt(np.clip(compute_peaks(data) / gmax, 0, 1))
            (out / f"{it['key']}.json").write_text(json.dumps({"peaks": [round(float(x), 3) for x in vis]}))
            rms = float(np.sqrt(np.mean(np.square(data)))) if data.size else 0.0
            peak = float(np.abs(data).max()) if data.size else 0.0
            with lock:
                done["n"] += 1
                on_progress(done["n"] / max(1, len(items)))
            return {
                "key": it["key"], "kind": it["kind"], "label": it["label"], "name": name, "hint": it["hint"],
                "group": it["group"], "color": it["color"], "ext": fmt["ext"], "channels": 1 if mono else 2,
                "silent": peak < 0.01 or rms < 0.0015, "rms_db": round(20 * np.log10(max(rms, 1e-9)), 1),
            }

        result = list(pool.map(save, items))  # en el orden de items
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return result, gain, common


_preview_locks: dict[str, threading.Lock] = {}


def make_preview(out: Path, key: str, ext: str, volume: float) -> Path:
    """MP3 para escuchar una pista: se crea la primera vez que alguien lo pide."""
    mp3 = out / f"{key}.mp3"
    with _lock:
        lk = _preview_locks.setdefault(str(mp3), threading.Lock())
    with lk:
        if not mp3.exists():
            tmp = mp3.with_suffix(".part.mp3")
            ffmpeg("-i", str(out / f"{key}.{ext}"), "-af", f"volume={volume:.6f}",
                   "-c:a", "libmp3lame", "-b:a", PREVIEW_BITRATE, str(tmp))
            tmp.replace(mp3)
    return mp3


def _is_disk_full(error: BaseException) -> bool:
    """Sin espacio o cuota llena. libsndfile lo dice solo como «System error»."""
    import errno
    for e in (error, error.__cause__, error.__context__):
        if isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT):
            return True
    text = str(error)
    if "No space left" in text or "Disk quota" in text:
        return True
    # libsndfile (directo o envuelto por audio-separator) solo dice «System error»
    return "System error" in text


def _error_text(error: BaseException) -> str:
    if _is_disk_full(error):
        try:
            free = shutil.disk_usage(DATA).free / 1024 ** 3
            where = f" (quedan {free:.1f} GB libres en {DATA})"
        except OSError:
            where = ""
        return ("No se pudieron guardar las pistas: se acabó el espacio en disco" + where + ". "
                "En Kaggle, la carpeta /kaggle/working solo admite unos 20 GB: usa el cuaderno más reciente, "
                "que trabaja en el disco grande, o borra separaciones antiguas. "
                f"(Detalle: {type(error).__name__}: {error})")
    return f"{type(error).__name__}: {error}"


def _plan(opts: "JobOptions") -> sp.Plan:
    plan = sp.make_plan(opts.mode, set(opts.stems), set(opts.combined), opts.extras, opts.extras_list)
    plan.structure = bool(opts.structure)
    plan.click = CLICK_DEFAULT and opts.mode == "max"
    return plan


def _load_structure(job_id: str, work: Path) -> None:
    """Guarda en el trabajo el tempo, compás, tono y partes (o por qué no se pudo)."""
    path = work / "structure.json"
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        data = {"error": f"sin resultado del análisis ({e})"}
    if data.get("error"):
        log.warning("Trabajo %s sin tempo ni partes: %s", job_id, data["error"])
        _update(job_id, structure={"error": data["error"]})
        return
    _update(job_id, structure=data, bpm=data.get("base_bpm"))


def process(job_id: str) -> None:
    job = _jobs[job_id]
    if job["status"] == "canceled":
        return
    opts = JobOptions(**job["options"])
    jd = JOBS / job_id
    work = jd / "work"
    out = jd / "stems"
    work.mkdir(exist_ok=True)
    out.mkdir(exist_ok=True)
    _update(job_id, status="running", started_at=time.time())

    try:
        # 1. Normaliza la entrada a WAV estéreo 44.1 kHz float (sin pérdida adicional)
        _set_stage(job_id, "prep", "running")
        src = jd / job["upload_name"]
        mix = work / "mix.wav"
        ffmpeg("-i", str(src), "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_f32le", str(mix))
        dur = probe_duration(mix)
        if dur < 1:
            raise RuntimeError("El archivo no contiene audio válido.")
        _update(job_id, duration=dur)
        _set_stage(job_id, "prep", "done")

        bpm = estimate_bpm(mix)
        if bpm:
            _update(job_id, bpm=bpm)

        # 2. Separación (solo las etapas que hacen falta)
        plan = _plan(opts)
        with _gpu_lock:  # un análisis y una separación no comparten la GPU a la vez
            produced = sp.run_pipeline(
                opts.mode, mix, work, MODELS,
                lambda k, s: _set_stage(job_id, k, s),
                lambda k, f: _set_progress(job_id, k, f),
                plan=plan,
            )

        if plan.structure:
            _load_structure(job_id, work)

        # 3. Exportación en el formato pedido + forma de onda (en paralelo)
        _set_stage(job_id, "finish", "running")
        result, gain, common = export_tracks(
            opts, produced, mix, out, job,
            check_cancel=lambda: _check_cancel(job_id),
            on_progress=lambda f: _set_progress(job_id, "finish", f))
        fmt = FORMATS[opts.format]
        song = safe_name(opts.title or Path(job["filename"]).stem)
        if opts.ascii_names:
            song = ascii_name(song)

        # Nombres de archivo: numeración consecutiva entre las pistas que se entregan
        num = 0
        for r in result:
            exported = opts.include_silent or not r["silent"]
            if exported:
                num += 1
            fname = (f"{num:02d} " if opts.number_prefix and exported else "") + r["name"]
            if opts.song_prefix:
                fname = f"{song} - {fname}"
            r["filename"] = f"{fname}.{fmt['ext']}"
        _set_stage(job_id, "finish", "done")
        _update(job_id, status="done", ended_at=time.time(), stems=result, gain_db=round(20 * np.log10(gain), 2),
                preview_gain=common / gain)
        shutil.rmtree(work, ignore_errors=True)
        log.info("Trabajo %s terminado en %.0f s", job_id, time.time() - job["started_at"])
    except JobCancelled:
        log.info("Trabajo %s cancelado", job_id)
        with _lock:
            for s in job["stages"]:
                if s["status"] == "running":
                    s["status"] = "error"
        _update(job_id, status="canceled", error="Cancelado por el usuario.", ended_at=time.time())
        shutil.rmtree(work, ignore_errors=True)
    except Exception as e:
        log.error("Trabajo %s falló:\n%s", job_id, traceback.format_exc())
        with _lock:
            for s in job["stages"]:
                if s["status"] == "running":
                    s["status"] = "error"
        _update(job_id, status="error", error=_error_text(e), ended_at=time.time())
        # Los archivos intermedios (varios GB en una canción larga) no se dejan: si no,
        # cada intento fallido llena más el disco. El registro de la segunda GPU se guarda.
        try:
            if (work / "gpu_worker.log").exists():
                shutil.move(str(work / "gpu_worker.log"), str(jd / "gpu_worker.log"))
        except OSError:
            pass
        shutil.rmtree(work, ignore_errors=True)
    finally:
        _cancel.discard(job_id)


def worker() -> None:
    while True:
        job_id = _queue.get()
        with _lock:
            if job_id in _pending:
                _pending.remove(job_id)
        try:
            if job_id in _jobs:
                process(job_id)
        finally:
            _queue.task_done()


threading.Thread(target=worker, daemon=True, name="stem-worker").start()


# ---------------------------------------------------------------------------
# Seguridad (token opcional)
# ---------------------------------------------------------------------------
def _parse_tokens(raw: str) -> dict[str, str]:
    """STEM_API_TOKEN: una clave, o varias separadas por comas, cada una con el nombre de
    su dueño delante («Yiye:cedro-gozo-41,Ana:monte-luz-17»): cada persona tiene la suya
    y se puede quitar sin cambiar las demás. -> {clave: nombre}."""
    out: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        name, _, key = part.rpartition(":") if ":" in part else ("", "", part)
        if key.strip():
            out[key.strip()] = name.strip() or "clave"
    return out


API_TOKENS = _parse_tokens(API_TOKEN)
_authorized = False      # alguna petición con clave válida desde que se encendió
_guard_fired = False
_seen_users: set[str] = set()


def _token_of(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else request.query_params.get("token", "")


def _owner(tok: str) -> str | None:
    import hmac
    return next((name for key, name in API_TOKENS.items() if hmac.compare_digest(tok, key)), None)


def _unauthorized_wake() -> None:
    """Bajo demanda (Modal): si la máquina se encendió para alguien sin clave válida y
    nadie con clave la está usando, se apaga enseguida (no se gasta GPU en extraños)."""
    global _guard_fired
    if SHUTDOWN_HOOK is None or _authorized or _guard_fired or _busy():
        return
    _guard_fired = True
    log.warning("Petición sin clave válida en una máquina recién encendida: se apaga")
    threading.Timer(1.0, SHUTDOWN_HOOK).start()


_failures: list[float] = []   # intentos con clave equivocada (para frenar a quien adivina)
FAILURES_PER_MINUTE = 20


def require_token(request: Request) -> None:
    global _authorized
    if not API_TOKENS:
        return
    now = time.time()
    _failures[:] = [t for t in _failures if now - t < 60]
    if len(_failures) >= FAILURES_PER_MINUTE:
        raise HTTPException(429, "Demasiados intentos con una clave equivocada: espera un minuto")
    owner = _owner(_token_of(request))
    if owner is None:
        _failures.append(now)
        _unauthorized_wake()
        raise HTTPException(401, "Falta la clave del separador o no es correcta")
    _authorized = True
    if owner not in _seen_users:
        _seen_users.add(owner)
        log.info("Usa el separador: %s", owner)


# ---------------------------------------------------------------------------
# API v1
# ---------------------------------------------------------------------------
api = APIRouter(dependencies=[Depends(require_token)])


def _public(job: dict) -> dict:
    """Vista pública de un trabajo, con las URLs de cada pista."""
    out = json.loads(json.dumps(job))
    out.pop("upload_name", None)
    out["queue_position"] = _pending.index(job["id"]) + 1 if job["id"] in _pending else 0
    out.setdefault("options", {"mode": job.get("mode", "max")})
    base = f"/api/v1/jobs/{job['id']}"
    out["groups"] = GROUPS
    for s in out.get("stems", []):
        k, ext = s["key"], s.get("ext", "wav")
        s.setdefault("kind", "stem")
        s.setdefault("name", s.get("label"))
        s["download_url"] = f"{base}/stems/{k}.{ext}"
        s["wav_url"] = s["download_url"]  # compatibilidad
        s["preview_url"] = f"{base}/stems/{k}.mp3"
        s["peaks_url"] = f"{base}/stems/{k}.json"
    if isinstance(out.get("structure"), dict) and not out["structure"].get("error"):
        st = out["structure"]
        out["structure"] = {
            "base_bpm": st.get("base_bpm"), "base_signature": st.get("base_signature"),
            "key": st.get("key"), "tempo_markers": len(st.get("tempo_markers", [])),
            # compases distintos del principal (2/4, 3/4… sueltos); la anacrusa no cuenta
            "signature_changes": sum(1 for m in st.get("signature_markers", [])[1:]
                                     if m["signature"] != st.get("base_signature")),
            "key_changes": [c.get("key") for c in st.get("key_changes", [])],
            "sections": [{"name": m["name"], "start": m["startSeconds"]} for m in st.get("section_markers", [])],
            "url": f"{base}/structure",
        }
    if job["status"] == "done":
        out["zip_url"] = f"{base}/zip"
        out["manifest_url"] = f"{base}/manifest"
        out["ltpkg_url"] = f"{base}/libretracks.ltpkg"
    done = sum(1 for s in job["stages"] if s["status"] == "done")
    running = next((s for s in job["stages"] if s["status"] == "running"), None)
    out["progress"] = round((done + (running.get("progress", 0) if running else 0)) / max(1, len(job["stages"])), 3)
    return out


@api.get("/info", tags=["Información"], summary="Capacidades, catálogo de pistas, presets y opciones")
def info(request: Request):
    return {
        "name": "Separador de secuencias", "version": VERSION,
        "libretracks": {"package": True, "can_open_here": _is_local(request) and OPEN_ENABLED},
        "device": DEVICE, "precision": sp.precision_name(), "quality": sp.QUALITY, "cache_models": sp.CACHE_MODELS,
        "limits": {"max_upload_mb": MAX_UPLOAD_MB, "keep_days": KEEP_DAYS},
        "auth_required": bool(API_TOKEN),
        # Bajo demanda (Modal): se enciende al pedirle algo y LibreTracks la apaga al terminar
        "power": {"on_demand": SHUTDOWN_HOOK is not None},
        # Anuncios IA de la voz guía de LibreTracks (POST /api/v1/voice-cues)
        "voice_cues": {"enabled": VOICE_CUES, "languages": ["es", "en"], "max_chars": 80},
        # YouTube en el separador (para el móvil, donde yt-dlp no corre)
        "youtube": {"enabled": bool(YT_DLP), "any_site": True},
        # «Analizar canción» de LibreTracks con la misma IA que al separar (POST /api/v1/structure)
        "structure": {"enabled": STRUCTURE_DEFAULT},
        "modes": [
            {"key": "max", "label": "Máxima calidad", "stems": sp.MODE_STEMS["max"],
             "description": "Modelos especializados por parte; separa voz principal y coros."},
            {"key": "fast", "label": "Rápido", "stems": sp.MODE_STEMS["fast"],
             "description": "Una pasada de MVSep Mega 53; voces en una sola pista. 3–4 veces más rápido."},
        ],
        "groups": GROUPS,
        "stems": [{"key": k, "label": v[0], "label_en": sp.LABELS_EN[k], "group": v[1], "color": v[2],
                   "hint": sp.HINTS.get(k, ""), "modes": [m for m in ("max", "fast") if k in sp.MODE_STEMS[m]]}
                  for k, v in sp.STEMS.items() if k != "other"],
        "combined": [{"key": k, "label": v[0], "label_en": v[1], "color": v[3], "sources": v[4]}
                     for k, v in sp.COMBINED.items()],
        "extras": [{"key": sp.extra_key(k), "label": v[0], "label_en": v[1]} for k, v in sp.EXTRAS.items()],
        "formats": [{"key": k, "label": v["label"], "ext": v["ext"]} for k, v in FORMATS.items()],
        "sample_rates": SAMPLE_RATES,
        "defaults": JobOptions().model_dump(),
        "presets": [{"key": k, **v} for k, v in PRESETS.items()],
    }


@api.get("/presets", tags=["Información"], summary="Presets de opciones")
def presets():
    return [{"key": k, **v} for k, v in PRESETS.items()]


# ---------------------------------------------------------------------------
# Análisis previo: qué suena en la canción, para elegir pistas antes de separar
# ---------------------------------------------------------------------------
ANALYSES = DATA / "analyses"
_analyses: dict[str, dict] = {}


async def _receive_upload(file: UploadFile, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    ext = Path(file.filename or "audio").suffix.lower()[:8] or ".bin"
    upload = folder / f"upload{ext}"
    size = 0
    with upload.open("wb") as f:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > MAX_UPLOAD_MB << 20:
                f.close()
                shutil.rmtree(folder, ignore_errors=True)
                raise HTTPException(413, f"El archivo supera el límite de {MAX_UPLOAD_MB} MB")
            f.write(chunk)
    return upload


def _save_analysis(meta: dict) -> None:
    (ANALYSES / meta["id"] / "analysis.json").write_text(json.dumps(meta, ensure_ascii=False))


def _run_analysis(aid: str) -> None:
    meta = _analyses[aid]
    ad = ANALYSES / aid
    mix = ad / "mix.wav"
    try:
        ffmpeg("-i", str(ad / meta["upload_name"]), "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_f32le", str(mix))
        meta["duration"] = probe_duration(mix)
        audio = sp.read(mix)
        mix.unlink(missing_ok=True)
        excerpt = sp.analysis_excerpt(audio)
        del audio

        def progress(f: float) -> None:
            meta["progress"] = round(float(f), 3)

        with _gpu_lock:  # espera si hay una separación en marcha
            meta.update(status="running", started_at=time.time())
            levels = sp.analyze_levels(excerpt, MODELS, progress)
        meta.update(status="done", progress=1.0, levels=levels,
                    groups=sp.analysis_report(levels, meta["mode"]), ended_at=time.time())
    except Exception as e:
        log.error("Análisis %s falló:\n%s", aid, traceback.format_exc())
        meta.update(status="error", error=_error_text(e), ended_at=time.time())
    finally:
        mix.unlink(missing_ok=True)
        _save_analysis(meta)


@api.post("/analyses", tags=["Análisis"],
          summary="Subir una canción y analizar qué suena (para elegir pistas antes de separar)")
async def create_analysis(
    file: UploadFile = File(..., description="Audio: WAV, FLAC, MP3, M4A, OGG, AIFF…"),
    mode: Literal["max", "fast"] = Form("max"),
):
    aid = uuid.uuid4().hex[:12]
    upload = await _receive_upload(file, ANALYSES / aid)
    meta = {"id": aid, "status": "queued", "progress": 0.0, "mode": mode, "filename": file.filename or "cancion",
            "upload_name": upload.name, "created_at": time.time(), "error": None}
    _analyses[aid] = meta
    _save_analysis(meta)
    threading.Thread(target=_run_analysis, args=(aid,), daemon=True, name=f"analysis-{aid}").start()
    return {"id": aid, "status": "queued", "url": f"/api/v1/analyses/{aid}"}


# ---------------------------------------------------------------------------
# YouTube desde el móvil: el separador descarga (yt-dlp) y el teléfono recibe el archivo
# ---------------------------------------------------------------------------
YT_DLP = shutil.which("yt-dlp")
YOUTUBE = DATA / "youtube"
_yt: dict[str, dict] = {}
_YT_HOSTS = ("youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be")
_PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".intranet", ".corp")


def _is_youtube(url: str) -> bool:
    from urllib.parse import urlparse
    try:
        u = urlparse(url.strip())
    except ValueError:
        return False
    host = (u.hostname or "").lower().removeprefix("www.")
    return u.scheme in ("http", "https") and host in _YT_HOSTS


def _public_ip(text: str) -> bool:
    import ipaddress
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return True  # no es una IP: es un nombre
    return ip.is_global and not ip.is_multicast


def _is_media_url(url: str) -> bool:
    """Un enlace público http(s) de cualquier red que yt-dlp sepa bajar (YouTube, TikTok,
    Instagram, Facebook, X, SoundCloud, Vimeo…). Nunca una dirección interna: el servidor
    no debe servir para leer cosas de su propia red. Se mira también a qué IP apunta."""
    import socket
    from urllib.parse import urlparse
    try:
        u = urlparse(url.strip())
    except ValueError:
        return False
    host = (u.hostname or "").lower().rstrip(".")
    if u.scheme not in ("http", "https") or not host or "." not in host:
        return False
    if host == "localhost" or host.endswith(_PRIVATE_SUFFIXES) or not _public_ip(host):
        return False
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return True  # no resuelve aquí: yt-dlp dirá que no existe
    return all(_public_ip(a.split("%")[0]) for a in addresses)


def _yt_run(cmd: list[str], meta: dict, video: bool) -> tuple[int, Path | None, str]:
    """Corre yt-dlp mostrando el avance; devuelve (código, archivo, errores)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    path = None
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("LTPROG"):
            try:
                meta["progress"] = round(float(line[6:].strip().rstrip("%")) / 100 * (1.0 if video else 0.85), 3)
            except ValueError:
                pass
        elif line.startswith("LTTITLE "):
            meta["title"] = line[8:].strip()
        elif line.startswith("LTFILE "):
            path = Path(line[7:].strip())
    err = proc.stderr.read()
    proc.wait()
    return proc.returncode, path, err


def _yt_needs_login(err: str) -> bool:
    low = err.lower()
    return any(k in low for k in ("login", "log in", "sign in", "cookies", "private",
                                  "requested content is not available"))


def _yt_bot_check(url: str, err: str) -> bool:
    low = err.lower()
    return _is_youtube(url) and ("confirm you" in low or "not a bot" in low)


def _run_youtube(yid: str) -> None:
    meta = _yt[yid]
    out = YOUTUBE / yid
    out.mkdir(parents=True, exist_ok=True)
    video = meta["kind"] == "video"
    h = meta["height"]
    fmt = (f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba[ext=m4a]/bv*[height<={h}]+ba/"
           f"b[height<={h}]/b") if video else "bestaudio[ext=m4a]/bestaudio/best[ext=mp4]/best"
    # TikTok y otras redes no tienen pista de audio aparte: el video entero y luego solo su audio.
    cmd = [YT_DLP, "--no-playlist", "--playlist-items", "1", "--no-warnings", "--newline", "-f", fmt,
           "--progress-template", "download:LTPROG %(progress._percent_str)s",
           "--print", "before_dl:LTTITLE %(title)s", "--print", "after_move:LTFILE %(filepath)s",
           "-o", str(out / "%(id)s.%(ext)s")]
    if video:
        cmd += ["--merge-output-format", "mp4"]
    cmd.append(meta["url"])
    try:
        meta.update(status="running", started_at=time.time(), stage="download")
        code, path, err = _yt_run(cmd, meta, video)
        if code != 0 or not path or not path.exists():
            # TikTok y otras redes rechazan (403) a quien no parece un navegador: otra vez
            # haciéndose pasar por Chrome (necesita curl_cffi, que trae la imagen de Modal).
            if not _yt_needs_login(err) and not _yt_bot_check(meta["url"], err):
                log.info("YouTube %s: reintento como navegador", yid)
                meta.update(progress=0.0)
                code2, path2, err2 = _yt_run(cmd[:-1] + ["--impersonate", "chrome", cmd[-1]], meta, video)
                if code2 == 0 and path2 and path2.exists():
                    code, path, err = code2, path2, err2
                elif "impersonate target" not in err2.lower():
                    code, path, err = code2, path2, err2
        if code != 0 or not path or not path.exists():
            last = next((l for l in reversed(err.splitlines()) if l.strip()), "") or f"código {code}"
            if _yt_bot_check(meta["url"], err):
                last = ("YouTube bloqueó la descarga desde el servidor (pide confirmar que no es un robot). "
                        "Prueba más tarde o descárgala desde la computadora.")
            elif _yt_needs_login(err):
                # LibreTracks reconoce este comienzo y explica que esa red pide sesión.
                last = ("login required: esta publicación pide iniciar sesión (o es privada). Desde el "
                        "celular solo se pueden bajar publicaciones públicas; en la computadora, elige tu navegador.")
            raise RuntimeError(last)
        if not video:
            # Si llegó el video completo (TikTok…), se queda solo con el audio.
            if path.suffix.lower() in (".mp4", ".webm", ".mov", ".mkv") and not meta.get("wav"):
                audio = path.with_suffix(".m4a")
                try:
                    ffmpeg("-y", "-i", str(path), "-vn", "-c:a", "copy", str(audio))
                except Exception:  # un audio que no cabe en .m4a tal cual: AAC de alta calidad
                    ffmpeg("-y", "-i", str(path), "-vn", "-c:a", "aac", "-b:a", "256k", str(audio))
                path.unlink(missing_ok=True)
                path = audio
        title = safe_name(meta.get("title") or path.stem)
        if not video and meta.get("wav"):
            meta.update(stage="convert", progress=0.9)
            wav = out / f"{title}.wav"
            ffmpeg("-i", str(path), "-vn", "-c:a", "pcm_s24le", str(wav))
            path.unlink(missing_ok=True)
            path = wav
        else:
            final = out / f"{title}{path.suffix}"
            if final != path:
                path.rename(final)
                path = final
        meta.update(status="done", progress=1.0, stage="done", file_name=path.name, path=str(path),
                    ended_at=time.time(), error=None)
        log.info("YouTube %s: %s listo", yid, path.name)
    except Exception as e:
        log.error("YouTube %s falló: %s", yid, e)
        meta.update(status="error", error=str(e)[:500], ended_at=time.time())


@api.post("/youtube", tags=["YouTube"],
          summary="Descargar de YouTube, TikTok, Instagram, Facebook, X, SoundCloud, Vimeo… en el separador "
                  "(para el móvil): audio (WAV o el original) o video MP4. Solo enlaces públicos.")
def create_youtube(url: str = Form(...), kind: Literal["audio", "video"] = Form("audio"),
                   height: int = Form(1080), wav: bool = Form(True)):
    if not YT_DLP:
        raise HTTPException(404, "Este separador no descarga de YouTube (usa el de Modal)")
    if not _is_media_url(url):
        raise HTTPException(422, "Eso no parece un enlace público (http/https) de una red de videos o música")
    yid = uuid.uuid4().hex[:12]
    _yt[yid] = {"id": yid, "url": url.strip(), "kind": kind, "height": max(144, min(int(height), 4320)),
                "wav": bool(wav), "status": "queued", "progress": 0.0, "stage": "queued", "title": "",
                "created_at": time.time(), "error": None}
    threading.Thread(target=_run_youtube, args=(yid,), daemon=True, name=f"youtube-{yid}").start()
    return {"id": yid, "status": "queued", "url": f"/api/v1/youtube/{yid}"}


@api.get("/youtube/{yid}", tags=["YouTube"], summary="Estado de la descarga (y la URL del archivo al terminar)")
def get_youtube(yid: str):
    if not JOB_ID_RE.match(yid) or yid not in _yt:
        raise HTTPException(404, "Descarga no encontrada")
    meta = {k: v for k, v in _yt[yid].items() if k != "path"}
    if meta["status"] == "done":
        meta["file_url"] = f"/api/v1/youtube/{yid}/file"
    return JSONResponse(meta, headers={"Cache-Control": "no-store"})


@api.get("/youtube/{yid}/file", tags=["YouTube"], summary="El archivo descargado")
def youtube_file(yid: str):
    meta = _yt.get(yid) if JOB_ID_RE.match(yid) else None
    if not meta or meta.get("status") != "done":
        raise HTTPException(404, "La descarga no existe o no ha terminado")
    meta["delivered"] = True
    return FileResponse(meta["path"], filename=meta["file_name"])


# ---------------------------------------------------------------------------
# Anuncios IA de la voz guía de LibreTracks
# ---------------------------------------------------------------------------
VOICES = DATA / "voice-cues"
_voice: dict[str, dict] = {}


def _run_voice(vid: str) -> None:
    meta = _voice[vid]
    out = VOICES / f"{vid}.wav"
    try:
        with _gpu_lock:  # espera si hay una separación en marcha
            meta.update(status="running", started_at=time.time(), stage="Preparando")
            proc = subprocess.Popen([VOICE_PYTHON, str(BASE / "voice_cues.py"), meta["text"], meta["lang"], str(out)],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=str(BASE),
                                    env={**os.environ, "PYTHONUNBUFFERED": "1"})
            tail: list[str] = []
            for line in proc.stdout:
                line = line.strip()
                if not line.startswith("{"):
                    tail = (tail + [line])[-20:]
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if "progress" in ev:
                    meta.update(progress=round(float(ev["progress"]), 3), stage=ev.get("stage", meta.get("stage")))
                if "result" in ev:
                    meta["result"] = ev["result"]
                if "error" in ev:
                    meta["error"] = ev["error"]
            proc.wait(timeout=60)
        if proc.returncode != 0 or not out.exists():
            raise RuntimeError(meta.get("error") or ("\n".join(tail[-5:]) or f"código {proc.returncode}"))
        meta.update(status="done", progress=1.0, stage="Listo", error=None, ended_at=time.time())
        log.info("Anuncio IA %s («%s») listo en %.0f s", vid, meta["text"], time.time() - meta["started_at"])
    except Exception as e:
        log.error("Anuncio IA %s falló: %s", vid, e)
        meta.update(status="error", error=str(e)[:500], ended_at=time.time())


@api.post("/voice-cues", tags=["Anuncios IA"],
          summary="Crear un anuncio de la voz guía de LibreTracks (misma voz, tono y volumen) a partir de un texto")
def create_voice_cue(text: str = Form(..., description="Lo que dice el anuncio, p. ej. «Todos arriba»"),
                     lang: Literal["es", "en"] = Form("es")):
    if not VOICE_CUES:
        raise HTTPException(404, "Este separador no crea anuncios con IA: abre el cuaderno «Separador_Voz_IA» "
                                 "en Kaggle o Colab y conecta LibreTracks con su enlace.")
    clean = " ".join(text.split())
    if not clean or len(clean) > 80:
        raise HTTPException(422, "Escribe el anuncio (hasta 80 caracteres)")
    VOICES.mkdir(parents=True, exist_ok=True)
    vid = uuid.uuid4().hex[:12]
    _voice[vid] = {"id": vid, "text": clean, "lang": lang, "status": "queued", "progress": 0.0,
                   "stage": "En cola", "created_at": time.time(), "error": None}
    threading.Thread(target=_run_voice, args=(vid,), daemon=True, name=f"voice-{vid}").start()
    return {"id": vid, "status": "queued", "url": f"/api/v1/voice-cues/{vid}"}


@api.get("/voice-cues/{vid}", tags=["Anuncios IA"], summary="Estado del anuncio (y la URL del WAV al terminar)")
def get_voice_cue(vid: str):
    if not JOB_ID_RE.match(vid) or vid not in _voice:
        raise HTTPException(404, "Anuncio no encontrado")
    meta = dict(_voice[vid])
    if meta["status"] == "done":
        meta["audio_url"] = f"/api/v1/voice-cues/{vid}/audio.wav"
    return JSONResponse(meta, headers={"Cache-Control": "no-store"})


@api.get("/voice-cues/{vid}/audio.wav", tags=["Anuncios IA"], summary="El anuncio en WAV (formato de las guías de LibreTracks)")
def voice_cue_audio(vid: str):
    if not JOB_ID_RE.match(vid) or _voice.get(vid, {}).get("status") != "done":
        raise HTTPException(404, "El anuncio no existe o no ha terminado")
    _voice[vid]["delivered"] = True
    return FileResponse(VOICES / f"{vid}.wav", media_type="audio/wav", filename=f"{vid}.wav")


# ---------------------------------------------------------------------------
# «Analizar canción» de LibreTracks: tempo, compás, tono y partes sin separar,
# con el mismo análisis que va dentro del paquete al separar (structure.py)
# ---------------------------------------------------------------------------
STRUCTURES = DATA / "structure"
_struct: dict[str, dict] = {}


def _run_struct(sid: str) -> None:
    meta = _struct[sid]
    sd = STRUCTURES / sid
    mix = sd / "mix.wav"
    try:
        ffmpeg("-i", str(sd / meta["upload_name"]), "-vn", "-ac", "2", "-ar", "44100", "-c:a", "pcm_f32le", str(mix))
        meta["duration"] = probe_duration(mix)

        def progress(f: float) -> None:
            meta["progress"] = round(float(f), 3)

        with _gpu_lock:  # espera si hay una separación en marcha
            meta.update(status="running", started_at=time.time())
            sp.run_structure(sp.Runner(MODELS, sd, progress), mix, sd, progress)
        result = json.loads((sd / "structure.json").read_text())
        if "error" in result:
            raise RuntimeError(result["error"])
        meta.update(status="done", progress=1.0, result=result, ended_at=time.time())
        log.info("Análisis %s listo en %.0f s", sid, time.time() - meta["started_at"])
    except Exception as e:
        log.error("Análisis de la canción %s falló:\n%s", sid, traceback.format_exc())
        meta.update(status="error", error=_error_text(e), ended_at=time.time())
    finally:
        shutil.rmtree(sd, ignore_errors=True)  # solo queda el resultado (en memoria)


@api.post("/structure", tags=["Análisis"],
          summary="Analizar una canción sin separarla: tempo (marcas de LibreTracks), compás, tono y partes")
async def create_structure(file: UploadFile = File(..., description="Audio: WAV, FLAC, MP3, M4A, OGG, AIFF…")):
    if not STRUCTURE_DEFAULT:
        raise HTTPException(404, "Este separador no analiza tempo y partes (STEM_STRUCTURE=1)")
    sid = uuid.uuid4().hex[:12]
    upload = await _receive_upload(file, STRUCTURES / sid)
    _struct[sid] = {"id": sid, "status": "queued", "progress": 0.0, "filename": file.filename or "cancion",
                    "upload_name": upload.name, "created_at": time.time(), "error": None}
    threading.Thread(target=_run_struct, args=(sid,), daemon=True, name=f"structure-{sid}").start()
    return {"id": sid, "status": "queued", "url": f"/api/v1/structure/{sid}"}


@api.get("/structure/{sid}", tags=["Análisis"],
         summary="Estado y, al terminar, el análisis (marcas de tempo y compás, partes, tono)")
def get_structure(sid: str):
    if not JOB_ID_RE.match(sid) or sid not in _struct:
        raise HTTPException(404, "Análisis no encontrado")
    meta = _struct[sid]
    if meta["status"] == "done":
        meta["delivered"] = True
    return JSONResponse({k: v for k, v in meta.items() if k != "upload_name"}, headers={"Cache-Control": "no-store"})


# Algo terminado que aún nadie se llevó (desde cualquier dispositivo) cuenta como pendiente
# este tiempo: si no, un «Apagar» desde otro dispositivo lo perdería.
PENDING_SECONDS = 30 * 60


def _busy() -> list[str]:
    """Lo que está en marcha o esperando a alguien: con algo así no se apaga.
    - trabajos, análisis y anuncios en cola o en marcha;
    - separaciones terminadas cuyo paquete aún no se descargó (alguien escucha las pistas);
    - análisis terminados que aún no se usaron para separar (alguien elige pistas);
    - anuncios terminados que aún no se descargaron."""
    now = time.time()

    def recent(item: dict) -> bool:
        return now - float(item.get("ended_at") or now) < PENDING_SECONDS

    with _lock:
        jobs = list(_jobs.values())
    busy = [f"job:{j['id']}" for j in jobs if j["status"] in ("queued", "running")]
    busy += [f"undelivered:{j['id']}" for j in jobs
             if j["status"] == "done" and not j.get("delivered") and recent(j)]
    used = {j.get("analysis_id") for j in jobs}
    busy += [f"analysis:{a['id']}" for a in _analyses.values() if a.get("status") in ("queued", "running")]
    busy += [f"choosing:{a['id']}" for a in _analyses.values()
             if a.get("status") == "done" and a["id"] not in used and recent(a)]
    busy += [f"voice:{v['id']}" for v in _voice.values() if v.get("status") in ("queued", "running")]
    busy += [f"youtube:{y['id']}" for y in _yt.values() if y.get("status") in ("queued", "running")]
    busy += [f"youtube-undelivered:{y['id']}" for y in _yt.values()
             if y.get("status") == "done" and not y.get("delivered") and recent(y)]
    busy += [f"voice-undelivered:{v['id']}" for v in _voice.values()
             if v.get("status") == "done" and not v.get("delivered") and recent(v)]
    busy += [f"structure:{s['id']}" for s in _struct.values() if s.get("status") in ("queued", "running")]
    busy += [f"structure-undelivered:{s['id']}" for s in _struct.values()
             if s.get("status") == "done" and not s.get("delivered") and recent(s)]
    return busy


@api.post("/shutdown", tags=["Información"],
          summary="Apagar la máquina (solo bajo demanda, p. ej. Modal) si no hay nada en marcha")
def shutdown():
    if SHUTDOWN_HOOK is None:
        return {"stopping": False, "reason": "always_on"}
    busy = _busy()
    if busy:
        return {"stopping": False, "reason": "busy", "busy": busy}
    log.info("Apagado pedido por LibreTracks: no hay nada en marcha")
    # Después de responder: el apagado espera a que terminen las peticiones en curso.
    threading.Timer(1.0, SHUTDOWN_HOOK).start()
    return {"stopping": True}


@api.get("/analyses/{aid}", tags=["Análisis"],
         summary="Resultado: grupos (voces, batería…) con su pista completa y sus individuales, cuánto suenan y cuáles se sugieren")
def get_analysis(aid: str):
    if not JOB_ID_RE.match(aid) or aid not in _analyses:
        raise HTTPException(404, "Análisis no encontrado")
    return JSONResponse(_analyses[aid], headers={"Cache-Control": "no-store"})


@api.post("/jobs", tags=["Trabajos"], summary="Subir una canción y empezar a separarla")
async def create_job(
    file: UploadFile | None = File(None, description="Audio: WAV, FLAC, MP3, M4A, OGG, AIFF… (o analysis_id)"),
    analysis_id: str | None = Form(None, description="Separar la canción de un análisis previo, sin volver a subirla"),
    options: str | None = Form(None, description="JSON con las opciones (ver JobOptions)"),
    preset: str | None = Form(None, description="Preset: recomendado, libretracks, karaoke, secuencias, todo"),
    mode: str | None = Form(None, description="Atajo de options.mode"),
):
    raw: dict = {}
    if preset:
        if preset not in PRESETS:
            raise HTTPException(422, f"Preset desconocido: {preset}")
        raw.update(PRESETS[preset]["options"])
    if options:
        try:
            raw.update(json.loads(options))
        except json.JSONDecodeError:
            raise HTTPException(422, "options no es un JSON válido")
    if mode:
        raw["mode"] = mode
    opts = normalize_options(raw)

    job_id = uuid.uuid4().hex[:12]
    jd = JOBS / job_id
    if analysis_id:
        meta = _analyses.get(analysis_id) if JOB_ID_RE.match(analysis_id) else None
        if not meta:
            raise HTTPException(404, "Análisis no encontrado")
        # Doble clic: la misma canción con las mismas pistas, ya en cola o separándose,
        # no se separa dos veces; se devuelve la que ya está en marcha.
        wanted = opts.model_dump()
        with _lock:
            same = next((j for j in _jobs.values() if j.get("analysis_id") == analysis_id
                         and j["status"] in ("queued", "running") and j.get("options") == wanted), None)
        if same:
            return {"id": same["id"], "status": same["status"], "url": f"/api/v1/jobs/{same['id']}", "duplicate": True}
        src = ANALYSES / analysis_id / meta["upload_name"]
        jd.mkdir(parents=True)
        upload = jd / src.name
        try:
            os.link(src, upload)  # sin copiar: mismo archivo en disco
        except OSError:
            shutil.copy(src, upload)
        filename = meta["filename"]
    elif file is not None:
        upload = await _receive_upload(file, jd)
        filename = file.filename or "cancion"
    else:
        raise HTTPException(422, "Falta la canción (file) o el análisis (analysis_id)")

    plan = _plan(opts)
    job = {
        "id": job_id,
        "filename": filename,
        "title": opts.title or Path(filename).stem,
        "upload_name": upload.name,
        "analysis_id": analysis_id,
        "mode": opts.mode,
        "options": opts.model_dump(),
        "preset": preset,
        "status": "queued",
        "created_at": time.time(),
        "device": DEVICE,
        "stages": [{"key": s.key, "label": s.label, "status": "pending"} for s in sp.stages_for(opts.mode, plan)],
        "stems": [],
        "error": None,
    }
    with _lock:
        _jobs[job_id] = job
        _pending.append(job_id)
        _save(job)
    _queue.put(job_id)
    return {"id": job_id, "status": "queued", "url": f"/api/v1/jobs/{job_id}"}


@api.get("/jobs", tags=["Trabajos"], summary="Lista de trabajos (más recientes primero)")
def list_jobs(status: str | None = None, limit: int = 100):
    with _lock:
        jobs = sorted(_jobs.values(), key=lambda j: j.get("created_at", 0), reverse=True)
        out = []
        for j in jobs:
            if status and j["status"] != status:
                continue
            p = _public(j)
            out.append({k: p.get(k) for k in ("id", "title", "filename", "mode", "status", "progress", "queue_position",
                                              "created_at", "started_at", "ended_at", "duration", "error", "preset")}
                       | {"tracks": len(_exported(j)) if j.get("stems") else 0})
            if len(out) >= limit:
                break
    return out


@api.get("/jobs/{job_id}", tags=["Trabajos"], summary="Estado, etapas, progreso y pistas de un trabajo")
def get_job(job_id: str):
    _job_dir(job_id)
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Trabajo no encontrado")
        out = _public(job)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


@api.post("/jobs/{job_id}/cancel", tags=["Trabajos"], summary="Cancelar un trabajo en cola o en proceso")
def cancel_job(job_id: str):
    _job_dir(job_id)
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Trabajo no encontrado")
        if job["status"] == "queued":
            if job_id in _pending:
                _pending.remove(job_id)
            job.update(status="canceled", error="Cancelado por el usuario.", ended_at=time.time())
            _save(job)
            return {"ok": True, "status": "canceled"}
        if job["status"] != "running":
            raise HTTPException(409, "El trabajo ya terminó")
        _cancel.add(job_id)
    return {"ok": True, "status": "canceling"}


@api.delete("/jobs/{job_id}", tags=["Trabajos"], summary="Borrar un trabajo y sus pistas del disco")
def delete_job(job_id: str):
    jd = _job_dir(job_id)
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Trabajo no encontrado")
        if job["status"] in ("queued", "running"):
            raise HTTPException(409, "No se puede borrar mientras se procesa: cancélalo primero")
        _jobs.pop(job_id, None)
    shutil.rmtree(jd, ignore_errors=True)
    for f in (DATA / "libretracks").glob(f"*({job_id[:6]}).ltpkg"):
        f.unlink(missing_ok=True)
    return {"ok": True}


def _done_job(job_id: str) -> tuple[Path, dict]:
    jd = _job_dir(job_id)
    job = _jobs.get(job_id)
    if not job or job["status"] != "done":
        raise HTTPException(404, "El trabajo no existe o no ha terminado")
    return jd, job


def _exported(job: dict) -> list[dict]:
    inc = job.get("options", {}).get("include_silent", False)
    return [s for s in job["stems"] if inc or not s.get("silent")]


@api.get("/jobs/{job_id}/stems/{name}", tags=["Descargas"], summary="Una pista: <clave>.wav|flac (descarga), .mp3 (preview), .json (forma de onda)")
def get_stem(job_id: str, name: str):
    jd = _job_dir(job_id)
    job = _jobs.get(job_id)
    m = re.match(r"^([a-z_]+)\.(wav|flac|mp3|json)$", name)
    if not job or not m:
        raise HTTPException(404)
    key, ext = m.groups()
    path = jd / "stems" / f"{key}.{ext}"
    if ext == "mp3" and not path.exists() and job.get("status") == "done":
        # Previsualización bajo demanda (no se crean por adelantado: tiempo y espacio)
        stem = next((s for s in job.get("stems", []) if s["key"] == key), None)
        if stem and (jd / "stems" / f"{key}.{stem.get('ext', 'wav')}").exists():
            try:
                path = make_preview(jd / "stems", key, stem.get("ext", "wav"), float(job.get("preview_gain", 1.0)))
            except Exception as e:
                raise HTTPException(500, f"No se pudo preparar la previsualización: {e}")
    if not path.exists():
        raise HTTPException(404)
    if ext in ("wav", "flac"):
        fname = next((s["filename"] for s in job["stems"] if s["key"] == key), f"{key}.{ext}")
        return FileResponse(path, media_type=f"audio/{ext}", filename=fname)
    media = {"mp3": "audio/mpeg", "json": "application/json"}[ext]
    return FileResponse(path, media_type=media)


@api.get("/jobs/{job_id}/structure", tags=["Descargas"],
         summary="Tempo, compás, tono y partes de la canción (si el trabajo los analizó)")
def job_structure(job_id: str):
    _, job = _done_job(job_id)
    st = job.get("structure")
    if not st:
        raise HTTPException(404, "Este trabajo no analizó tempo ni partes (opción structure)")
    if st.get("error"):
        raise HTTPException(409, f"El análisis de tempo y partes falló: {st['error']}")
    return st


@api.get("/jobs/{job_id}/manifest", tags=["Descargas"], summary="Manifiesto para importar las pistas en otra app")
def manifest(job_id: str):
    _, job = _done_job(job_id)
    opts = job.get("options", {})
    base = f"/api/v1/jobs/{job_id}"
    return {
        "id": job_id, "title": job.get("title") or Path(job["filename"]).stem, "source_filename": job["filename"],
        "duration_seconds": job.get("duration"), "sample_rate": opts.get("sample_rate", 44100),
        "format": opts.get("format", "wav24"), "mode": job.get("mode"), "gain_db": job.get("gain_db", 0.0),
        "tracks": [{"key": s["key"], "name": s.get("name", s["label"]), "label": s["label"], "kind": s.get("kind", "stem"),
                    "group": s["group"], "color": s["color"], "file": s["filename"], "silent": s["silent"],
                    "rms_db": s["rms_db"], "url": f"{base}/stems/{s['key']}.{s.get('ext', 'wav')}"}
                   for s in _exported(job)],
        "zip_url": f"{base}/zip",
    }


@api.get("/jobs/{job_id}/zip", tags=["Descargas"], summary="Todas las pistas en un ZIP")
def get_zip(job_id: str):
    jd, job = _done_job(job_id)
    job["delivered"] = True
    song = safe_name(job.get("title") or Path(job["filename"]).stem)
    if job.get("options", {}).get("ascii_names"):
        song = ascii_name(song)
    # El ZIP se genera al pedirlo y se borra al terminar la descarga (no ocupa disco).
    tmp = jd / f"zip-{uuid.uuid4().hex[:8]}.tmp"
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
        for s in _exported(job):
            z.write(jd / "stems" / f"{s['key']}.{s.get('ext', 'wav')}", arcname=f"{song}/{s['filename']}")
    return FileResponse(tmp, media_type="application/zip", filename=f"{song}.zip",
                        background=BackgroundTask(tmp.unlink, missing_ok=True))


def _ltpkg_name(job: dict) -> str:
    return safe_name(job.get("title") or Path(job["filename"]).stem) + ".ltpkg"


@api.get("/jobs/{job_id}/libretracks.ltpkg", tags=["Descargas"],
         summary="Paquete de canción de LibreTracks (.ltpkg): abrirlo añade la canción al setlist")
def get_ltpkg(job_id: str):
    jd, job = _done_job(job_id)
    job["delivered"] = True  # ya se lo llevaron: no impide apagar
    tmp = jd / f"ltpkg-{uuid.uuid4().hex[:8]}.ltpkg"
    build_ltpkg(job, jd, tmp)
    return FileResponse(tmp, media_type="application/x-libretracks-package", filename=_ltpkg_name(job),
                        background=BackgroundTask(tmp.unlink, missing_ok=True))


@api.post("/jobs/{job_id}/libretracks/open", tags=["Descargas"],
          summary="Enviar a LibreTracks en este equipo: crea el .ltpkg y lo abre con LibreTracks")
def open_in_libretracks(job_id: str, request: Request):
    jd, job = _done_job(job_id)
    if not OPEN_ENABLED or not _is_local(request):
        raise HTTPException(403, "Solo se puede abrir LibreTracks cuando el separador corre en este mismo equipo")
    out_dir = DATA / "libretracks"
    out_dir.mkdir(parents=True, exist_ok=True)
    # Un nombre único por canción: LibreTracks importa desde aquí y luego el archivo sobra
    path = out_dir / f"{Path(_ltpkg_name(job)).stem} ({job_id[:6]}).ltpkg"
    build_ltpkg(job, jd, path)
    try:
        open_with_os(path)
    except Exception as e:
        raise HTTPException(500, f"No se pudo abrir LibreTracks: {e}")
    return {"ok": True, "path": str(path)}


app.include_router(api, prefix="/api/v1")
# Rutas antiguas (/api/...) por compatibilidad, ocultas en la documentación
app.include_router(api, prefix="/api", include_in_schema=False)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(BASE / "static" / "index.html")
