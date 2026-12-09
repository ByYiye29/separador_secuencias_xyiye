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
# Calidad «ultra» (Modal con H100: STEM_QUALITY=ultra). Donde más se oyen los ruidos es
# en la división voz / instrumental (restos de voz en los instrumentos, instrumento que
# se cuela en la voz) y en voz principal / coros: ahí se promedian varios modelos de
# arquitecturas distintas, que se equivocan en sitios distintos, así que el promedio
# limpia lo que uno solo deja. Combinaciones de la guía de la comunidad (deton24) que
# trae audio-separator («vocal_balanced» y «karaoke»), más los dos BS-Roformer de siempre.
QUALITY = os.environ.get("STEM_QUALITY", "max").strip().lower()
ULTRA = QUALITY == "ultra"
VOCALS_ULTRA = (
    M_VOCALS,                                     # BS-Roformer viperx 1297
    M_VOCALS_2,                                   # su gemelo (ep 368)
    "bs_roformer_vocals_resurrection_unwa.ckpt",  # BS-Roformer Resurrection (unwa)
    "melband_roformer_big_beta6x.ckpt",           # Mel-Roformer Big Beta 6X (unwa)
)
# Quita la voz que queda en el instrumental antes de separar los instrumentos (unwa/97chris).
M_BLEED = "mel_band_roformer_bleed_suppressor_v1.ckpt"
# Bajo/guitarra/piano: BS-Roformer-SW y Mega promediados (SW pesa más: es el mejor en estos).
SW_WEIGHT = 2.0 / 3.0
# Limpieza de silencios: en una pista, lo que suena este tanto por debajo de su nivel
# fuerte es resto de otros instrumentos (bleed): de -45 dB hacia abajo se va bajando y
# a -60 dB ya no queda. Va a «Efectos y ambiente»: la suma sigue siendo la mezcla exacta.
CLEAN_FULL_DB = float(os.environ.get("STEM_CLEAN_FULL_DB", "-45"))
CLEAN_ZERO_DB = float(os.environ.get("STEM_CLEAN_ZERO_DB", "-60"))
KARAOKE_ULTRA = (
    M_KARAOKE,                                    # Mel-Roformer karaoke aufr33/viperx
    "mel_band_roformer_karaoke_gabox_v2.ckpt",
    "mel_band_roformer_karaoke_becruily.ckpt",
)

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
    {"key": "guide", "label": "Click y guía"},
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
    # Solo si la grabación lo trae (un cover, un video en vivo): el metrónomo que se coló.
    "click":          ("Click grabado", "guide", "#ced4da"),
    # Derivadas (solo si se piden): canales de otras pistas, en mono
    "overhead_l":     ("Overhead L", "drums", "#91a7ff"),
    "overhead_r":     ("Overhead R", "drums", "#91a7ff"),
    "guitar_l":       ("Guitarra L", "instruments", "#ffc078"),
    "guitar_r":       ("Guitarra R", "instruments", "#ffc078"),
}

# Pistas derivadas: clave -> (pistas de origen, canal). No entran en los presets:
# solo se hacen si se eligen.
DERIVED = {
    "overhead_l": (("ride", "crash"), 0), "overhead_r": (("ride", "crash"), 1),
    "guitar_l": (("guitar",), 0), "guitar_r": (("guitar",), 1),
}

# Aclaraciones que se muestran bajo el nombre de algunas pistas
HINTS = {
    "toms": "todos los toms juntos",
    "backing_vocals": "armonías y dobles",
    "strings": "violín, viola, chelo, contrabajo",
    "brass": "trompeta, trombón, trompa, tuba",
    "woodwind": "flauta, saxo, clarinete, oboe…",
    "perc_other": "shakers, cencerro, palmas, güiro… (lo que no tiene modelo propio)",
    "click": "el metrónomo que se oía en la grabación (sale solo si lo hay)",
    "fx": "FX, ruidos, ambiente y todo lo que no encaja en otra pista",
    "other": "sintes, cuerdas, vientos, percusión, FX…",
    "overhead_l": "platos (ride + crash), canal izquierdo, en mono",
    "overhead_r": "platos (ride + crash), canal derecho, en mono",
    "guitar_l": "guitarras del lado izquierdo, en mono (útil si hay una guitarra a cada lado)",
    "guitar_r": "guitarras del lado derecho, en mono (útil si hay una guitarra a cada lado)",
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
    "click": "Recorded click",
    "overhead_l": "Overhead L", "overhead_r": "Overhead R", "guitar_l": "Guitar L", "guitar_r": "Guitar R",
}

