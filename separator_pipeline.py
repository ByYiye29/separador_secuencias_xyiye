"""Pipeline de separación en cascada.

  Máxima calidad
    1. BS-Roformer (viperx 1297)  mezcla       -> voces | instrumental
    2. Mel-Roformer Karaoke       voces        -> voz principal | coros
    3. BS-Roformer-SW             instrumental -> bajo | guitarra | piano
    4. MVSep Mega (53 pistas)     instrumental -> pandereta, congas, percusión, sintes,
                                                  cuerdas, metales, vientos, órgano…
    5. MDX23C DrumSep             lo que no es voz ni instrumento reconocido
                                               -> bombo | caja | toms | hi-hat | ride | crash
    6. "Efectos y ambiente" = instrumental − todas las pistas anteriores (lo que ningún
       modelo reconoce: FX, ruidos, ambiente…). Así la suma de todas las pistas
       reconstruye exactamente la mezcla original.

  Rápido: una sola pasada de Mega sobre la mezcla sustituye a los pasos 1–4
  (voces en una sola pista), y después DrumSep y "Efectos y ambiente".
"""
from __future__ import annotations

import gc
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

log = logging.getLogger("pipeline")

# ---------------------------------------------------------------------------
# Modelos
# ---------------------------------------------------------------------------
M_VOCALS = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
# Su modelo «gemelo» (mismo autor y arquitectura, otro punto del entrenamiento).
# En las mediciones de audio-separator (40 canciones de MUSDB18) es el único que
# mejora al anterior: +0.06 dB de mediana, mejor en 33 de 40. Con dos GPU se
# ejecutan los dos a la vez y se promedian (ensemble): misma duración.
M_VOCALS_2 = "model_bs_roformer_ep_368_sdr_12.9628.ckpt"
M_KARAOKE = "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt"
M_SW6 = "BS-Roformer-SW.ckpt"
M_DEMUCS_6S = "htdemucs_6s.yaml"
M_DRUMSEP = "MDX23C-DrumSep-aufr33-jarredou.ckpt"

# MVSep Mega 53 Stems (ZFTurbo, MIT). No está en el catálogo de audio-separator:
# se descarga de las releases de Music-Source-Separation-Training y se ejecuta
# con roformer_infer.py.
MEGA_RELEASE = "https://github.com/ZFTurbo/Music-Source-Separation-Training/releases/download/v1.0.21/"
MEGA_CKPT = "mvsep_mega_model_bs_roformer_53_stems_v1.ckpt"
MEGA_CONFIG = "mvsep_mega_model_bs_roformer_53_stems.yaml"
MEGA_SHA256 = {
    MEGA_CKPT: "c62820893bbf86d4e734f966bd142d9157cfc8bb8e79e9d8f9ea553f3ff3519f",
    MEGA_CONFIG: "7e198062a251587088adb91215a4f44ab59e67bd62fcc805cf54d6e7dfc51103",
}

# ---------------------------------------------------------------------------
# Catálogo de pistas finales (orden de presentación, etiqueta, grupo, color)
# ---------------------------------------------------------------------------
GROUPS = [
    {"key": "vocals", "label": "Voces"},
    {"key": "instruments", "label": "Instrumentos"},
    {"key": "drums", "label": "Batería"},
    {"key": "percussion", "label": "Percusión"},
    {"key": "fx", "label": "Efectos y ambiente"},
]

STEMS = {
    "vocals":         ("Voces", "vocals", "#ff6b9a"),
    "lead_vocals":    ("Voz principal", "vocals", "#ff6b9a"),
    "backing_vocals": ("Coros", "vocals", "#ffa3c2"),
    "bass":           ("Bajo", "instruments", "#4dabf7"),
    "guitar":         ("Guitarra", "instruments", "#ffa94d"),
    "piano":          ("Piano", "instruments", "#69db7c"),
    "synth":          ("Sintetizadores", "instruments", "#da77f2"),
    "organ":          ("Órgano", "instruments", "#a9e34b"),
    "strings":        ("Cuerdas", "instruments", "#ffc078"),
    "brass":          ("Metales", "instruments", "#fab005"),
    "woodwind":       ("Vientos", "instruments", "#63e6be"),
    "other":          ("Otros", "instruments", "#b197fc"),  # solo trabajos antiguos
    "kick":           ("Bombo", "drums", "#ff8787"),
    "snare":          ("Caja", "drums", "#ffd43b"),
    "toms":           ("Toms", "drums", "#e599f7"),
    "hihat":          ("Hi-hat", "drums", "#66d9e8"),
    "ride":           ("Ride", "drums", "#8ce99a"),
    "crash":          ("Crash", "drums", "#74c0fc"),
    "tambourine":     ("Pandereta", "percussion", "#ffa8a8"),
    "congas":         ("Congas y bongós", "percussion", "#e8590c"),
    "perc_other":     ("Otras percusiones", "percussion", "#f783ac"),
    "fx":             ("Efectos y ambiente", "fx", "#adb5bd"),
}

