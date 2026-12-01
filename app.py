"""Stem Splitter: servidor web.

Arranque:  uvicorn app:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import traceback
import uuid
import zipfile
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

import separator_pipeline as sp

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("STEM_DATA_DIR", BASE / "data"))
JOBS = DATA / "jobs"
MODELS = Path(os.environ.get("STEM_MODEL_DIR", BASE / "models"))
MAX_UPLOAD_MB = int(os.environ.get("STEM_MAX_UPLOAD_MB", "300"))
KEEP_DAYS = float(os.environ.get("STEM_KEEP_DAYS", "7"))
# PCM_24 (por defecto) = WAV 24 bits, compatible con cualquier reproductor y DAW.
# FLOAT = WAV 32 bits coma flotante (algunos reproductores, p. ej. de móvil, no lo abren).
WAV_SUBTYPE = os.environ.get("STEM_WAV_SUBTYPE", "PCM_24")
# Calidad de las previsualizaciones MP3 que se escuchan en la web (las descargas siempre son WAV)
PREVIEW_BITRATE = os.environ.get("STEM_PREVIEW_BITRATE", "192k")

DEVICE = sp.device_name()

for d in (JOBS, MODELS):
    d.mkdir(parents=True, exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

app = FastAPI(title="Stem Splitter")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

# ---------------------------------------------------------------------------
# Estado de trabajos (persistido en data/jobs/<id>/job.json)
# ---------------------------------------------------------------------------
_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_queue: "queue.Queue[str]" = queue.Queue()
_pending: list[str] = []
JOB_ID_RE = re.compile(r"^[a-f0-9]{12}$")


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


def _set_progress(job_id: str, key: str, frac: float) -> None:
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

# ---------------------------------------------------------------------------
# Utilidades de audio
# ---------------------------------------------------------------------------
_SAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_name(s: str) -> str:
    s = _SAFE.sub("_", s).strip(" .")
    return s[:120] or "cancion"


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


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------
def process(job_id: str) -> None:
    job = _jobs[job_id]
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

        # 2. Separación
        stems = sp.run_pipeline(
            job["mode"], mix, work, MODELS,
            lambda k, s: _set_stage(job_id, k, s),
            lambda k, f: _set_progress(job_id, k, f),
        )

        # 3. Exportación: WAV final, preview MP3 y forma de onda
        _set_stage(job_id, "finish", "running")
        song = safe_name(Path(job["filename"]).stem)
        order = [k for k in sp.STEMS if k in stems]
        # Pico máximo entre todas las pistas (pueden superar 1.0 por cancelaciones de fase)
        gmax = 0.0
        for k in order:
            d = sf.read(str(stems[k]), dtype="float32", always_2d=True)[0]
            gmax = max(gmax, float(np.abs(d).max()) if d.size else 0.0)
        gmax = gmax or 1.0
        # Ganancia COMÚN para formatos que no admiten > 0 dBFS (24 bits y previews MP3):
        # así se evita recortar sin alterar el balance entre pistas.
        common = min(1.0, 0.989 / gmax)
        wav_gain = 1.0 if WAV_SUBTYPE == "FLOAT" else common

        result = []
        for i, key in enumerate(order, 1):
            label, group, color = sp.STEMS[key]
            data = sf.read(str(stems[key]), dtype="float32", always_2d=True)[0]
            fname = f"{song} - {i:02d} {safe_name(label)}.wav"
            wav = out / f"{key}.wav"
            sf.write(str(wav), data * wav_gain, 44100, subtype=WAV_SUBTYPE)
            prev = work / f"prev_{key}.wav"
            sf.write(str(prev), data * common, 44100, subtype="FLOAT")
            ffmpeg("-i", str(prev), "-c:a", "libmp3lame", "-b:a", PREVIEW_BITRATE, str(out / f"{key}.mp3"))
            prev.unlink(missing_ok=True)
            peaks = compute_peaks(data)
            # Normalización global con curva de raíz para que las pistas suaves se vean
            vis = np.sqrt(np.clip(peaks / gmax, 0, 1))
            (out / f"{key}.json").write_text(json.dumps({"peaks": [round(float(x), 3) for x in vis]}))
            rms = float(np.sqrt(np.mean(np.square(data)))) if data.size else 0.0
            peak = float(np.abs(data).max()) if data.size else 0.0
            result.append({
                "key": key, "label": label, "hint": sp.HINTS.get(key, ""), "group": group, "color": color, "filename": fname,
                "silent": peak < 0.01 or rms < 0.0015,
                "rms_db": round(20 * np.log10(max(rms, 1e-9)), 1),
            })
        _set_stage(job_id, "finish", "done")
        _update(job_id, status="done", ended_at=time.time(), stems=result)
        shutil.rmtree(work, ignore_errors=True)
        log.info("Trabajo %s terminado en %.0f s", job_id, time.time() - job["started_at"])
    except Exception as e:
        log.error("Trabajo %s falló:\n%s", job_id, traceback.format_exc())
        with _lock:
            for s in job["stages"]:
                if s["status"] == "running":
                    s["status"] = "error"
        _update(job_id, status="error", error=f"{type(e).__name__}: {e}", ended_at=time.time())


def worker() -> None:
    while True:
        job_id = _queue.get()
        with _lock:
            if job_id in _pending:
                _pending.remove(job_id)
        try:
            process(job_id)
        finally:
            _queue.task_done()


threading.Thread(target=worker, daemon=True, name="stem-worker").start()

# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")


@app.post("/api/jobs")
async def create_job(file: UploadFile = File(...), mode: str = Form("max")):
    if mode not in ("max", "fast"):
        raise HTTPException(400, "Modo no válido")
    job_id = uuid.uuid4().hex[:12]
    jd = JOBS / job_id
    jd.mkdir(parents=True)
    ext = Path(file.filename or "audio").suffix.lower()[:8] or ".bin"
    upload = jd / f"upload{ext}"
    size = 0
    with upload.open("wb") as f:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > MAX_UPLOAD_MB << 20:
                f.close()
                shutil.rmtree(jd, ignore_errors=True)
                raise HTTPException(413, f"El archivo supera el límite de {MAX_UPLOAD_MB} MB")
            f.write(chunk)

    job = {
        "id": job_id,
        "filename": file.filename or "cancion",
        "upload_name": upload.name,
        "mode": mode,
        "status": "queued",
        "created_at": time.time(),
        "device": DEVICE,
        "stages": [{"key": s.key, "label": s.label, "status": "pending"} for s in sp.stages_for(mode)],
        "stems": [],
        "error": None,
    }
    with _lock:
        _jobs[job_id] = job
        _pending.append(job_id)
        _save(job)
    _queue.put(job_id)
    return {"id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    _job_dir(job_id)
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Trabajo no encontrado")
        out = json.loads(json.dumps(job))
        out["queue_position"] = _pending.index(job_id) + 1 if job_id in _pending else 0
    base = f"/api/jobs/{job_id}"
    out["groups"] = sp.GROUPS
    for s in out["stems"]:
        k = s["key"]
        s["wav_url"] = f"{base}/stems/{k}.wav"
        s["preview_url"] = f"{base}/stems/{k}.mp3"
        s["peaks_url"] = f"{base}/stems/{k}.json"
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


@app.get("/api/jobs/{job_id}/stems/{name}")
def get_stem(job_id: str, name: str):
    jd = _job_dir(job_id)
    job = _jobs.get(job_id)
    m = re.match(r"^([a-z_]+)\.(wav|mp3|json)$", name)
    if not job or not m:
        raise HTTPException(404)
    key, ext = m.groups()
    path = jd / "stems" / f"{key}.{ext}"
    if not path.exists():
        raise HTTPException(404)
    if ext == "wav":
        fname = next((s["filename"] for s in job["stems"] if s["key"] == key), f"{key}.wav")
        return FileResponse(path, media_type="audio/wav", filename=fname)
    media = {"mp3": "audio/mpeg", "json": "application/json"}[ext]
    return FileResponse(path, media_type=media)


@app.get("/api/jobs/{job_id}/zip")
def get_zip(job_id: str):
    jd = _job_dir(job_id)
    job = _jobs.get(job_id)
    if not job or job["status"] != "done":
        raise HTTPException(404)
    song = safe_name(Path(job["filename"]).stem)
    # El ZIP se genera al pedirlo y se borra al terminar la descarga (no ocupa disco).
    tmp = jd / f"zip-{uuid.uuid4().hex[:8]}.tmp"
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as z:
        for s in job["stems"]:
            z.write(jd / "stems" / f"{s['key']}.wav", arcname=f"{song}/{s['filename']}")
    return FileResponse(tmp, media_type="application/zip", filename=f"{song} - pistas.zip",
                        background=BackgroundTask(tmp.unlink, missing_ok=True))


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    """Borra la canción y sus pistas del disco."""
    jd = _job_dir(job_id)
    with _lock:
        job = _jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Trabajo no encontrado")
        if job["status"] in ("queued", "running"):
            raise HTTPException(409, "No se puede borrar mientras se procesa")
        _jobs.pop(job_id, None)
    shutil.rmtree(jd, ignore_errors=True)
    return {"ok": True}