# Qué pistas ofrece cada modo (en rápido las voces salen juntas)
MODE_STEMS = {
    "max": [k for k in STEMS if k not in ("vocals", "other", "click") and k not in DERIVED],
    "fast": [k for k in STEMS if k not in ("lead_vocals", "backing_vocals", "other", "click") and k not in DERIVED],
}
# Lo que se puede pedir explícitamente en cada modo (incluye las derivadas)
MODE_ALLOWED = {m: v + list(DERIVED) for m, v in MODE_STEMS.items()}

# Pistas combinadas (suma exacta de otras pistas): clave -> (es, en, grupo, color, componentes)
COMBINED = {
    "vocals_all": ("Voces (todas)", "Vocals (all)", "combined", "#ff6b9a",
                   ["vocals", "lead_vocals", "backing_vocals"]),
    "drums_all": ("Batería completa", "Drums (full kit)", "combined", "#ff8787", ["kick", "snare", "toms", "hihat", "ride", "crash"]),
    "percussion_all": ("Percusión completa", "Percussion (all)", "combined", "#ffa8a8",
                       ["tambourine", "congas", "perc_other"]),
    "instrumental": ("Instrumental (sin voces)", "Instrumental", "combined", "#4dabf7", ["_instrumental"]),
    "keys_all": ("Teclados (todos)", "Keys (all)", "combined", "#69db7c", ["piano", "synth", "organ"]),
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
# En «ultra» 8 (como en UVR): ventanas más solapadas = sin costuras entre bloques.
OVERLAP = int(_ov) if _ov else ((8 if ULTRA else 4) if DEVICE_KIND == "cuda" else 2)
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
    # Lo que sigue permite saltarse trabajo cuando se eligen pistas concretas.
    # Por defecto (None/True) se hace todo, como siempre.
    drums: bool = True          # batería pieza a pieza (DrumSep) y «Efectos y ambiente»
    sw6: bool = True            # bajo, guitarra y piano (BS-Roformer-SW)
    mega_stems: tuple | None = None    # pistas de Mega en modo máximo (None = todas las de siempre)
    extras_names: tuple | None = None  # instrumentos extra elegidos (None = todos)
    derived: tuple = ()                # pistas derivadas pedidas (overhead L/R, guitarra L/R)
    structure: bool = False            # tempo, compás, tono y partes para LibreTracks (structure.py)
    click: bool = False                # buscar y sacar un click grabado (clicks.py)


VOCAL_KEYS = {"vocals", "lead_vocals", "backing_vocals"}
PERC_KEYS = {"tambourine", "congas", "perc_other"}


def make_plan(mode: str, stems: set[str], combined: set[str], extras: bool,
              extras_names: list[str] | None = None) -> Plan:
    """Etapas necesarias para las pistas pedidas.

    Si se pide la batería por piezas o «Efectos y ambiente» se hace TODO lo de
    siempre, porque esas pistas son «lo que sobra» al restar las demás y sin
    ellas saldrían peor. Si no, se omite lo que no aporta a ninguna pista pedida
    (las pistas que se calculan salen idénticas: los modelos no cambian).
    """
    split = mode == "max" and bool({"lead_vocals", "backing_vocals"} & stems)
    full = bool(stems - VOCAL_KEYS) or bool(combined - {"vocals_all", "instrumental"})
    drums = full and (bool((set(KIT) | {"fx", "overhead_l", "overhead_r"}) & stems) or "drums_all" in combined)
    sw6 = full and (drums or bool({"bass", "guitar", "piano", "guitar_l", "guitar_r"} & stems)
                    or "keys_all" in combined)
    mega_stems = None
    if mode == "max" and full and not drums:
        names = {MEGA_DIRECT[k] for k in MEGA_DIRECT if k in stems}
        if "keys_all" in combined:
            names |= {MEGA_DIRECT["synth"], MEGA_DIRECT["organ"]}
        if PERC_KEYS & stems or "percussion_all" in combined:
            names |= {"percussion", "tambourine", "congas"}
        mega_stems = tuple(sorted(names))
    names_x = tuple(n for n in EXTRAS if n in set(extras_names)) if extras_names else None
    return Plan(split_vocals=split, full=full, extras=extras, drums=drums, sw6=sw6,
                mega_stems=mega_stems, extras_names=names_x,
                derived=tuple(k for k in DERIVED if k in stems))


def stages_for(mode: str, plan: Plan | None = None) -> list[Stage]:
    plan = plan or Plan()
    st = [Stage("prep", "Preparando audio")]
    if plan.click:
        st.append(Stage("click", "Buscando un click grabado en el audio (y sacándolo de las pistas)"))
    if mode == "fast":
        if plan.full:
            st.append(Stage("mega", "Separando voces, bajo, guitarra, piano, percusión, sintes, cuerdas, metales y vientos (MVSep Mega 53)"))
        else:
            st.append(Stage("mega", "Separando voces (MVSep Mega 53)"))
    else:
        st.append(Stage("vocals", "Extrayendo voces (BS‑Roformer)"))
        if plan.split_vocals:
            st.append(Stage("karaoke", "Separando voz principal y coros (Mel‑Roformer)"))
        if plan.full and plan.sw6:
            st.append(Stage("sw6", "Separando bajo, guitarra y piano (BS‑Roformer‑SW)"))
        if plan.full and (plan.mega_stems is None or plan.mega_stems):
            st.append(Stage("mega", "Separando percusión, pandereta, congas, sintes, cuerdas, metales y vientos (MVSep Mega 53)"))
    if plan.full and plan.drums:
        st.append(Stage("drumsep", "Dividiendo la batería: bombo, caja, toms, hi-hat, ride, crash (DrumSep)"))
    if plan.extras:
        st.append(Stage("extras", "Instrumentos individuales extra (MVSep Mega 53 completo)"))
    if plan.structure:
        st.append(Stage("structure", "Analizando tempo, compás, tono y partes de la canción (Beat This! + All-In-One)"))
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

    def run_model_part(self, model: str, inp: Path, out_sub: str, part: int, parts: int) -> dict[str, Path]:
        """Como run_model, cuando una etapa ejecuta varios modelos seguidos: el avance
        de la etapa va de 0 a 1 entre todos (no vuelve a 0 con cada modelo)."""
        base = self.on_progress
        if parts > 1:
            self.on_progress = lambda f: base((part + f) / parts)
        try:
            return self.run_model(model, inp, out_sub)
        finally:
            self.on_progress = base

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
# Análisis previo: qué suena en la canción (para elegir pistas antes de separar)
# ---------------------------------------------------------------------------
def analysis_excerpt(mix: np.ndarray, sr: int = 44100, pieces: int = 8, seconds: float = 8.0) -> np.ndarray:
    """Fragmentos repartidos por toda la canción (n, 2). Canciones cortas: entera."""
    n = len(mix)
    seg = int(seconds * sr)
    if n <= pieces * seg * 1.5:
        return mix
    lo, hi = int(n * 0.03), int(n * 0.97) - seg
    starts = np.linspace(lo, hi, pieces).astype(int)
    return np.concatenate([mix[s:s + seg] for s in starts])


def analyze_levels(excerpt: np.ndarray, model_dir: Path, on_progress=None) -> dict[str, float]:
    """Nivel (RMS, dB relativos a la mezcla) de cada pista de MVSep Mega 53 y de
    las pistas finales que se derivan (platos, otras percusiones, efectos)."""
    m = _get_mega(model_dir, full=True)
    with _autocast():
        res = m.separate(excerpt.T.copy(), overlap=1, chunk_seconds=MEGA_CHUNK, on_progress=on_progress)
    if not CACHE_MODELS:
        _MEGA.clear()
    _free_memory()
    mix_rms = float(np.sqrt(np.mean(np.square(excerpt)))) or 1e-9

    def db(x: np.ndarray) -> float:
        return round(20 * np.log10(max(float(np.sqrt(np.mean(np.square(x)))), 1e-9) / mix_rms), 1)

    out = {name: db(x) for name, x in res.items()}
    # Derivadas: platos = batería − piezas; otras percusiones = percusión − pandereta − congas;
    # efectos = mezcla − todo lo reconocido.
    if {"drums", "kick", "snare", "toms", "hh"} <= set(res):
        out["_cymbals"] = db(res["drums"] - res["kick"] - res["snare"] - res["toms"] - res["hh"])
    if {"percussion", "tambourine", "congas"} <= set(res):
        out["_perc_other"] = db(res["percussion"] - res["tambourine"] - res["congas"])
    # (sin «keys», «strings» ni «wind»: en Mega son sumas de otras pistas y contarían doble)
    main = [k for k in ("vocal", "bass", "guitar", "piano", "synth", "organ", "bowed_strings",
                        "brass", "woodwind", "drums", "percussion") if k in res]
    if main:
        out["_fx"] = db(excerpt.T - sum(res[k] for k in main))
    if "vocal" in res:
        out["_instrumental"] = db(excerpt.T - res["vocal"])
    del res
    return out


# Pista final -> nivel del análisis que la representa
ANALYSIS_SOURCE = {
    "lead_vocals": "lead-vocal", "backing_vocals": "back-vocal", "vocals": "vocal",
    "bass": "bass", "guitar": "guitar", "piano": "piano", "synth": "synth", "organ": "organ",
    "strings": "bowed_strings", "brass": "brass", "woodwind": "woodwind",
    "kick": "kick", "snare": "snare", "toms": "toms", "hihat": "hh", "ride": "_cymbals", "crash": "_cymbals",
    "tambourine": "tambourine", "congas": "congas", "perc_other": "_perc_other", "fx": "_fx",
    "overhead_l": "_cymbals", "overhead_r": "_cymbals", "guitar_l": "guitar", "guitar_r": "guitar",
}


def presence(db_rel: float | None) -> tuple[str, bool]:
    """(nivel en palabras, ¿sugerida?) a partir de dB relativos a la mezcla."""
    if db_rel is None:
        return "?", True
    if db_rel >= -15:
        return "fuerte", True
    if db_rel >= -25:
        return "medio", True
    if db_rel >= -35:
        return "poco", True
    return "casi nada", False


# Grupos para elegir: pista del grupo completo (o None) e individuales.
# Las claves "x_*" son instrumentos extra de Mega (se solapan con las principales).
CHOICE_GROUPS = [
    ("voces", "Voces", "vocals_all", ["lead_vocals", "backing_vocals"]),
    ("bateria", "Batería", "drums_all", ["kick", "snare", "toms", "hihat", "ride", "crash", "overhead_l", "overhead_r"]),
    ("percusion", "Percusión", "percussion_all", ["tambourine", "congas", "x_triangle", "x_bells", "x_wind_chimes",
                                                  "x_timpani", "x_glockenspiel", "x_marimba", "perc_other"]),
    ("bajo", "Bajo", "bass", ["x_double_bass"]),
    ("guitarras", "Guitarras", "guitar", ["x_electric_guitar", "x_acoustic_guitar", "guitar_l", "guitar_r"]),
    ("teclados", "Teclados", "keys_all", ["piano", "synth", "organ", "x_digital_piano", "x_harpsichord", "x_accordion"]),
    ("cuerdas", "Cuerdas", "strings", ["x_violin", "x_viola", "x_cello", "x_harp"]),
    # El saxo va con los metales, como se agrupa en la música (en la pista «Vientos» completa
    # del modelo cuenta como viento: por eso se ofrece suelto aquí).
    ("metales", "Metales", "brass", ["x_trumpet", "x_trombone", "x_saxophone", "x_french_horn", "x_tuba"]),
    ("vientos", "Vientos", "woodwind", ["x_flute", "x_clarinet", "x_oboe", "x_bassoon", "x_harmonica"]),
    ("otros", "Otros instrumentos", None, ["x_banjo", "x_mandolin", "x_ukulele", "x_sitar", "x_dobro"]),
    ("efectos", "Efectos y ambiente", "fx", []),
    ("instrumental", "Instrumental (sin voces)", "instrumental", []),
]
# Nivel del análisis para las pistas combinadas
COMBINED_SOURCE = {"vocals_all": "vocal", "drums_all": "drums", "percussion_all": "percussion",
                   "keys_all": "keys", "instrumental": "_instrumental"}


def _choice(key: str, levels: dict[str, float], suggest: bool) -> dict:
    if key.startswith("x_"):
        name = EXTRA_BY_KEY[key]
        label, kind, lvl = EXTRAS[name][0], "extra", levels.get(name)
        hint = ("instrumento individual; en la pista «Vientos» completa, no en «Metales»" if name == "saxophone"
                else "instrumento individual (también suena en su grupo)")
    elif key in COMBINED:
        label, kind, lvl = COMBINED[key][0], "combined", levels.get(COMBINED_SOURCE.get(key, ""))
        hint = "una sola pista con todo el grupo"
    else:
        label, kind, lvl = STEMS[key][0], "stem", levels.get(ANALYSIS_SOURCE.get(key, ""))
        hint = HINTS.get(key, "")
    word, present = presence(lvl)
    return {"key": key, "kind": kind, "label": label, "hint": hint, "level_db": lvl, "level": word,
            "suggested": bool(suggest and present)}


def analysis_report(levels: dict[str, float], mode: str = "max") -> list[dict]:
    """Grupos para elegir pistas: cada uno con su pista completa (si la hay) y sus
    individuales. Sugeridas por defecto: las individuales principales que suenan
    (como el preset de siempre); los grupos completos y los extras, desmarcados."""
    allowed = set(MODE_ALLOWED[mode]) | set(COMBINED)
    groups = []
    for gkey, glabel, gtrack, children in CHOICE_GROUPS:
        if mode == "fast" and gkey == "voces":
            gtrack, children = "vocals", []
        # Grupo completo marcado si es una pista principal (bajo, guitarra, cuerdas…, como en
        # el preset de siempre); los grupos que son suma de piezas (voces, batería…), no.
        whole = _choice(gtrack, levels, gtrack in STEMS) if gtrack and gtrack in allowed else None
        items = [_choice(k, levels, not k.startswith("x_") and k not in DERIVED)
                 for k in children if k.startswith("x_") or k in allowed]
        lvl = whole["level_db"] if whole else max([i["level_db"] for i in items if i["level_db"] is not None],
                                                   default=None)
        groups.append({"key": gkey, "label": glabel, "level_db": lvl, "level": presence(lvl)[0],
                       "whole": whole, "items": items})
    return groups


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


def add_derived(final: dict[str, Path], keys, work_dir: Path) -> None:
    """Overhead L/R (platos) y guitarra L/R: un canal de la suma de sus pistas, en mono."""
    for key in keys:
        sources, channel = DERIVED[key]
        parts = [read(final[k]) for k in sources if k in final]
        if not parts:
            continue
        n = max(len(p) for p in parts)
        total = sum(_fit(p, n) for p in parts)
        final[key] = write(work_dir / f"{key}.wav", total[:, channel:channel + 1])


def clean_silences(x: np.ndarray, sr: int = 44100) -> np.ndarray:
    """La pista sin lo que suena muy por debajo de su propio nivel fuerte (de
    CLEAN_FULL_DB a CLEAN_ZERO_DB respecto a su 99 %): el resto de otros
    instrumentos que queda donde este no toca. Sube rápido (5 ms: no se come
    ataques) y baja despacio (150 ms: respeta las colas)."""
    hop = 512
    mono = np.abs(x).mean(axis=1) if x.ndim > 1 else np.abs(x)
    frames = len(mono) // hop
    if frames < 8:
        return x
    rms = np.sqrt(np.mean(np.square(mono[:frames * hop].reshape(frames, hop)), axis=1) + 1e-20)
    level = 20 * np.log10(rms)
    loud = np.percentile(level, 99)
    if loud < -70:  # pista casi vacía: se deja como está (el filtro de silenciosas decide)
        return x
    rel = level - loud
    gain_db = np.interp(rel, [CLEAN_ZERO_DB, CLEAN_FULL_DB], [-80.0, 0.0])
    gain = 10 ** (gain_db / 20)
    # Suavizado: sube casi al instante, baja en ~150 ms.
    rel_coef = np.exp(-hop / (0.150 * sr))
    smooth = np.empty_like(gain)
    g = gain[0]
    for i, v in enumerate(gain):
        g = v if v > g else rel_coef * g + (1 - rel_coef) * v
        smooth[i] = g
    # Medio marco antes: el ataque llega con la ganancia ya abierta.
    smooth = np.maximum(smooth, np.concatenate([smooth[1:], smooth[-1:]]))
    t_frames = (np.arange(frames) + 0.5) * hop
    per_sample = np.interp(np.arange(len(x)), t_frames, smooth).astype(np.float32)
    return x * (per_sample[:, None] if x.ndim > 1 else per_sample)


def _optional(run: Callable[[], Path], model: str) -> Path | None:
    """Un modelo extra del promedio «ultra»: si falla (no se descargó, no carga), el
    trabajo sigue con los demás. Una cancelación del usuario sí se deja pasar."""
    try:
        return run()
    except Exception as error:
        if type(error).__name__ == "JobCancelled" or _is_oom(error):
            raise
        log.warning("«ultra»: %s falló (%s); se sigue sin él.", model, error)
        _free_memory()
        return None


def run_extras(r: "Runner", instrumental: Path, xdir: Path, n: int,
               names: list[str] | tuple | None = None) -> dict[str, Path]:
    """Instrumentos individuales extra con Mega 53 completo -> {clave: ruta}.
    `names`: solo esos (Mega calcula únicamente sus pistas: mucho más rápido)."""
    xdir.mkdir(exist_ok=True)
    names = [x for x in EXTRAS if not names or x in set(names)]
    res = r.run_mega(instrumental, names, full=True)
    out = {}
    for name in names:
        key = extra_key(name)
        out[key] = write(xdir / f"{key}.wav", _fit(res[name], n))
    del res
    return out


def find_click(input_wav: Path, work_dir: Path, progress) -> tuple[dict | None, Path]:
    """Si la grabación trae un click (el metrónomo de los músicos se coló), se saca de la
    mezcla antes de separar: así no se reparte por todas las pistas. -> (click, entrada)"""
    try:
        import clicks
        import structure

        device = "cuda" if DEVICE_KIND == "cuda" else "cpu"
        beats = structure.beat_grid(input_wav, device).beats
        progress(0.3)
        mix = read(input_wav)
        info = clicks.detect(mix, beats)
        if not info.found:
            log.info("Sin click grabado (%s)", info.reason)
            return None, input_wav
        log.info("Click grabado: %s, tonos %s", info.channel, [round(f) for f in info.tones])
        track, clean = clicks.remove(mix, info)
        progress(0.9)
        return ({"info": info, "track": track},
                write(work_dir / "input_sin_click.wav", clean))
    except Exception as e:  # sin click, la separación sigue como siempre
        if type(e).__name__ == "JobCancelled":
            raise
        log.warning("No se pudo buscar el click grabado: %s", e)
        return None, input_wav
    finally:
        _free_memory()


def clean_click_from_stems(out: dict[str, Path], click: dict, work_dir: Path, progress) -> Path:
    """Lo que quede del click en cada pista (donde aún se note) pasa a la pista «Click
    grabado». La suma de todas sigue siendo la mezcla original exacta."""
    import clicks

    info, track = click["info"], click["track"]
    keys = [k for k in out if not k.startswith("_") and not k.startswith("x_") and k != "click"]
    for i, k in enumerate(keys):
        x = read(out[k])
        if clicks.present_in(x, info) > 3.0:
            t, c = clicks.remove(x, info)
            out[k] = write(work_dir / f"{k}_sin_click.wav", c)
            track = track + _fit(t, len(track))
            log.info("click quitado también de «%s»", k)
        progress((i + 1) / max(1, len(keys)))
    return write(work_dir / "click.wav", track)


def run_structure(r: "Runner", input_wav: Path, work_dir: Path, progress) -> None:
    """Tempo, compás, tono y partes -> work_dir/structure.json (lo lee app.py).

    All-In-One se entrenó con las 4 pistas de HTDemucs (voz, batería, bajo y resto):
    se calculan aparte (~30 s en GPU) para que las partes salgan como en su
    entrenamiento, sean cuales sean las pistas que se pidieron. Si algo falla, la
    separación sigue valiendo: se guarda el error en vez del análisis."""
    import json

    import structure

    out = work_dir / "structure.json"
    try:
        s = r.run_model(M_DEMUCS_6S, input_wav, "structure_demucs")
        n = len(read(input_wav))
        sdir = work_dir / "structure_stems"
        sdir.mkdir(exist_ok=True)
        four = {k: write(sdir / f"{k}.wav", _fit(read(s[k]), n)) for k in ("vocals", "drums", "bass")}
        four["other"] = write(sdir / "other.wav", sum(_fit(read(p), n) for k, p in s.items()
                                                      if k not in ("vocals", "drums", "bass")))
        progress(0.3)
        device = "cuda" if DEVICE_KIND == "cuda" else "cpu"
        result = structure.analyze(input_wav, four, work_dir / "structure", n / 44100, device,
                                   on_progress=lambda f: progress(0.3 + 0.7 * f))
        out.write_text(json.dumps(result, ensure_ascii=False))
    except Exception as e:  # JobCancelled también es Exception: se deja pasar
        if type(e).__name__ == "JobCancelled":
            raise
        log.error("El análisis de tempo y partes falló: %s", e, exc_info=True)
        out.write_text(json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
    finally:
        _free_memory()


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
    # «ultra» corre en una sola GPU grande (Modal): sin el reparto en dos de Kaggle.
    gpu2 = _second_gpu() if mode != "fast" and not ULTRA else None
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
        click = None
        if plan.click:
            with stage("click"):
                click, input_wav = find_click(input_wav, work_dir, progress)
        out = _run_stages(mode, input_wav, work_dir, model_dir, on_stage, on_progress, plan,
                          r, stage, final, workers, gpu2)
        if click is not None:
            with stage("click"):
                out["click"] = clean_click_from_stems(out, click, work_dir, progress)
        add_derived(out, plan.derived, work_dir)
        if plan.structure:
            with stage("structure"):
                run_structure(r, input_wav, work_dir, progress)
        return out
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
            if ULTRA and task["key"] == "karaoke":
                return karaoke_ultra(Path(task["input"]))
            return r.run_model(task["model"], Path(task["input"]), task["out_sub"])

    def karaoke_ultra(voices: Path) -> dict[str, Path]:
        """Voz principal: promedio de los modelos karaoke; coros = voces − voz principal
        (las dos suman exacto las voces)."""
        leads = [r.run_model_part(M_KARAOKE, voices, "karaoke", 0, len(KARAOKE_ULTRA))["vocals"]]
        for i, m in enumerate(KARAOKE_ULTRA[1:], start=1):
            lead = _optional(lambda: r.run_model_part(m, voices, f"karaoke{i}", i, len(KARAOKE_ULTRA))["vocals"], m)
            if lead is not None:
                leads.append(lead)
        v = read(voices)
        lead = sum(_fit(read(p), len(v)) for p in leads) / len(leads)
        out = {"vocals": write(work_dir / "lead_ens.wav", lead),
               "instrumental": write(work_dir / "backing_ens.wav", v - lead)}
        del v, lead
        return out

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
            models = VOCALS_ULTRA if ULTRA else ((M_VOCALS, M_VOCALS_2) if ensemble else (M_VOCALS,))
            s = r.run_model_part(M_VOCALS, input_wav, "vocals", 0, len(models))
            vocals, instrumental = s["vocals"], s["instrumental"]
            if len(models) > 1:
                outs = [vocals]
                for i, m in enumerate(models[1:], start=1):
                    v2 = None
                    if m == M_VOCALS_2 and vocals_worker is not None:
                        join(vocals_worker)
                        v2 = vocals_worker.results.get("vocals2", {}).get("vocals")
                    if v2 is None:  # sin segunda GPU (o falló): aquí mismo
                        run = lambda: r.run_model_part(m, input_wav, f"vocals{i + 1}", i, len(models))["vocals"]
                        # Los de «ultra» son un extra: si uno falla, se promedian los demás.
                        v2 = _optional(run, m) if ULTRA and m not in (M_VOCALS, M_VOCALS_2) else run()
                    if v2 is not None:
                        outs.append(v2)
                mix = read(input_wav)
                avg = sum(_fit(read(p), len(mix)) for p in outs) / len(outs)
                vocals = write(work_dir / "vocals_ens.wav", avg)
                # Instrumental exacto: mezcla − voz promediada (las dos pistas suman la mezcla)
                instrumental = write(work_dir / "instrumental_ens.wav", mix - avg)
                del mix, avg
        # Lo que oyen los modelos de instrumentos: el instrumental sin restos de voz. Lo
        # quitado (voz que se coló) acaba en «Efectos y ambiente», que se calcula sobre el
        # instrumental exacto: la suma de las pistas sigue siendo la mezcla.
        models_in = instrumental
        if ULTRA and plan.full:
            with stage("vocals"):
                cleaned = _optional(
                    lambda: r.run_model(M_BLEED, instrumental, "debleed").get("instrumental"), M_BLEED)
                if cleaned is not None:
                    models_in = write(work_dir / "instrumental_clean.wav",
                                      _fit(read(cleaned), len(read(instrumental))))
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
        if plan.full and plan.sw6:
            side_tasks.append({"key": "sw6", "kind": "model", "model": M_SW6,
                               "input": str(models_in), "out_sub": "sw6"})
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
            if plan.full and plan.sw6:
                for k in ("bass", "guitar", "piano"):
                    final[k] = side_res["sw6"][k]
        final["_instrumental"] = instrumental

    if side_worker is None:
        apply_side()

    if side_worker is not None and not plan.full:
        join(side_worker)  # (no ocurre hoy: sin «full» no hay segunda GPU)

    if plan.full:
        # 4. Percusión y desglose de "otros" con MVSep Mega 53 ---------------
        mfinal: dict[str, Path] = {}
        mega_names = list(MEGA_STEMS_MAX if plan.mega_stems is None else plan.mega_stems)
        mega_bgp: dict[str, np.ndarray] = {}
        if ULTRA and mode != "fast" and plan.sw6:
            mega_names = sorted(set(mega_names) | {"bass", "guitar", "piano"})
        if mode == "fast" or mega_names:
            with stage("mega") if mode != "fast" else nullcontext():
                if mode != "fast":
                    mg = r.run_mega(models_in, mega_names)
                    if ULTRA:
                        mega_bgp = {k: _fit(mg[k], n) for k in ("bass", "guitar", "piano") if k in mg}
                for key, name in MEGA_DIRECT.items():
                    if name in mg:
                        mfinal[key] = write(mdir / f"{key}.wav", _fit(mg[name], n))
                # "percussion" en Mega es jerárquica: incluye pandereta y congas
                if {"percussion", "tambourine", "congas"} <= set(mg):
                    perc_total = _fit(mg["percussion"], n)
                    mfinal["perc_other"] = write(mdir / "perc_other.wav",
                                                 perc_total - _fit(mg["tambourine"], n) - _fit(mg["congas"], n))
                    del perc_total
                mg = None
        if side_worker is not None:
            join(side_worker)
            side_res.update(side_worker.results)
            for task in side_tasks:  # lo que la segunda GPU no terminó se hace aquí
                if task["key"] not in side_res:
                    side_res[task["key"]] = run_local(task)
            apply_side()
        final.update(mfinal)
        # Bajo, guitarra y piano: dos modelos promediados (cada uno se equivoca en sitios distintos).
        for k, other in mega_bgp.items():
            if k in final:
                mixd = SW_WEIGHT * _fit(read(final[k]), n) + (1 - SW_WEIGHT) * other
                final[k] = write(work_dir / f"{k}_ens.wav", mixd)
        mega_bgp = {}

        if plan.drums:
            # Con dos GPU, los instrumentos extra van en la segunda mientras esta divide la batería.
            extras_worker = None
            if plan.extras and gpu2 is not None:
                extras_worker = _GpuWorker(gpu2, model_dir, work_dir, [{
                    "key": "extras", "kind": "extras", "input": str(instrumental),
                    "out_dir": str(work_dir / "extras"), "n": n,
                    "names": list(plan.extras_names) if plan.extras_names else None}])
                workers.append(extras_worker)

            # DrumSep recibe TODO lo que no es voz ni instrumento/percusión reconocidos
            # (instrumental − bajo − guitarra − piano − pistas de Mega). Así no se pierde
            # la batería aunque Mega no la reconozca (pasó en una canción real: bombo y
            # caja acababan en "Efectos"). Lo que DrumSep no reconoce como batería queda
            # en "Efectos y ambiente".
            rest = _fit(read(models_in), n)
            for k, p in final.items():
                if k not in VOCAL_KEYS and k != "_instrumental":
                    rest = rest - _fit(read(p), n)
            kit_in = write(work_dir / "kit_in.wav", rest)
            del rest

            # 5. Piezas de la batería ----------------------------------------
            with stage("drumsep"):
                s = r.run_model(M_DRUMSEP, kit_in, "drumsep")
                for k in KIT:
                    if k in s:
                        final[k] = s[k]
                if "cymbals" in s and "ride" not in s:
                    final["crash"] = s["cymbals"]

            # 6. Efectos y ambiente = lo que ninguna pista explica ------------
            inst = read(instrumental)
            vocal_residue = np.zeros_like(inst)
            if ULTRA:
                # Restos de otros instrumentos en los silencios de cada pista: a «Efectos».
                # (Lo quitado a un instrumento ya cae ahí solo, porque «Efectos» es el
                # instrumental menos los instrumentos; lo quitado a las voces se suma.)
                for k in list(final):
                    if k == "_instrumental":
                        continue
                    x = _fit(read(final[k]), len(inst))
                    kept = clean_silences(x)
                    if k in VOCAL_KEYS:
                        vocal_residue += x - kept
                    final[k] = write(work_dir / f"{k}_clean.wav", kept)
                    del x, kept
            acc = -vocal_residue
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
                        final.update(run_extras(r, instrumental, work_dir / "extras", n, plan.extras_names))
                return final
    mg = None

    # 7. Instrumentos individuales extra (opcional) --------------------------
    if plan.extras:
        with stage("extras"):
            final.update(run_extras(r, instrumental, work_dir / "extras", n, plan.extras_names))
    return final