# Aclaraciones que se muestran bajo el nombre de algunas pistas
HINTS = {
    "toms": "todos los toms juntos",
    "backing_vocals": "armonías y dobles",
    "strings": "violín, viola, chelo, contrabajo",
    "brass": "trompeta, trombón, trompa, tuba",
    "woodwind": "flauta, saxo, clarinete, oboe…",
    "perc_other": "shakers, cencerro, palmas, triángulo…",
    "fx": "FX, ruidos, ambiente y todo lo que no encaja en otra pista",
    "other": "sintes, cuerdas, vientos, percusión, FX…",
}

# Pistas del modelo Mega que se usan directamente: clave final -> nombre en Mega
MEGA_DIRECT = {
    "tambourine": "tambourine",
    "congas": "congas",
    "synth": "synth",
    "organ": "organ",
    "strings": "bowed_strings",
    "brass": "brass",
    "woodwind": "woodwind",
}

# Pistas de Mega que se calculan en cada modo (las demás se omiten: mucho más rápido)
MEGA_STEMS_MAX = sorted(set(MEGA_DIRECT.values()) | {"percussion"})
MEGA_STEMS_FAST = sorted(set(MEGA_STEMS_MAX) | {"vocal", "bass", "guitar", "piano"})

# Nombres en inglés (para exportar con nombres que reconocen DAWs y plantillas)
LABELS_EN = {
    "vocals": "Vocals", "lead_vocals": "Lead Vocal", "backing_vocals": "Backing Vocals",
    "bass": "Bass", "guitar": "Guitar", "piano": "Piano", "synth": "Synth", "organ": "Organ",
    "strings": "Strings", "brass": "Brass", "woodwind": "Woodwinds", "other": "Other",
    "kick": "Kick", "snare": "Snare", "toms": "Toms", "hihat": "Hi-Hat", "ride": "Ride", "crash": "Crash",
    "tambourine": "Tambourine", "congas": "Congas & Bongos", "perc_other": "Other Percussion",
    "fx": "FX & Ambience",
}

# Qué pistas ofrece cada modo (en rápido las voces salen juntas)
MODE_STEMS = {
    "max": [k for k in STEMS if k not in ("vocals", "other")],
    "fast": [k for k in STEMS if k not in ("lead_vocals", "backing_vocals", "other")],
}

# Pistas combinadas (suma exacta de otras pistas): clave -> (es, en, grupo, color, componentes)
COMBINED = {
    "vocals_all": ("Voces (todas)", "Vocals (all)", "combined", "#ff6b9a",
                   ["vocals", "lead_vocals", "backing_vocals"]),
    "drums_all": ("Batería completa", "Drums (full kit)", "combined", "#ff8787", ["kick", "snare", "toms", "hihat", "ride", "crash"]),
    "percussion_all": ("Percusión completa", "Percussion (all)", "combined", "#ffa8a8",
                       ["tambourine", "congas", "perc_other"]),
    "instrumental": ("Instrumental (sin voces)", "Instrumental", "combined", "#4dabf7", ["_instrumental"]),
}

# Instrumentos individuales extra de Mega (se solapan con las pistas principales)
EXTRAS = {
    "accordion": ("Acordeón", "Accordion"), "acoustic-guitar": ("Guitarra acústica", "Acoustic Guitar"),
    "banjo": ("Banjo", "Banjo"), "bassoon": ("Fagot", "Bassoon"), "bells": ("Campanas", "Bells"),
    "cello": ("Chelo", "Cello"), "clarinet": ("Clarinete", "Clarinet"),
    "digital-piano": ("Piano digital", "Digital Piano"), "dobro": ("Dobro", "Dobro"),
    "double-bass": ("Contrabajo", "Double Bass"), "electric-guitar": ("Guitarra eléctrica", "Electric Guitar"),
    "flute": ("Flauta", "Flute"), "french-horn": ("Trompa", "French Horn"),
    "glockenspiel": ("Glockenspiel", "Glockenspiel"), "harmonica": ("Armónica", "Harmonica"),
    "harp": ("Arpa", "Harp"), "harpsichord": ("Clavecín", "Harpsichord"), "keys": ("Teclados (todos)", "Keys (all)"),
    "mandolin": ("Mandolina", "Mandolin"), "marimba": ("Marimba", "Marimba"), "oboe": ("Oboe", "Oboe"),
    "saxophone": ("Saxofón", "Saxophone"), "sitar": ("Sitar", "Sitar"),
    "strings": ("Cuerdas (todas, incluye guitarras)", "Strings (all, incl. guitars)"),
    "timpani": ("Timbales", "Timpani"), "triangle": ("Triángulo", "Triangle"), "trombone": ("Trombón", "Trombone"),
    "trumpet": ("Trompeta", "Trumpet"), "tuba": ("Tuba", "Tuba"), "ukulele": ("Ukelele", "Ukulele"),
    "viola": ("Viola", "Viola"), "violin": ("Violín", "Violin"), "wind": ("Vientos (todos)", "Winds (all)"),
    "wind-chimes": ("Carillón de viento", "Wind Chimes"),
}


def extra_key(mega_name: str) -> str:
    return "x_" + mega_name.replace("-", "_")


EXTRA_BY_KEY = {extra_key(k): k for k in EXTRAS}

# Normalización de los nombres que devuelven los modelos -> clave interna
ALIASES = {
    "vocals": "vocals", "vocal": "vocals",
    "instrumental": "instrumental", "inst": "instrumental", "no_vocals": "instrumental",
    "drums": "drums", "bass": "bass", "other": "other",
    "guitar": "guitar", "piano": "piano",
    "kick": "kick", "snare": "snare", "toms": "toms", "tom": "toms",
    "hh": "hihat", "hihat": "hihat", "hi-hat": "hihat", "hi_hat": "hihat",
    "ride": "ride", "crash": "crash", "cymbals": "cymbals",
}
KIT = ("kick", "snare", "toms", "hihat", "ride", "crash")

# ---------------------------------------------------------------------------
# Dispositivo y precisión
# ---------------------------------------------------------------------------
import torch  # noqa: E402


def _device_kind() -> str:
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


DEVICE_KIND = _device_kind()
HAS_GPU = DEVICE_KIND != "cpu"


def device_name() -> str:
    if DEVICE_KIND == "cuda":
        return "GPU " + torch.cuda.get_device_name(0)
    if DEVICE_KIND == "mps":
        return "GPU Apple (MPS)"
    return "CPU"


def _cpu_bf16_is_faster() -> bool:
    """Mide si esta CPU ejecuta bf16 más rápido que fp32 (CPUs con AVX512-BF16/AMX)."""
    try:
        a = torch.randn(1024, 1024)
        b = torch.randn(1024, 1024)

        def bench(dtype):
            x, y = a.to(dtype), b.to(dtype)
            for _ in range(3):
                x @ y
            t = time.perf_counter()
            for _ in range(15):
                x @ y
            return time.perf_counter() - t

        f32, bf16 = bench(torch.float32), bench(torch.bfloat16)
        log.info("Benchmark CPU: fp32 %.3fs, bf16 %.3fs", f32, bf16)
        return bf16 < 0.8 * f32
    except Exception:
        return False


_bf = os.environ.get("STEM_BF16", "auto").lower()
CPU_BF16 = DEVICE_KIND == "cpu" and (_bf in ("1", "true", "yes") or (_bf == "auto" and _cpu_bf16_is_faster()))

# Solapamiento de ventanas para los modelos Roformer/MDX23C.
# Con GPU se usa 4 (mejor calidad); en CPU 2 (la mitad de tiempo, diferencia mínima).
_ov = os.environ.get("STEM_OVERLAP")
# En Mac (MPS) la GPU comparte la RAM del sistema: se usan los valores de CPU.
OVERLAP = int(_ov) if _ov else (4 if DEVICE_KIND == "cuda" else 2)
# "shifts" de Demucs (modo rápido): promedia varias pasadas desplazadas.
SHIFTS = int(os.environ.get("STEM_DEMUCS_SHIFTS", "2" if HAS_GPU else "1"))
# Longitud de bloque del modelo Mega. Su atención crece con el cuadrado del bloque:
# en CPU, bloques de 5 s son ~3x más rápidos que los 12.8 s nativos y casi igual de buenos.
_mc = os.environ.get("STEM_MEGA_CHUNK")
MEGA_CHUNK = float(_mc) if _mc else (None if DEVICE_KIND == "cuda" else 5.0)


def _total_ram_gb() -> float:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except (ValueError, OSError, AttributeError):
        return 16.0


# Mantener los modelos cargados entre etapas y canciones (ahorra ~1 min por canción).
_cache = os.environ.get("STEM_CACHE_MODELS", "auto").lower()
# En GPU no se guardan por defecto: todos juntos no caben en la memoria de vídeo
# (una T4 de Colab tiene 15 GB) y volver a cargarlos solo cuesta unos segundos.
# (STEM_CACHE_MODELS=1 solo vale para CPU/Mac; en GPU hay que pedirlo con STEM_CACHE_GPU=1.)
if DEVICE_KIND == "cuda":
    CACHE_MODELS = os.environ.get("STEM_CACHE_GPU") == "1"
else:
    CACHE_MODELS = _cache in ("1", "true", "yes") or (_cache == "auto" and _total_ram_gb() >= 12)


def precision_name() -> str:
    if DEVICE_KIND == "cuda":
        return "fp16"
    return "bf16" if CPU_BF16 else "fp32"


def _autocast():
    if CPU_BF16:
        return torch.autocast("cpu", dtype=torch.bfloat16)
    return nullcontext()


@dataclass
class Stage:
    key: str
    label: str


@dataclass
class Plan:
    """Qué etapas hacen falta según las pistas pedidas."""
    split_vocals: bool = True   # separar voz principal y coros (solo modo máximo)
    full: bool = True           # instrumentos, percusión, batería y efectos
    extras: bool = False        # instrumentos individuales extra (Mega 53 completo)


VOCAL_KEYS = {"vocals", "lead_vocals", "backing_vocals"}


def make_plan(mode: str, stems: set[str], combined: set[str], extras: bool) -> Plan:
    split = mode == "max" and bool({"lead_vocals", "backing_vocals"} & stems)
    full = bool(stems - VOCAL_KEYS) or bool(combined - {"vocals_all", "instrumental"})
    return Plan(split_vocals=split, full=full, extras=extras)


def stages_for(mode: str, plan: Plan | None = None) -> list[Stage]:
    plan = plan or Plan()
    st = [Stage("prep", "Preparando audio")]
    if mode == "fast":
        if plan.full:
            st.append(Stage("mega", "Separando voces, bajo, guitarra, piano, percusión, sintes, cuerdas, metales y vientos (MVSep Mega 53)"))
        else:
            st.append(Stage("mega", "Separando voces (MVSep Mega 53)"))
    else:
        st.append(Stage("vocals", "Extrayendo voces (BS‑Roformer)"))
        if plan.split_vocals:
            st.append(Stage("karaoke", "Separando voz principal y coros (Mel‑Roformer)"))
        if plan.full:
            st.append(Stage("sw6", "Separando bajo, guitarra y piano (BS‑Roformer‑SW)"))
            st.append(Stage("mega", "Separando percusión, pandereta, congas, sintes, cuerdas, metales y vientos (MVSep Mega 53)"))
    if plan.full:
        st.append(Stage("drumsep", "Dividiendo la batería: bombo, caja, toms, hi-hat, ride, crash (DrumSep)"))
    if plan.extras:
        st.append(Stage("extras", "Instrumentos individuales extra (MVSep Mega 53 completo)"))
    st.append(Stage("finish", "Exportando pistas, previsualizaciones y formas de onda"))
    return st


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
_STEM_RE = re.compile(r"_\(([^)]+)\)")


def _stem_name(path: Path) -> str:
    """'mix_(Vocals)_model_x.wav' -> 'vocals'"""
    found = _STEM_RE.findall(path.stem)
    raw = (found[-1] if found else path.stem).strip().lower().replace(" ", "_")
    return ALIASES.get(raw, raw)


def read(path: Path) -> np.ndarray:
    """WAV -> (n, 2) float32"""
    return sf.read(str(path), dtype="float32", always_2d=True)[0]


def write(path: Path, data: np.ndarray) -> Path:
    sf.write(str(path), data, 44100, subtype="FLOAT")
    return path


def _fit(x: np.ndarray, n: int) -> np.ndarray:
    if len(x) >= n:
        return x[:n]
    return np.pad(x, ((0, n - len(x)), (0, 0)))


def _make_progress_tqdm(cb: Callable[[float], None]):
    """Sustituto mínimo de tqdm que informa de la fracción completada."""

    class _ProgressTqdm:
        def __init__(self, iterable=None, total=None, *args, **kwargs):
            self.iterable = iterable if iterable is not None else range(total or 0)
            try:
                self.total = total or len(self.iterable)
            except TypeError:
                self.total = 0

        def __len__(self):
            return self.total

        def __iter__(self):
            for i, x in enumerate(self.iterable):
                if self.total:
                    cb(i / self.total)
                yield x
            cb(1.0)

        def update(self, *a, **k):
            pass

        def close(self):
            pass

        def set_description(self, *a, **k):
            pass

    return _ProgressTqdm


def ensure_mega(model_dir: Path) -> tuple[Path, Path]:
    """Descarga (si falta) y verifica el modelo MVSep Mega 53."""
    import hashlib
    import urllib.request

    out = []
    for name in (MEGA_CONFIG, MEGA_CKPT):
        p = model_dir / name
        if not p.exists():
            log.info("Descargando %s…", name)
            tmp = p.with_suffix(p.suffix + ".part")
            urllib.request.urlretrieve(MEGA_RELEASE + name, tmp)
            h = hashlib.sha256()
            with open(tmp, "rb") as f:
                for block in iter(lambda: f.read(1 << 22), b""):
                    h.update(block)
            if h.hexdigest() != MEGA_SHA256[name]:
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"La descarga de {name} está corrupta (checksum distinto).")
            tmp.replace(p)
        out.append(p)
    return out[0], out[1]


# ---------------------------------------------------------------------------
# Caché de modelos (se mantienen cargados entre etapas y canciones)
# ---------------------------------------------------------------------------
_SEPARATORS: dict[str, object] = {}
_MEGA: dict[str, object] = {}


# Pistas que realmente se usan de cada modelo multipista: las demás no se calculan.
PRUNE = {M_SW6: ["bass", "guitar", "piano"]}


def _prune_roformer(sep, keep: list[str]) -> None:
    """Quita los estimadores de máscara de las pistas que no se usan (salida idéntica, ~15% más rápido)."""
    try:
        inst = sep.model_instance
        names = list(inst.model_data_cfgdict.training.instruments)
        idx = [names.index(k) for k in keep]
        m = inst.model_run
        m.mask_estimators = torch.nn.ModuleList([m.mask_estimators[i] for i in idx])
        m.num_stems = len(idx)
        inst.model_data_cfgdict.training.instruments = list(keep)
    except Exception as e:  # versión distinta de audio-separator: se ejecuta completo
        log.warning("No se pudo podar el modelo (%s); se ejecuta completo.", e)


def _get_separator(model: str, model_dir: Path, out_dir: Path):
    from audio_separator.separator import Separator

    sep = _SEPARATORS.get(model)
    if sep is None:
        sep = Separator(
            log_level=logging.WARNING,
            model_file_dir=str(model_dir),
            output_dir=str(out_dir),
            output_format="WAV",
            sample_rate=44100,
            use_soundfile=True,
            use_autocast=DEVICE_KIND == "cuda",
            # Más solapamiento = menos artefactos, pero más tiempo de cálculo.
            mdxc_params={"segment_size": 256, "override_model_segment_size": False, "batch_size": 1,
                         "overlap": OVERLAP, "pitch_shift": 0},
            demucs_params={"segment_size": "Default", "shifts": SHIFTS, "overlap": 0.25, "segments_enabled": True},
        )
        # audio-separator normaliza CADA pista a pico 0.9 por separado, lo que rompe
        # los niveles relativos entre pistas (dejan de sumar la mezcla original).
        # Lo desactivamos: escribimos WAV float, así que no hay riesgo de recorte.
        # (El constructor no admite valores > 1, por eso se asigna después.)
        sep.normalization_threshold = 1e9
        sep.amplification_threshold = 0.0
        sep.load_model(model_filename=model)
        if model in PRUNE:
            _prune_roformer(sep, PRUNE[model])
        if CACHE_MODELS:
            _SEPARATORS[model] = sep
    # reutilizado: solo cambia la carpeta de salida
    sep.output_dir = str(out_dir)
    sep.model_instance.output_dir = str(out_dir)
    return sep


def _get_mega(model_dir: Path, full: bool = False):
    """Mega podado (las pistas que usa el pipeline) o completo (para los extras)."""
    from roformer_infer import RoformerModel

    key = "full" if full else "mega"
    m = _MEGA.get(key)
    if m is None:
        cfg, ckpt = ensure_mega(model_dir)
        # Podado: solo se conservan las pistas que usa el pipeline (de 53) -> menos memoria
        keep = None if full else sorted(set(MEGA_STEMS_MAX) | set(MEGA_STEMS_FAST))
        m = RoformerModel(cfg, ckpt, keep=keep)
        if CACHE_MODELS:
            _MEGA[key] = m
    return m


def _is_oom(error: BaseException) -> bool:
    """¿Se acabó la memoria de la GPU?"""
    if DEVICE_KIND != "cuda":
        return False
    oom = getattr(torch.cuda, "OutOfMemoryError", None)
    return (oom is not None and isinstance(error, oom)) or "out of memory" in str(error).lower()


def _drop_models() -> None:
    """Descarga todos los modelos guardados y libera la GPU."""
    _SEPARATORS.clear()
    _MEGA.clear()
    _free_memory()


def _free_memory() -> None:
    """Libera la memoria de un modelo descargado y la devuelve al sistema (Linux)."""
    gc.collect()
    if DEVICE_KIND == "cuda":
        torch.cuda.empty_cache()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


class Runner:
    def __init__(self, model_dir: Path, work_dir: Path, on_progress: Callable[[float], None] | None = None):
        self.model_dir = model_dir
        self.work_dir = work_dir
        self.on_progress = on_progress or (lambda f: None)

    def _patch_progress(self):
        """Engancha las barras tqdm internas de audio-separator a nuestro callback."""
        import types
        from audio_separator.separator.architectures import mdxc_separator
        from audio_separator.separator.uvr_lib_v5.demucs import apply as demucs_apply

        T = _make_progress_tqdm(self.on_progress)
        saved = (mdxc_separator.tqdm, demucs_apply.tqdm)
        mdxc_separator.tqdm = T
        demucs_apply.tqdm = types.SimpleNamespace(tqdm=T)

        def restore():
            mdxc_separator.tqdm, demucs_apply.tqdm = saved

        return restore

    def run_model(self, model: str, inp: Path, out_sub: str) -> dict[str, Path]:
        """Ejecuta un modelo de audio-separator y devuelve {stem: ruta_wav} (WAV float, 44.1 kHz)."""
        out_dir = self.work_dir / out_sub
        out_dir.mkdir(parents=True, exist_ok=True)
        sep = _get_separator(model, self.model_dir, out_dir)
        self.on_progress(0.0)
        try:
            restore = self._patch_progress()
        except Exception:  # si cambia la estructura interna, seguimos sin progreso fino
            restore = lambda: None
        try:
            try:
                with _autocast():
                    files = sep.separate(str(inp))
            except Exception as error:
                if not _is_oom(error):
                    raise
                # Memoria de vídeo llena: se descarga todo y se repite una vez.
                log.warning("GPU sin memoria en %s; se liberan los modelos y se reintenta.", model)
                del sep
                _drop_models()
                sep = _get_separator(model, self.model_dir, out_dir)
                with _autocast():
                    files = sep.separate(str(inp))
        finally:
            restore()
        result: dict[str, Path] = {}
        for f in files:
            p = Path(f)
            if not p.is_absolute():
                p = out_dir / p
            result[_stem_name(p)] = p
        if not CACHE_MODELS:
            del sep
            _free_memory()
        log.info("%s -> %s", model, sorted(result))
        return result

    def run_mega(self, inp: Path, stems: list[str], full: bool = False) -> dict[str, np.ndarray]:
        """Ejecuta MVSep Mega 53 (solo las pistas pedidas) y devuelve {instrumento: (n, 2)}."""
        m = _get_mega(self.model_dir, full=full)
        mix = read(inp).T.copy()
        try:
            with _autocast():
                res = m.separate(mix, overlap=OVERLAP, chunk_seconds=MEGA_CHUNK, on_progress=self.on_progress, stems=stems)
        except Exception as error:
            if not _is_oom(error):
                raise
            # Memoria de vídeo llena: se descarga todo y se repite con bloques más cortos.
            log.warning("GPU sin memoria en Mega; se reintenta con bloques de 4 s.")
            del m
            _drop_models()
            m = _get_mega(self.model_dir, full=full)
            with _autocast():
                res = m.separate(mix, overlap=OVERLAP, chunk_seconds=4.0, on_progress=self.on_progress, stems=stems)
        out = {k: v.T for k, v in res.items()}  # vistas, sin copiar
        del m
        if not CACHE_MODELS:
            _MEGA.clear()
            _free_memory()
        return out


# ---------------------------------------------------------------------------
# Segunda GPU (Kaggle «T4 x2»): etapas independientes en otro proceso
# ---------------------------------------------------------------------------
def _second_gpu() -> str | None:
    """Identificador de la GPU para el segundo proceso, o None si no hay que usarlo.

    STEM_MULTI_GPU: "0" (por defecto: desactivado, hasta probarlo en GPU reales),
    "auto" (si hay 2 o más GPU NVIDIA), "force" para usarlo siempre (pruebas: en CPU corre en CPU).
    """
    mode = os.environ.get("STEM_MULTI_GPU", "0").lower()
    if mode in ("0", "false", "no", "off"):
        return None
    if mode == "force":
        return _visible_gpus()[1] if DEVICE_KIND == "cuda" and torch.cuda.device_count() >= 2 else ""
    if DEVICE_KIND != "cuda" or torch.cuda.device_count() < 2:
        return None
    return _visible_gpus()[1]


def _vocals_ensemble(gpu2: str | None) -> bool:
    """STEM_VOCALS_ENSEMBLE: "0" (por defecto), "auto" (solo si hay segunda GPU: no
    cuesta tiempo) o "1" (siempre; con una GPU tarda más)."""
    mode = os.environ.get("STEM_VOCALS_ENSEMBLE", "0").lower()
    if mode in ("1", "true", "yes", "on"):
        return True
    return mode == "auto" and gpu2 is not None


def _visible_gpus() -> list[str]:
    vis = os.environ.get("CUDA_VISIBLE_DEVICES")
    if vis:
        return [v.strip() for v in vis.split(",") if v.strip()]
    return [str(i) for i in range(torch.cuda.device_count())]


class _GpuWorker:
    """Lanza gpu_worker.py en otra GPU y traduce sus eventos a on_stage/on_progress.

    Los avisos se entregan siempre desde el hilo principal (pump), así una
    cancelación del usuario se lanza donde el pipeline la espera.
    """

    def __init__(self, gpu: str, model_dir: Path, work_dir: Path, tasks: list[dict]):
        self.tasks = tasks
        self.results: dict[str, dict[str, Path]] = {}
        self.failed: str | None = None
        self.started: set[str] = set()
        self._eof = False
        self._last_event = time.monotonic()
        # Si el segundo proceso pasa este tiempo sin dar señales, se da por colgado.
        self._timeout = float(os.environ.get("STEM_WORKER_TIMEOUT", "600"))
        self._events: "queue.Queue[dict | None]" = queue.Queue()
        env = {**os.environ, "CUDA_VISIBLE_DEVICES": gpu, "STEM_MULTI_GPU": "0", "PYTHONUNBUFFERED": "1"}
        spec = json.dumps({"model_dir": str(model_dir), "work_dir": str(work_dir), "tasks": tasks})
        self._log = open(work_dir / "gpu_worker.log", "a")
        self.proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve().with_name("gpu_worker.py")), spec],
            stdout=subprocess.PIPE, stderr=self._log, text=True, env=env)
        threading.Thread(target=self._read, daemon=True).start()
        log.info("Segunda GPU (%s): %s", gpu or "CPU", [t["key"] for t in tasks])

    def _read(self) -> None:
        for line in self.proc.stdout:
            if line.startswith("@@LT "):
                try:
                    self._events.put(json.loads(line[5:]))
                except ValueError:
                    pass
        self._events.put(None)

    def pump(self, on_stage, on_progress) -> bool:
        """Entrega los eventos pendientes. False cuando el proceso ya terminó y no queda nada."""
        while not self._eof:
            try:
                ev = self._events.get_nowait()
            except queue.Empty:
                return True
            if ev is None:
                # Se recuerda: el fin puede llegar durante un aviso de progreso de Mega,
                # antes de que wait() lo busque.
                self._eof = True
                break
            self._last_event = time.monotonic()
            if "start" in ev:
                self.started.add(ev["start"])
                on_stage(ev["start"], "running")
            elif "progress" in ev and on_progress and ev["progress"]:
                on_progress(ev["progress"], ev["frac"])
            elif "done" in ev:
                self.results[ev["done"]] = {k: Path(v) for k, v in ev["files"].items()}
                on_stage(ev["done"], "done")
            elif "error" in ev:
                self.failed = ev.get("message") or "error"
        return False

    def wait(self, on_stage, on_progress) -> None:
        while self.pump(on_stage, on_progress):
            if time.monotonic() - self._last_event > self._timeout:
                # Colgado: se detiene y lo que no terminó se repite en la GPU principal.
                self.failed = f"sin respuesta durante {self._timeout:.0f} s"
                self.proc.kill()
                break
            time.sleep(0.2)
        self.proc.wait()
        self._log.close()
        if self.proc.returncode and not self.failed:
            self.failed = f"el proceso terminó con código {self.proc.returncode}"
        if self.failed:
            log.warning("La segunda GPU falló (%s); se repite en la principal. Detalle en gpu_worker.log",
                        self.failed)

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self._log.close()


def run_extras(r: "Runner", instrumental: Path, xdir: Path, n: int) -> dict[str, Path]:
    """Instrumentos individuales extra con Mega 53 completo -> {clave: ruta}."""
    xdir.mkdir(exist_ok=True)
    res = r.run_mega(instrumental, list(EXTRAS), full=True)
    out = {}
    for name in EXTRAS:
        key = extra_key(name)
        out[key] = write(xdir / f"{key}.wav", _fit(res[name], n))
    del res
    return out


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------
def run_pipeline(
    mode: str,
    input_wav: Path,
    work_dir: Path,
    model_dir: Path,
    on_stage: Callable[[str, str], None],
    on_progress: Callable[[str, float], None] | None = None,
    plan: Plan | None = None,
) -> dict[str, Path]:
    """Ejecuta el pipeline. `on_stage(key, status)` informa de cada etapa y
    `on_progress(key, fracción)` del avance dentro de la etapa (ambos pueden
    lanzar una excepción para cancelar el trabajo).

    Devuelve {clave_pista: ruta_wav}: las pistas finales, "_instrumental"
    (mezcla − voces, exacto) y, si se pidieron, los extras "x_*".
    """
    plan = plan or Plan()
    current = {"key": None}
    workers: list[_GpuWorker] = []

    def progress(f: float) -> None:
        if on_progress and current["key"]:
            on_progress(current["key"], f)
        for w in workers:  # avisos de la segunda GPU, desde este hilo
            w.pump(on_stage, on_progress)

    r = Runner(model_dir, work_dir, progress)
    gpu2 = _second_gpu() if mode != "fast" else None
    final: dict[str, Path] = {}

    def stage(key: str):
        class _Ctx:
            def __enter__(self_):
                current["key"] = key
                on_stage(key, "running")

            def __exit__(self_, exc_type, exc, tb):
                on_stage(key, "error" if exc_type else "done")
                return False

        return _Ctx()

    try:
        return _run_stages(mode, input_wav, work_dir, model_dir, on_stage, on_progress, plan,
                           r, stage, final, workers, gpu2)
    finally:
        for w in workers:  # cancelación o error: no dejar el segundo proceso vivo
            w.kill()


def _run_stages(mode, input_wav, work_dir, model_dir, on_stage, on_progress, plan,
                r, stage, final, workers, gpu2) -> dict[str, Path]:
    n = len(read(input_wav))
    mdir = work_dir / "mega"
    mdir.mkdir(exist_ok=True)

    def run_local(task: dict) -> dict[str, Path]:
        with stage(task["key"]):
            return r.run_model(task["model"], Path(task["input"]), task["out_sub"])

    def join(worker: _GpuWorker) -> None:
        worker.wait(on_stage, on_progress)
        workers.remove(worker)

    # 1-3. Voces + instrumentos principales ---------------------------------
    mg = None
    side_tasks: list[dict] = []
    side_res: dict[str, dict[str, Path]] = {}
    side_worker = None
    silent = False
    if mode == "fast":
        # Una sola pasada de Mega sobre la mezcla completa. HTDemucs metía efectos y
        # congas en la voz (42%); Mega los clasifica mucho mejor con un coste similar.
        with stage("mega"):
            mg = r.run_mega(input_wav, MEGA_STEMS_FAST if plan.full else ["vocal"])
            final["vocals"] = write(mdir / "vocals.wav", _fit(mg["vocal"], n))
            instrumental = write(work_dir / "instrumental.wav", read(input_wav) - read(final["vocals"]))
            if plan.full:
                for k in ("bass", "guitar", "piano"):
                    final[k] = write(mdir / f"{k}.wav", _fit(mg[k], n))
    else:
        ensemble = _vocals_ensemble(gpu2)
        vocals_worker = None
        if ensemble and gpu2 is not None:
            vocals_worker = _GpuWorker(gpu2, model_dir, work_dir, [{
                "key": "vocals2", "kind": "model", "model": M_VOCALS_2,
                "input": str(input_wav), "out_sub": "vocals2"}])
            workers.append(vocals_worker)
        with stage("vocals"):
            s = r.run_model(M_VOCALS, input_wav, "vocals")
            vocals, instrumental = s["vocals"], s["instrumental"]
            if ensemble:
                v2 = None
                if vocals_worker is not None:
                    join(vocals_worker)
                    v2 = vocals_worker.results.get("vocals2", {}).get("vocals")
                if v2 is None:  # sin segunda GPU (o falló): aquí mismo
                    v2 = r.run_model(M_VOCALS_2, input_wav, "vocals2")["vocals"]
                mix = read(input_wav)
                avg = (_fit(read(vocals), len(mix)) + _fit(read(v2), len(mix))) * 0.5
                vocals = write(work_dir / "vocals_ens.wav", avg)
                # Instrumental exacto: mezcla − voz promediada (las dos pistas suman la mezcla)
                instrumental = write(work_dir / "instrumental_ens.wav", mix - avg)
                del mix, avg
        if plan.split_vocals:
            v = read(vocals)
            silent = float(np.sqrt(np.mean(v ** 2))) < 10 ** (-55 / 20)
            if silent:
                # Canción instrumental: no hace falta separar voz principal y coros
                with stage("karaoke"):
                    final["lead_vocals"] = vocals
                    final["backing_vocals"] = write(work_dir / "backing_empty.wav", np.zeros_like(v))
            del v
        # Voz principal/coros y bajo/guitarra/piano no dependen de Mega: con dos GPU
        # van en la segunda mientras Mega ocupa la primera.
        if plan.split_vocals and not silent:
            side_tasks.append({"key": "karaoke", "kind": "model", "model": M_KARAOKE,
                               "input": str(vocals), "out_sub": "karaoke"})
        if plan.full:
            side_tasks.append({"key": "sw6", "kind": "model", "model": M_SW6,
                               "input": str(instrumental), "out_sub": "sw6"})
        if gpu2 is not None and plan.full and side_tasks:
            side_worker = _GpuWorker(gpu2, model_dir, work_dir, side_tasks)
            workers.append(side_worker)
        else:
            for task in side_tasks:
                side_res[task["key"]] = run_local(task)

    def apply_side() -> None:
        """Pistas de karaoke y SW6, en el mismo orden que sin segunda GPU (mismas sumas)."""
        if mode != "fast":
            if plan.split_vocals:
                if not silent:
                    # El modelo karaoke llama "Vocals" a la voz principal e "Instrumental" a los coros
                    final["lead_vocals"] = side_res["karaoke"]["vocals"]
                    final["backing_vocals"] = side_res["karaoke"]["instrumental"]
            else:
                final["vocals"] = vocals
            if plan.full:
                for k in ("bass", "guitar", "piano"):
                    final[k] = side_res["sw6"][k]
        final["_instrumental"] = instrumental

    if side_worker is None:
        apply_side()

    if plan.full:
        # 4. Percusión y desglose de "otros" con MVSep Mega 53 ---------------
        mfinal: dict[str, Path] = {}
        with stage("mega") if mode != "fast" else nullcontext():
            if mode != "fast":
                mg = r.run_mega(instrumental, MEGA_STEMS_MAX)
            for key, name in MEGA_DIRECT.items():
                mfinal[key] = write(mdir / f"{key}.wav", _fit(mg[name], n))
            # "percussion" en Mega es jerárquica: incluye pandereta y congas
            perc_total = _fit(mg["percussion"], n)
            mfinal["perc_other"] = write(mdir / "perc_other.wav",
                                         perc_total - _fit(mg["tambourine"], n) - _fit(mg["congas"], n))
            mg = None
            del perc_total
        if side_worker is not None:
            join(side_worker)
            side_res.update(side_worker.results)
            for task in side_tasks:  # lo que la segunda GPU no terminó se hace aquí
                if task["key"] not in side_res:
                    side_res[task["key"]] = run_local(task)
            apply_side()
        final.update(mfinal)

        # Con dos GPU, los instrumentos extra van en la segunda mientras esta divide la batería.
        extras_worker = None
        if plan.extras and gpu2 is not None:
            extras_worker = _GpuWorker(gpu2, model_dir, work_dir, [{
                "key": "extras", "kind": "extras", "input": str(instrumental),
                "out_dir": str(work_dir / "extras"), "n": n}])
            workers.append(extras_worker)

        # DrumSep recibe TODO lo que no es voz ni instrumento/percusión reconocidos
        # (instrumental − bajo − guitarra − piano − pistas de Mega). Así no se pierde
        # la batería aunque Mega no la reconozca (pasó en una canción real: bombo y
        # caja acababan en "Efectos"). Lo que DrumSep no reconoce como batería queda
        # en "Efectos y ambiente".
        rest = _fit(read(instrumental), n)
        for k, p in final.items():
            if k not in VOCAL_KEYS and k != "_instrumental":
                rest = rest - _fit(read(p), n)
        kit_in = write(work_dir / "kit_in.wav", rest)
        del rest

        # 5. Piezas de la batería --------------------------------------------
        with stage("drumsep"):
            s = r.run_model(M_DRUMSEP, kit_in, "drumsep")
            for k in KIT:
                if k in s:
                    final[k] = s[k]
            if "cymbals" in s and "ride" not in s:
                final["crash"] = s["cymbals"]

        # 6. Efectos y ambiente = lo que ninguna pista explica ----------------
        inst = read(instrumental)
        acc = np.zeros_like(inst)
        for k, p in final.items():
            if k in VOCAL_KEYS or k == "_instrumental":
                continue
            acc += _fit(read(p), len(inst))
        final["fx"] = write(work_dir / "fx.wav", inst - acc)
        del inst, acc

        if extras_worker is not None:
            join(extras_worker)
            if "extras" in extras_worker.results:
                final.update(extras_worker.results["extras"])
            else:
                with stage("extras"):
                    final.update(run_extras(r, instrumental, work_dir / "extras", n))
            return final
    mg = None

    # 7. Instrumentos individuales extra (opcional) --------------------------
    if plan.extras:
        with stage("extras"):
            final.update(run_extras(r, instrumental, work_dir / "extras", n))
    return final
