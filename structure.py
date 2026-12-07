"""Tempo, compás, tono y partes de la canción, para que LibreTracks arme el
metrónomo exacto y las guías (intro, verso, coro…) al importar el paquete.

Pensado para canciones grabadas en vivo sin metrónomo: el tempo sigue al
baterista compás a compás (con una marca solo donde el metrónomo se separaría
de la batería más de unos milisegundos), los compases pueden cambiar (un 2/4 en
medio de un 4/4), el tono puede modular y cada parte cae en su tiempo 1 real.

- Pulsos y tiempos 1: Beat This! (CPJKU, 2024) sobre la mezcla; su DBN (madmom)
  da pulsos coherentes, que se afinan al milisegundo en el pico de su curva.
- Compases: programación dinámica sobre la probabilidad de tiempo 1 de cada
  pulso; 4/4 salvo que la música pida claramente otro largo.
- Partes: All-In-One (Kim y Nam, 2023; all-in-one-infer, sin NATTEN) sobre las
  pistas ya separadas (voz, batería, bajo y el resto): no separa otra vez.
- Tono: cromagrama de las pistas armónicas y perfiles de Temperley–Kostka–Payne,
  como el análisis de LibreTracks (libretracks-analysis/src/key.rs); una
  modulación cuenta si dura al menos 45 s.

Las marcas siguen las reglas de LibreTracks (libretracks-analysis/src/proposal.rs):
tempo y compás en el inicio de la canción; si empieza en anacrusa, una marca de
compás en el primer tiempo 1 (ahí se reinicia la cuenta); cada cambio de tempo
en una línea de compás y con el tempo justo para caer en la siguiente; una marca
de compás donde cambia el largo del compás.
"""
from __future__ import annotations

import importlib
import logging
import math
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger("structure")

FPS = 50                 # Beat This! da una predicción cada 20 ms
# Máxima separación entre el metrónomo y la batería dentro de un tramo de tempo.
# Por debajo de ~20 ms el oído no nota que el clic no va con la batería.
TEMPO_TOLERANCE = float(os.environ.get("STEM_TEMPO_TOLERANCE_MS", "15")) / 1000
TOL = 0.035              # tramos coherentes para detectar tropiezos del detector
MAX_GLITCH = 6
MIN_SEED = 8
SHORT_SEGMENT = 12
SAME_TEMPO = 0.02
SNAP_TO_START = 0.03     # un primer tiempo 1 tan cerca del inicio va en el inicio (proposal.rs)
ODD_BAR_PENALTY = float(os.environ.get("STEM_ODD_BAR_PENALTY", "8"))  # evidencia para un compás que no es de 4
BAR_LENGTHS = (2, 3, 4, 5, 6)
SAME_DOWNBEAT = 2.5      # logits: el pulso 4 «es tiempo 1» (3/4) si está así de cerca del 1


# --------------------------------------------------------------------------
# Modelos
# --------------------------------------------------------------------------
def _alias_madmom() -> None:
    """Beat This! importa «madmom»; la versión mantenida se llama madmom_infer."""
    if "madmom" in sys.modules:
        return
    import madmom_infer
    sys.modules["madmom"] = madmom_infer
    for sub in ("features", "features.downbeats", "features.beats_hmm", "processors", "ml", "audio"):
        try:
            sys.modules[f"madmom.{sub}"] = importlib.import_module(f"madmom_infer.{sub}")
        except ImportError:
            pass


def beat_activations(mix_path: Path, device: str) -> tuple[np.ndarray, np.ndarray]:
    """Probabilidad (logit) de pulso y de tiempo 1 en cada fotograma de 20 ms."""
    import soundfile as sf
    import torch
    from beat_this.inference import Audio2Frames

    signal, sr = sf.read(str(mix_path), dtype="float32", always_2d=True)
    a2f = Audio2Frames(checkpoint_path="final0", device=device)
    with torch.no_grad():
        beat, down = a2f(signal.mean(axis=1), sr)
    return beat.cpu().numpy().astype(float), down.cpu().numpy().astype(float)


def dbn_beats(beat_logits: np.ndarray, down_logits: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pulsos y tiempos 1 coherentes (tempo y compás) con el DBN de Beat This!/madmom."""
    _alias_madmom()
    import torch
    from beat_this.model.postprocessor import Postprocessor

    pp = Postprocessor(type="dbn", fps=FPS)
    beats, downs = pp(torch.from_numpy(beat_logits), torch.from_numpy(down_logits))
    return np.asarray(beats, float), np.asarray(downs, float)


def refine(times: np.ndarray, logits: np.ndarray, radius: int = 2) -> np.ndarray:
    """Cada pulso en el pico de su curva, con precisión de milisegundos (interpolación
    parabólica entre fotogramas) en vez de los 20 ms de un fotograma."""
    out = np.array(times, float)
    n = len(logits)
    for i, t in enumerate(times):
        f = int(round(t * FPS))
        lo, hi = max(1, f - radius), min(n - 2, f + radius)
        if hi <= lo:
            continue
        k = lo + int(np.argmax(logits[lo:hi + 1]))
        y0, y1, y2 = logits[k - 1], logits[k], logits[k + 1]
        den = y0 - 2 * y1 + y2
        off = 0.5 * (y0 - y2) / den if den < 0 else 0.0
        out[i] = (k + float(np.clip(off, -0.5, 0.5))) / FPS
    return out


def detect_sections(stems: dict[str, Path], work: Path, device: str) -> list[dict]:
    """Partes de la canción [{start, end, label}] con All-In-One sobre las pistas separadas."""
    import allin1_infer as A

    si = A.StemsInput(bass=stems["bass"], drums=stems["drums"], other=stems["other"], vocals=stems["vocals"],
                      identifier="cancion")
    r = A.analyze(stems_input=si, model="harmonix-all", device=device, demix_dir=work / "demix",
                  spec_dir=work / "spec", multiprocess=False)
    r = r[0] if isinstance(r, list) else r
    return [{"start": float(s.start), "end": float(s.end), "label": s.label} for s in r.segments]


# --------------------------------------------------------------------------
# Pulsos limpios
# --------------------------------------------------------------------------
@dataclass
class Segment:
    """Tramo coherente: pulsos (s) con su índice en una rejilla de tempo constante."""
    times: np.ndarray
    index: np.ndarray

    @property
    def spb(self) -> float:
        return float(np.polyfit(self.index, self.times, 1)[0]) if len(self.index) > 1 else 0.5

    def predict(self, k):
        a, b = np.polyfit(self.index, self.times, 1)
        return a * np.asarray(k, float) + b


def _fit(times, index):
    a, b = np.polyfit(np.asarray(index, float), np.asarray(times, float), 1)
    return a, b


def tempo_segments(beats: np.ndarray, tol: float = TOL) -> list[Segment]:
    """Tramos que siguen los pulsos con rejillas de tempo constante (tolerancia amplia)."""
    n = len(beats)
    segs: list[Segment] = []
    i0 = 0
    while i0 < n - 1:
        i1 = min(i0 + MIN_SEED, n)
        a, b = _fit(beats[i0:i1], range(i0, i1))
        j, miss, last_ok = i1, 0, i1 - 1
        while j < n:
            if abs(beats[j] - (a * j + b)) <= tol:
                last_ok, miss = j, 0
                k = np.arange(i0, j + 1)
                good = np.abs(beats[i0:j + 1] - (a * k + b)) <= tol
                a, b = _fit(beats[i0:j + 1][good], k[good])
            else:
                miss += 1
                if miss > MAX_GLITCH:
                    break
            j += 1
        k = np.arange(i0, last_ok + 1)
        good = np.abs(beats[i0:last_ok + 1] - (a * k + b)) <= tol
        if good.sum() >= 2:  # un tramo sin pulsos que encajen no es un tramo
            segs.append(Segment(beats[i0:last_ok + 1][good], k[good].astype(float)))
        i0 = last_ok + 1
    return segs


def merge_glitches(segs: list[Segment], tol: float = TOL) -> list[Segment]:
    """Un tramo corto entre dos del mismo tempo que siguen la misma rejilla es un
    tropiezo del detector (pulsos de más en un redoble): se quita."""
    changed = True
    while changed:
        changed = False
        for i in range(1, len(segs) - 1):
            prev, mid, nxt = segs[i - 1], segs[i], segs[i + 1]
            if len(mid.index) >= SHORT_SEGMENT or abs(prev.spb / nxt.spb - 1) > SAME_TEMPO:
                continue
            spb = (prev.spb + nxt.spb) / 2
            gap_beats = (nxt.times[0] - prev.times[-1]) / spb
            shift = round(gap_beats) - (nxt.index[0] - prev.index[-1])
            merged = Segment(np.concatenate([prev.times, nxt.times]),
                             np.concatenate([prev.index, nxt.index + shift]))
            res = np.abs(merged.times - merged.predict(merged.index))
            if np.median(res) <= tol / 2 and np.percentile(res, 90) <= tol:
                segs = segs[:i - 1] + [merged] + segs[i + 2:]
                changed = True
                break
    return segs


DOUBLE_WINDOW = 12       # pulsos para decidir que un tramo va al doble
DOUBLE_CONTRAST = 2.0    # el pulso falso es mucho más débil que el real (en logits)


def _strength(beats: np.ndarray, logits: np.ndarray) -> np.ndarray:
    out = []
    for t in beats:
        f = int(round(t * FPS))
        lo, hi = max(0, f - 1), min(len(logits), f + 2)
        out.append(float(np.max(logits[lo:hi])) if hi > lo else -10.0)
    return np.array(out)


def fix_double_time(beats: np.ndarray, logits: np.ndarray) -> np.ndarray:
    """En las partes lentas el detector suele marcar el doble de pulsos (las
    subdivisiones): uno fuerte y uno débil, alternados, justo cuando el tempo «cae a
    la mitad» respecto a lo que suena antes o después. El metrónomo debe seguir con el
    mismo pulso: en esos tramos se quitan los débiles. (Un cambio real de tempo no
    alterna fuerte/débil; una canción que va al doble de principio a fin no se toca.)"""
    n = len(beats)
    if n < 3 * DOUBLE_WINDOW:
        return beats
    s = _strength(beats, logits)
    nb = np.convolve(np.pad(s, 1, mode="edge"), [0.5, 0, 0.5], mode="valid")
    sign = np.where(np.arange(n) % 2 == 0, 1.0, -1.0)
    alt = np.convolve(sign * (s - nb), np.ones(DOUBLE_WINDOW) / DOUBLE_WINDOW, mode="same")
    strong = np.abs(alt) > DOUBLE_CONTRAST
    keep = np.ones(n, bool)
    i = 0
    while i < n:
        if not strong[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and strong[j + 1] and np.sign(alt[j + 1]) == np.sign(alt[i]):
            j += 1
        if j - i + 1 >= DOUBLE_WINDOW:
            period = float(np.median(np.diff(beats[i:j + 1])))
            refs = []
            if i >= 4:
                refs.append(float(np.median(np.diff(beats[max(0, i - DOUBLE_WINDOW):i + 1]))))
            if j <= n - 5:
                refs.append(float(np.median(np.diff(beats[j:j + DOUBLE_WINDOW + 1]))))
            # al doble de lo que suena justo antes o después (tempo que «se parte» en dos)
            if any(0.4 <= period / r <= 0.62 for r in refs):
                weak_parity = 1 if alt[i] > 0 else 0  # alt > 0: los pares son los fuertes
                idx = np.arange(i, j + 1)
                keep[idx[idx % 2 == weak_parity]] = False
                log.info("tramo al doble %.1f–%.1f s: %d pulsos débiles fuera",
                         beats[i], beats[j], int((~keep[i:j + 1]).sum()))
        i = j + 1
    return beats[keep]


WEAK_BEAT = 0.0          # logit: por debajo la IA no está segura de que ahí haya un pulso
WEAK_GAP = 3             # dos tramos dudosos con tan pocos pulsos seguros en medio son uno


SURE_BEAT = 3.0          # logit de un pulso que sirve de ancla (la banda tocando clara)
ONSET_FPS_HOP = 256


def onset_envelope(mix_path: Path) -> tuple[np.ndarray, float]:
    """Cuánto «golpea» la mezcla en cada instante (todos los instrumentos: toms, piano,
    guitarra…), para encajar el click donde la IA de pulsos duda."""
    import librosa
    import soundfile as sf

    x, sr = sf.read(str(mix_path), dtype="float32", always_2d=True)
    env = librosa.onset.onset_strength(y=x.mean(axis=1), sr=sr, hop_length=ONSET_FPS_HOP)
    return env.astype(float), sr / ONSET_FPS_HOP


def _onset_score(env: np.ndarray, fps: float, times: np.ndarray, period: float) -> float:
    """Golpes que caen en estos pulsos (y, la mitad de peso, en sus corcheas)."""
    def at(ts):
        idx = np.round(np.asarray(ts) * fps).astype(int)
        idx = idx[(idx >= 1) & (idx < len(env) - 1)]
        return float(np.sum(np.maximum(np.maximum(env[idx - 1], env[idx]), env[idx + 1])))
    return at(times) + 0.5 * at(times - period / 2)


def steady_weak_beats(beats: np.ndarray, logits: np.ndarray,
                      onsets: tuple[np.ndarray, float] | None = None) -> np.ndarray:
    """Donde la IA no está segura de los pulsos (una intro de toms o de piano, un corte,
    el final que se apaga) los pulsos que propone tiemblan, y seguirlos llenaba la regla
    de marcas (98, 109, 110… en cinco pulsos). Ahí se hace como un músico: desde el primer
    golpe SEGURO de la banda se busca el tempo y la cuenta que mejor caen sobre lo que de
    verdad suena en ese tramo (`onsets`: toms, piano, guitarra…), y el click va parejo.
    («Al Rey»: el click se apoyaba en un pulso corrido 30 ms y la intro de toms quedaba
    fuera de sitio.)"""
    n = len(beats)
    if n < 8:
        return beats
    s = _strength(beats, logits)
    med = np.array([np.median(s[max(0, i - 2):i + 3]) for i in range(n)])
    weak = med < WEAK_BEAT
    runs: list[list[int]] = []
    for i in np.flatnonzero(weak):
        if runs and i - runs[-1][1] <= WEAK_GAP + 1:
            runs[-1][1] = int(i)
        else:
            runs.append([int(i), int(i)])
    if not runs:
        return beats
    out = list(beats)

    def local_period(lo: int, hi: int) -> float | None:
        d = np.diff(beats[max(0, lo):min(n, hi)])
        return float(np.median(d)) if len(d) >= 3 else None

    def steady_at(c: int, step: int) -> float:
        """Dónde está de verdad el golpe c: la recta por los pulsos seguros que le siguen
        (o le preceden), no su posición suelta (puede estar corrida decenas de ms)."""
        idx = np.arange(c, c + 8 * step, step)
        idx = idx[(idx >= 0) & (idx < n)]
        if len(idx) < 4:
            return float(beats[c])
        k = (idx - c).astype(float)
        slope, icept = np.polyfit(k, beats[idx], 1)
        return float(icept)

    def best_fit(anchor: float, direction: int, until: float, guess: float) -> tuple[float, float]:
        """El golpe de partida (±40 ms) y el periodo (±8 % del de al lado) cuyos pulsos,
        de `anchor` hacia `until`, caen sobre los golpes que suenan. -> (ancla, periodo)"""
        if onsets is None:
            return anchor, guess
        env, fps = onsets

        def mean_hits(ts):
            idx = np.round(np.asarray(ts) * fps).astype(int)
            idx = idx[(idx >= 1) & (idx < len(env) - 1)]
            if len(idx) == 0:
                return 0.0
            return float(np.mean(np.maximum(np.maximum(env[idx - 1], env[idx]), env[idx + 1])))

        best = (-1.0, anchor, guess)
        for off in np.arange(-0.040, 0.0401, 0.0025):
            t0 = anchor + off
            for p in guess * np.linspace(0.92, 1.08, 97):
                count = int(round(abs(until - t0) / p))
                if count < 1:
                    continue
                ts = t0 + direction * np.arange(0, count + 1) * p
                score = mean_hits(ts) + 0.5 * mean_hits(ts - p / 2)
                if score > best[0] + 1e-9:
                    best = (score, t0, p)
        return best[1], best[2]

    # De atrás hacia adelante: así los índices de los tramos anteriores siguen valiendo.
    for a, b in reversed(runs):
        if a == 0 and b >= n - 1:
            return beats  # toda la canción dudosa: mejor no tocar
        if a == 0:  # comienzo: hacia atrás desde el primer golpe seguro
            c = next((i for i in range(b + 1, min(n, b + 12)) if s[i] >= SURE_BEAT), b + 1)
            guess = local_period(c, c + 9)
            if guess is None:
                continue
            anchor, p = best_fit(steady_at(c, 1), -1, float(beats[0]), guess)
            count = int(round((anchor - beats[0]) / p))
            grid = anchor - np.arange(count, 0, -1) * p
            out[0:c + 1] = list(grid) + [anchor]
        elif b >= n - 1:  # final: hacia adelante desde el último golpe seguro
            c = next((i for i in range(a - 1, max(-1, a - 12), -1) if s[i] >= SURE_BEAT), a - 1)
            guess = local_period(c - 8, c + 1)
            if guess is None:
                continue
            anchor, p = best_fit(steady_at(c, -1), 1, float(beats[-1]), guess)
            count = int(round((beats[-1] - anchor) / p))
            out[c:] = [anchor] + list(anchor + np.arange(1, count + 1) * p)
        else:  # en medio: entre los dos golpes seguros, la cuenta que mejor cae
            lo = next((i for i in range(a - 1, max(-1, a - 12), -1) if s[i] >= SURE_BEAT), a - 1)
            hi = next((i for i in range(b + 1, min(n, b + 12)) if s[i] >= SURE_BEAT), b + 1)
            gap = beats[hi] - beats[lo]
            near = local_period(lo - 8, lo + 1) or local_period(hi, hi + 9) or gap / (hi - lo)
            # Los pulsos que contó la IA, repartidos parejos (un corte o un redoble no
            # cambia el compás); solo si no cuadran con el tempo de al lado se busca la
            # cuenta que mejor cae sobre lo que suena.
            detected = hi - lo
            if 0.85 <= (gap / detected) / near <= 1.18:
                out[lo + 1:hi] = list(beats[lo] + np.arange(1, detected) * (gap / detected))
                log.info("pulsos dudosos %.1f–%.1f s: click parejo", beats[a], beats[b])
                continue
            best = None
            for count in {max(1, int(round(gap / near)) + d) for d in (-1, 0, 1)}:
                p = gap / count
                if not 0.85 <= p / near <= 1.18:
                    continue
                grid = beats[lo] + np.arange(1, count) * p
                score = (_onset_score(onsets[0], onsets[1], grid, p) / max(1, len(grid))) if onsets else -abs(p - near)
                if best is None or score > best[0]:
                    best = (score, grid)
            if best is None:
                continue
            out[lo + 1:hi] = list(best[1])
        log.info("pulsos dudosos %.1f–%.1f s: click parejo sobre lo que suena", beats[a], beats[b])
    res = np.array(out, float)
    return res[res >= 0]


def clean_beats(beats: np.ndarray) -> np.ndarray:
    """Pulsos sin tropiezos: dentro de cada tramo coherente, la rejilla local rellena
    los pulsos que faltan y descarta los de más; entre tramos (ritardandos, cortes)
    se dejan los detectados."""
    segs = merge_glitches(tempo_segments(beats))
    out: list[float] = []
    for i, s in enumerate(segs):
        idx = s.index.astype(int)
        have = dict(zip(idx, s.times))
        for k in range(idx.min(), idx.max() + 1):
            if k in have:
                out.append(float(have[k]))
            else:
                near = np.argsort(np.abs(idx - k))[:8]
                a, b = np.polyfit(idx[near], s.times[near], 1)
                out.append(float(a * k + b))
        if i + 1 < len(segs):
            lo, hi = s.times.max(), segs[i + 1].times.min()
            out.extend(beats[(beats > lo + 0.05) & (beats < hi - 0.05)].tolist())
    arr = np.array(sorted(out))
    return arr[np.concatenate([[True], np.diff(arr) > 0.12])]


# --------------------------------------------------------------------------
# Compases y marcas de tempo
# --------------------------------------------------------------------------
def downbeat_scores(beats: np.ndarray, down_logits: np.ndarray) -> np.ndarray:
    sc = []
    for t in beats:
        f = int(round(t * FPS))
        lo, hi = max(0, f - 1), min(len(down_logits), f + 2)
        sc.append(float(np.max(down_logits[lo:hi])) if hi > lo else -10.0)
    return np.array(sc)


def estimate_meter(scores: np.ndarray) -> tuple[int, int]:
    """Compás principal de la canción por la periodicidad de la probabilidad de tiempo 1
    (en pulsos): cada 4 → 4/4; cada 3 → 3/4; cada 6 con un acento menor a los 3 → 6/8
    (los pulsos que se detectan son corcheas). -> (pulsos por compás, denominador)."""
    x = np.asarray(scores, float) - float(np.mean(scores))
    if len(x) < 32:
        return 4, 4

    def ac(k: int) -> float:
        return float(np.dot(x[:-k], x[k:]) / (len(x) - k)) if k < len(x) else 0.0

    cand = {4: ac(4) + ac(8), 3: ac(3) + ac(6), 6: ac(6) + ac(12)}
    main = max(cand, key=cand.get)
    if cand[main] <= 0:
        return 4, 4
    if main in (3, 6):
        # 3/4: el tiempo 1 vuelve cada 3 pulsos con la misma fuerza; 6/8: cada 6, y a los 3
        # solo un acento menor. Se mira directamente: agrupando de 6 en 6, ¿el pulso 4 es
        # casi tan «tiempo 1» como el 1? (Comparar autocorrelaciones fallaba en vivo, con
        # el tempo cambiando: daba 3/4 en un 6/8.)
        bars = bar_lines(np.asarray(scores, float), main=6)
        pos = np.full(len(scores), -1)
        for a, b in zip(bars, list(bars[1:]) + [len(scores)]):
            pos[a:b] = np.arange(b - a)
        s = np.asarray(scores, float)
        if (pos == 0).sum() >= 4 and (pos == 3).sum() >= 4:
            main = 3 if np.median(s[pos == 3]) >= np.median(s[pos == 0]) - SAME_DOWNBEAT else 6
        else:
            main = 3 if ac(3) >= 0.75 * ac(6) else 6
    return (6, 8) if main == 6 else (main, 4)


def bar_lines(scores: np.ndarray, main: int = 4, penalty: float = ODD_BAR_PENALTY) -> np.ndarray:
    """Índices de los pulsos que son tiempo 1, por programación dinámica: compases de
    `main` pulsos salvo que la música pida claramente otro largo."""
    n = len(scores)
    best = np.full(n, -np.inf)
    prev = np.full(n, -1, int)
    best[:main] = scores[:main]  # el primer tiempo 1 puede venir tras una anacrusa
    for j in range(n):
        for L in BAR_LENGTHS:
            i = j - L
            if i < 0 or not np.isfinite(best[i]):
                continue
            v = best[i] + scores[j] - (0 if L == main else penalty)
            if v > best[j]:
                best[j], prev[j] = v, i
    tail = max(0, n - 6)
    path = [int(np.argmax(best[tail:]) + tail)]
    while prev[path[-1]] >= 0:
        path.append(int(prev[path[-1]]))
    return np.array(path[::-1])


WEAK_DOWNBEAT = 2.0      # logit medio de los tiempos 1 de un tramo que no convence
STRONG_DOWNBEAT = 3.0


def rephase_weak_bars(bars: np.ndarray, scores: np.ndarray, main: int) -> np.ndarray:
    """Un compás de otro largo (un 3/4 en un 4/4) justo donde los tiempos 1 pasan de
    dudosos a claros no es un compás: es la IA que tenía el compás corrido un pulso en la
    parte sin batería y se corrige al entrar ésta («Al Rey», Marcos Witt: el bombo cae en
    el mismo sitio de principio a fin). Lo dudoso se cuenta hacia atrás desde lo claro."""
    bars = np.asarray(bars, int)
    for _ in range(8):
        lengths = np.diff(bars)
        fixed = False
        for i in np.flatnonzero(lengths != main):
            before = scores[bars[max(0, i - 3):i + 1]]
            after = scores[bars[i + 1:i + 4]]
            if len(after) == 0 or np.mean(before) >= WEAK_DOWNBEAT or np.mean(after) < STRONG_DOWNBEAT:
                continue
            anchor = int(bars[i + 1])
            back = np.arange(anchor - main, -1, -main)[::-1]
            log.info("compás de %d pulsos tras tiempos 1 dudosos: se cuenta hacia atrás", int(lengths[i]))
            bars = np.concatenate([back, bars[i + 1:]]).astype(int)
            fixed = True
            break
        if not fixed:
            break
    return bars


def _fit_segment(beats: np.ndarray, b0: int, b1: int, anchor: float | None,
                 per_quarter: float = 1.0) -> tuple[float, float, float, float]:
    """Rejilla de tempo constante para los pulsos b0..b1 por mínimos cuadrados (todos los
    pulsos cuentan, no solo los extremos; los pocos que el detector oyó tarde, como el
    ataque suave de una intro sin batería, no la arrastran). Si `anchor` es un tiempo, la
    rejilla empieza ahí (continúa la anterior sin saltos). Prueba también el BPM entero
    más cercano: las canciones de estudio suelen ir a tempo redondo.
    -> (inicio, s por pulso, desvío del 90 % de los pulsos, desvío máximo)."""
    k = np.arange(b1 - b0 + 1, dtype=float)
    y = beats[b0:b1 + 1]

    def solve(mask, spb=None):
        if spb is None:
            if anchor is None:
                spb_, t0_ = np.polyfit(k[mask], y[mask], 1)
            else:
                t0_ = anchor
                spb_ = float(np.sum(k[mask] * (y[mask] - t0_)) / np.sum(k[mask] ** 2))
        else:
            spb_, t0_ = spb, (float(np.mean(y[mask] - k[mask] * spb)) if anchor is None else anchor)
        r = np.abs(y - (t0_ + k * spb_))
        return float(t0_), float(spb_), r

    best = None
    for spb_fixed in (None, "round"):
        mask = np.ones(len(k), bool)
        spb_r = None
        for _ in range(2):  # segunda vuelta sin los pulsos muy desviados
            if spb_fixed == "round":
                base = solve(mask)[1]
                # BPM entero en negras (en 6/8 el pulso es la corchea: 2 por negra)
                spb_r = 60.0 / (round(60.0 / (base * per_quarter)) * per_quarter)
            t0, spb, r = solve(mask, spb_r)
            keep = r <= 2 * TEMPO_TOLERANCE
            if keep.sum() >= max(2, len(k) // 2):
                mask = keep
        p90 = float(np.percentile(r, 90)) if len(r) > 2 else float(r.max())
        # máximo sin contar el peor pulso (un golpe final que resuena, un redoble)
        worst = float(np.sort(r)[-2]) if len(r) > 4 else float(r.max())
        # ...pero el último tiempo 1 del tramo es donde empieza el siguiente: ese, exacto
        worst = max(worst, float(r[-1]) * 3)
        cand = (t0, spb, p90, worst)
        # el BPM redondo se prefiere siempre que también cumpla (o no empeore)
        if best is None or (spb_fixed == "round" and p90 <= max(best[2], TEMPO_TOLERANCE)
                            and cand[3] <= max(best[3], 3 * TEMPO_TOLERANCE)):
            best = cand
    return best


PER_BEAT_CONFIDENCE = 3.0  # logit mínimo de un compás para seguirlo pulso a pulso
PER_BEAT_CHANGE = 0.08     # ...y solo si un pulso cambia esto (un frenazo, un calderón; no un redoble apurado)


def follow_segments(beats: np.ndarray, bars: np.ndarray, tol: float = TEMPO_TOLERANCE,
                    per_quarter: float = 1.0, exact: np.ndarray | None = None,
                    strength: np.ndarray | None = None) -> list[tuple]:
    """Tramos de tempo constante entre líneas de compás, lo más largos posible, con todos
    sus pulsos a menos de `tol` de la rejilla; cada tramo empieza donde acaba el anterior
    (sin saltos de fase). Si ni un compás solo cabe (un ritardando, un frenazo), ese
    compás lleva un tempo por pulso. [(inicio, bpm, b0, b1)] con el inicio en la rejilla."""
    # El último compás puede quedar abierto (la canción acaba antes del siguiente tiempo 1):
    # sus pulsos también cuentan.
    ends = [int(x) for x in bars] + ([len(beats) - 1] if bars[-1] < len(beats) - 1 else [])
    out = []
    anchor: float | None = None
    s = 0
    while s < len(ends) - 1:
        # El tramo más largo que cabe, buscado desde el final: así unos compases dudosos
        # al principio (una intro suave) no cortan un tempo que sigue igual toda la canción.
        best, fit = s + 1, _fit_segment(beats, ends[s], ends[s + 1], anchor, per_quarter)
        for e in range(len(ends) - 1, s + 1, -1):
            cand = _fit_segment(beats, ends[s], ends[e], anchor, per_quarter)
            # el 90 % de los pulsos dentro de la tolerancia y ninguno muy lejos
            if cand[2] <= tol and cand[3] <= 3 * tol:
                best, fit = e, cand
                break
        b0, b1 = ends[s], ends[best]
        t0, spb, _, err = fit
        # Un pulso suelto desviado no vale una marca; un compás que cambia de tempo por dentro
        # sí, si la IA está segura de esos pulsos (si no, es su temblor: un tempo para el compás).
        sure = strength is None or float(np.min(strength[b0:b1 + 1])) >= PER_BEAT_CONFIDENCE
        steps = np.diff(beats[b0:b1 + 1])
        big = len(steps) > 1 and float(np.max(np.abs(steps / np.median(steps) - 1))) > PER_BEAT_CHANGE
        if best == s + 1 and err > 2 * tol and sure and big:
            cur = beats[b0] if anchor is None else anchor
            for k in range(b0, b1):
                out.append((float(cur), 60.0 / (beats[k + 1] - cur), k, k + 1))
                cur = beats[k + 1]
            anchor = float(beats[b1])
        else:
            # Aterriza exacto en el tiempo 1 donde empieza el tramo siguiente (si eso lo
            # mueve poco): así un desfase pequeño no se arrastra todo el tramo que sigue.
            # Solo donde ese tiempo 1 es exacto (de un tramo a tempo fijo): en un pulso
            # detectado, aterrizar metería su temblor.
            if exact is not None and exact[b1]:
                landed = (beats[b1] - t0) / (b1 - b0)
                if abs(landed - spb) * (b1 - b0) <= 2 * tol:
                    spb = float(landed)
            out.append((float(t0), 60.0 / spb, b0, b1))
            anchor = float(t0 + (b1 - b0) * spb)
        s = best
    return out


CONST_TOL = 0.030        # en un tramo a tempo fijo, un pulso detectado puede temblar hasta esto
CONST_SHARE = 0.8        # ...y así deben caer al menos este 80 % de los pulsos (ventanas de 16)
CONST_MIN_SECONDS = 60.0
# Un click de secuencia va a un BPM redondo (110, 70…): medido durante minutos sale a
# milésimas del entero (lo que se aparte el reloj de la grabación: unas decenas de ppm).
# Un baterista en vivo, promediado minutos, da un número cualquiera.
CONST_CLOCK_PPM = 75e-6


def _grid_fit(t: np.ndarray, spb: float, t0: float | None = None, fixed: bool = False):
    """Rejilla (inicio, s por pulso) para los pulsos `t` con índices por TIEMPO (un pulso que
    el detector perdió o duplicó no corre la cuenta). Mínimos cuadrados sin los pulsos que
    caen lejos. -> (t0, spb, residuos)."""
    if t0 is None:
        t0 = float(t[0])
    for _ in range(4):
        k = np.round((t - t0) / spb)
        r = t - (t0 + k * spb)
        inl = np.abs(r) <= CONST_TOL
        if inl.sum() < 8:
            break
        if fixed:
            t0 = float(t0 + np.mean(r[inl]))
        else:
            spb, t0 = np.polyfit(k[inl], t[inl], 1)
    k = np.round((t - t0) / spb)
    return float(t0), float(spb), t - (t0 + k * spb)


def _period_phase(t: np.ndarray, spb0: float) -> tuple[float, float]:
    """Periodo y fase de la rejilla que mejor alinea TODOS los pulsos (estadística circular:
    cada pulso es un ángulo dentro del pulso; con el periodo justo, todos apuntan igual).
    Busca cerca de `spb0` (±1 %), con precisión de microsegundos aunque falten pulsos."""
    cands = spb0 * np.linspace(0.99, 1.01, 4001)
    best, best_r = spb0, -1.0
    for chunk in np.array_split(cands, 20):
        z = np.abs(np.exp(2j * np.pi * t[None, :] / chunk[:, None]).mean(axis=1))
        i = int(np.argmax(z))
        if z[i] > best_r:
            best, best_r = float(chunk[i]), float(z[i])
    phase = float(np.angle(np.exp(2j * np.pi * t / best).mean()))
    return best, (phase / (2 * np.pi)) * best


def constant_span(beats: np.ndarray, per_quarter: float = 1.0) -> tuple[float, float, float, float] | None:
    """El tramo más largo de la canción que va a UN tempo fijo (grabada con click): sus
    pulsos tiemblan un poco al detectarse, pero no se apartan de una rejilla regular.
    -> (desde, hasta, inicio de la rejilla, s por pulso) o None."""
    if len(beats) < 32:
        return None
    t = np.asarray(beats, float)
    spb, t0 = _period_phase(t, float(np.median(np.diff(t))))
    t0, spb, r = _grid_fit(t, spb, t0)
    lo, hi = 0, len(t) - 1
    for _ in range(3):
        ok = (np.abs(r) <= CONST_TOL).astype(float)
        share = np.convolve(ok, np.ones(16) / 16, "same")
        good = share >= CONST_SHARE
        # la racha más larga de pulsos «buenos»
        best, cur_start, best_span = None, None, (0, -1)
        for i, g in enumerate(np.append(good, False)):
            if g and cur_start is None:
                cur_start = i
            elif not g and cur_start is not None:
                if i - 1 - cur_start > best_span[1] - best_span[0]:
                    best_span = (cur_start, i - 1)
                cur_start = None
        lo, hi = best_span
        if hi - lo < 16:
            return None
        spb, t0 = _period_phase(t[lo:hi + 1], spb)
        t0, spb, _ = _grid_fit(t[lo:hi + 1], spb, t0)
        k = np.round((t - t0) / spb)
        r = t - (t0 + k * spb)
    if t[hi] - t[lo] < max(CONST_MIN_SECONDS, 0.4 * (t[-1] - t[0])):
        return None
    # Solo un click va a BPM redondo durante minutos: si no, es un músico muy estable, y
    # el metrónomo debe seguirlo (no se toca). Margen: 4 veces la precisión de la medida
    # (pocos pulsos = menos precisión) o el desvío de reloj, lo que sea mayor.
    q = 60.0 / (spb * per_quarter)
    seg = t[lo:hi + 1]
    k = np.round((seg - t0) / spb)
    r = seg - (t0 + k * spb)
    inl = np.abs(r) <= CONST_TOL
    spread = float(np.sqrt(np.sum((k[inl] - k[inl].mean()) ** 2))) or 1.0
    sigma_q = q * (float(np.std(r[inl])) / spread) / spb
    if abs(q - round(q)) > max(4 * sigma_q, q * CONST_CLOCK_PPM):
        log.info("tramo estable de %.0f s a %.0f s a %.3f BPM: no es redondo, se sigue a los músicos",
                 t[lo], t[hi], q)
        return None
    spb = 60.0 / (round(q) * per_quarter)
    t0, _, _ = _grid_fit(t[lo:hi + 1], spb, t0, fixed=True)
    return float(t[lo]), float(t[hi]), float(t0), float(spb)


def constant_spans(beats: np.ndarray, per_quarter: float = 1.0) -> list[tuple[float, float, float, float]]:
    """Todos los tramos largos a tempo fijo (uno puede acabar donde un corte o un cambio de
    tempo mueve la rejilla, y otro empezar después), en orden."""
    span = constant_span(beats, per_quarter)
    if span is None:
        return []
    ta, tb, _, spb = span
    left = beats[beats < ta - spb]
    right = beats[beats > tb + spb]
    return constant_spans(left, per_quarter) + [span] + constant_spans(right, per_quarter)


def regularize(beats: np.ndarray, bars: np.ndarray,
               per_quarter: float = 1.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Si la canción (o un tramo largo) va a tempo fijo, sus pulsos se cambian por la
    rejilla exacta: así ese tramo lleva una sola marca de tempo, sin perseguir el temblor
    del detector, y sus compases se cuentan en pulsos reales (un pulso perdido no hace un
    compás de 5). Fuera del tramo (intro libre, final ritardando) se queda lo detectado."""
    spans = constant_spans(beats, per_quarter)
    if not spans:
        return beats, bars, np.zeros(len(beats), bool)
    new = beats
    for ta, tb, t0, spb in spans:
        k0 = int(np.ceil((ta - t0) / spb - 0.5))
        k1 = int(np.floor((tb - t0) / spb + 0.5))
        grid = t0 + np.arange(k0, k1 + 1) * spb
        before = new[new < grid[0] - 0.5 * spb]
        after = new[new > grid[-1] + 0.5 * spb]
        new = np.concatenate([before, grid, after])
        log.info("tempo fijo %.2f BPM de %.1f s a %.1f s", 60.0 / (spb * per_quarter), ta, tb)
    idx = []
    for b in beats[bars]:
        j = int(np.argmin(np.abs(new - b)))
        if not idx or j > idx[-1]:
            idx.append(j)
    exact = np.zeros(len(new), bool)
    for ta, tb, t0, spb in spans:
        on = (new >= ta - 0.5 * spb) & (new <= tb + 0.5 * spb)
        exact |= on & (np.abs((new - t0) / spb - np.round((new - t0) / spb)) < 1e-6)
    return new, np.array(idx), exact


def _grid_time(segs: list[tuple], idx: int) -> float:
    """Tiempo del pulso `idx` en la rejilla del metrónomo."""
    for t0, bpm, b0, b1 in segs:
        if b0 <= idx <= b1:
            return t0 + (idx - b0) * 60.0 / bpm
    return float("nan")


def libretracks_markers(beats: np.ndarray, bars: np.ndarray, tol: float = TEMPO_TOLERANCE, denom: int = 4,
                        beat_logits: np.ndarray | None = None) -> dict:
    """Marcas de tempo y de compás con las reglas de LibreTracks.

    Al importar un paquete, LibreTracks descarta una marca de compás igual a la que ya
    rige (package.rs), así que una anacrusa no se marca con «4/4» otra vez en el primer
    tiempo 1: va como un compás de entrada propio (2/4 si son dos pulsos) con el tempo
    justo para que el primer tiempo 1 caiga en su sitio.

    `denom`: 4 si los pulsos detectados son negras, 8 si son corcheas (6/8). LibreTracks
    cuenta el BPM en negras y su metrónomo suena en la figura del denominador."""
    per_quarter = denom / 4.0
    beats, bars, exact = regularize(np.asarray(beats, float), np.asarray(bars), per_quarter)
    strength = _strength(beats, beat_logits) if beat_logits is not None else None
    segs = follow_segments(beats, bars, tol, per_quarter, exact, strength)
    lengths = np.diff(bars)
    first = segs[0][0]
    first_len = int(lengths[0]) if len(lengths) else 4
    tempo: list[dict] = []
    sig: list[dict] = []
    if first > SNAP_TO_START:
        spb = 60.0 / segs[0][1]
        n = int(round(first / spb))
        if n > first_len:
            # Mucho antes del primer tiempo 1 (aplausos, una intro libre): compases enteros
            # hasta él, y si sobran pulsos, un compás de entrada con ellos (no un «18/4»).
            tempo.append({"start": 0.0, "bpm": 60.0 * n / first})
            rest = n % first_len
            if rest:
                sig.append({"start": 0.0, "signature": f"{rest}/{denom}"})
                sig.append({"start": first * rest / n, "signature": f"{first_len}/{denom}"})
            else:
                sig.append({"start": 0.0, "signature": f"{first_len}/{denom}"})
        elif n >= 1:
            # anacrusa de n pulsos, con el tempo justo para que caigan con la música
            tempo.append({"start": 0.0, "bpm": 60.0 * n / first})
            sig.append({"start": 0.0, "signature": f"{n}/{denom}"})
        else:
            # menos de medio pulso antes del primer tiempo 1: un compás de entrada de 1/4
            # (la marca de compás de después reinicia el compás justo en el tiempo 1)
            tempo.append({"start": 0.0, "bpm": segs[0][1]})
            sig.append({"start": 0.0, "signature": f"1/{denom}"})
        if sig[-1]["signature"] != f"{first_len}/{denom}":
            sig.append({"start": first, "signature": f"{first_len}/{denom}"})
    else:
        sig.append({"start": 0.0, "signature": f"{first_len}/{denom}"})
    for t, bpm, b0, _ in segs:
        start = 0.0 if (b0 == bars[0] and first <= SNAP_TO_START) else t
        if tempo and abs(tempo[-1]["start"] - start) < 1e-3:
            tempo[-1]["bpm"] = bpm
        elif not tempo or abs(tempo[-1]["bpm"] - bpm) > 1e-3:
            tempo.append({"start": start, "bpm": bpm})
    cur = first_len
    for i in range(1, len(lengths)):
        if lengths[i] != cur:
            cur = int(lengths[i])
            sig.append({"start": _grid_time(segs, int(bars[i])), "signature": f"{cur}/{denom}"})
    for m in tempo:
        # pulsos por minuto -> negras por minuto (lo que guarda LibreTracks)
        m["start"], m["bpm"] = round(float(m["start"]), 4), round(float(m["bpm"]) / per_quarter, 3)
    for m in sig:
        m["start"] = round(float(m["start"]), 4)
    grid_bars = np.array([_grid_time(segs, int(i)) for i in bars])
    return {"tempo": tempo, "signature": sig, "bar_times": grid_bars[np.isfinite(grid_bars)]}


def simulate_metronome(tempo: list[dict], sig: list[dict], end: float) -> tuple[np.ndarray, np.ndarray]:
    """Pulsos y tiempos 1 del metrónomo de LibreTracks con estas marcas (para comprobar),
    como resolve_song_regions de libretracks-audio: una marca de tempo sigue la fase y una
    de compás empieza un compás (el siguiente entero, o el actual si está a ±0,02)."""
    marks = sorted({m["start"] for m in tempo} | {m["start"] for m in sig} | {end})
    beats, downs = [], []
    pos, bar0, meter = 0.0, 0.0, 4
    for i, m0 in enumerate(marks[:-1]):
        bpm = [m for m in tempo if m["start"] <= m0 + 1e-5][-1]["bpm"]
        den = int([m for m in sig if m["start"] <= m0 + 1e-5][-1]["signature"].split("/")[1])
        spb = 60.0 / bpm * 4.0 / den   # el pulso del metrónomo es la figura del denominador
        s = [m for m in sig if abs(m["start"] - m0) < 1e-5]
        if s and m0 > 0:
            bars_done = (pos - bar0) / meter
            whole = round(bars_done) if abs(bars_done - round(bars_done)) <= 0.02 else math.ceil(bars_done - 1e-9)
            pos = bar0 + whole * meter
        if s:
            bar0, meter = pos, int(s[-1]["signature"].split("/")[0])
        k = math.ceil(pos - 1e-3)
        while True:
            t = m0 + (k - pos) * spb
            if t >= marks[i + 1] - 1e-3 * spb:
                break
            if not beats or t - beats[-1] > 0.5 * spb:
                beats.append(t)
                if round(k - bar0) % meter == 0:
                    downs.append(t)
            k += 1
        pos += (marks[i + 1] - m0) / spb
    return np.array(beats), np.array(downs)


# --------------------------------------------------------------------------
# Partes -> marcas de sección de LibreTracks
# --------------------------------------------------------------------------
# Etiqueta de All-In-One (Harmonix) -> (kind de LibreTracks, nombre)
SECTION_KINDS = {
    "intro": ("intro", "Intro"),
    "verse": ("verse", "Verso"),
    "chorus": ("chorus", "Coro"),
    "bridge": ("bridge", "Puente"),
    "inst": ("instrumental", "Instrumental"),
    "solo": ("solo", "Solo"),
    "break": ("breakdown", "Break"),
    "outro": ("outro", "Final"),
}


MIN_REPEAT_SECONDS = 10.0  # dos partes iguales seguidas, si las dos son largas, son dos vueltas


def section_markers(segments: list[dict], bar_times: np.ndarray, beat_times: np.ndarray | None = None) -> list[dict]:
    """Marcas de sección numeradas (Verso 2…) en el tiempo 1 del metrónomo; si el tiempo 1
    más cercano está a más de medio pulso (un compás dudoso), en el pulso más cercano.
    «start» y «end» (silencios de inicio y final) no se marcan; un instrumental en medio
    es un interludio; un trozo corto igual al anterior se une a él, pero dos partes
    iguales largas seguidas (dos vueltas de un blues, dos versos) quedan separadas."""
    useful = [s for s in segments if s["label"] in SECTION_KINDS and s["end"] - s["start"] >= 2.0]
    beat = float(np.median(np.diff(beat_times))) if beat_times is not None and len(beat_times) > 2 else 0.5
    merged: list[dict] = []
    for s in useful:
        if merged and merged[-1]["label"] == s["label"] and (
                s["label"] in ("intro", "outro", "inst")
                or min(merged[-1]["end"] - merged[-1]["start"], s["end"] - s["start"]) < MIN_REPEAT_SECONDS):
            merged[-1]["end"] = s["end"]
        else:
            merged.append(dict(s))
    totals: dict[str, int] = {}
    for s in merged:
        totals[s["label"]] = totals.get(s["label"], 0) + 1
    out: list[dict] = []
    count: dict[str, int] = {}
    for n, s in enumerate(merged):
        label = s["label"]
        kind, name = SECTION_KINDS[label]
        if label == "inst" and 0 < n < len(merged) - 1:
            kind, name = "interlude", "Interludio"
        start = float(s["start"])
        if len(bar_times):
            near = float(bar_times[np.argmin(np.abs(bar_times - start))])
            if abs(near - start) <= 0.6 * beat:
                start = near
            elif beat_times is not None and len(beat_times):
                nb = float(beat_times[np.argmin(np.abs(beat_times - start))])
                if abs(nb - start) <= 0.6 * beat:
                    start = nb
        if start < 0.5:
            start = 0.0
        if out and start - out[-1]["startSeconds"] < 1.0:
            continue
        count[label] = count.get(label, 0) + 1
        variant = count[label] if totals[label] > 1 and label not in ("intro", "outro") else None
        out.append({
            "id": f"sep_marker_{uuid.uuid4().hex[:10]}",
            "name": f"{name} {variant}" if variant else name,
            "startSeconds": round(max(0.0, start), 4),
            # Los atajos 1-9 son de toda la sesión y los asigna el usuario: dos canciones
            # importadas con el mismo dígito no pasarían la validación de LibreTracks.
            "digit": None,
            "kind": kind,
            **({"variant": variant} if variant else {}),
        })
    return out


# --------------------------------------------------------------------------
# Tono
# --------------------------------------------------------------------------
PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
# Temperley–Kostka–Payne (2007), tónica primero: los de libretracks-analysis/src/key.rs
MAJOR_PROFILE = np.array([0.748, 0.060, 0.488, 0.082, 0.670, 0.460, 0.096, 0.715, 0.104, 0.366, 0.057, 0.400])
MINOR_PROFILE = np.array([0.712, 0.084, 0.474, 0.618, 0.049, 0.460, 0.105, 0.747, 0.404, 0.067, 0.133, 0.330])
MIN_KEY_SECONDS = 45.0   # menos es un acorde de paso, no una modulación (key.rs)


def harmonic_chroma(paths: list[Path], hop: int = 4096) -> tuple[np.ndarray, float]:
    """Cromagrama (12 × fotogramas) de las pistas armónicas sumadas, con cada
    fotograma pesando lo mismo (un coro fuerte no tapa los versos)."""
    import librosa
    import soundfile as sf

    total = None
    for p in paths:
        y, _ = sf.read(str(p), dtype="float32", always_2d=True)
        y = y.mean(axis=1)
        total = y if total is None else total[:len(y)] + y[:len(total)]
    y = librosa.resample(total, orig_sr=44100, target_sr=22050)
    chroma = librosa.feature.chroma_cqt(y=y, sr=22050, hop_length=hop)
    energy = chroma.sum(axis=0)
    positive = energy[energy > 0]
    loud = energy > 0.1 * np.median(positive) if len(positive) else energy > 0
    chroma = chroma / np.maximum(energy, 1e-9)
    chroma[:, ~loud] = 0
    return chroma, hop / 22050


def key_of(chroma_mean: np.ndarray) -> tuple[str, float]:
    """(tono, margen sobre el segundo) para un cromagrama medio."""
    scores = []
    for tonic in range(12):
        for profile, suffix in ((MAJOR_PROFILE, ""), (MINOR_PROFILE, "m")):
            scores.append((float(np.corrcoef(chroma_mean, np.roll(profile, tonic))[0, 1]),
                           PITCH_NAMES[tonic] + suffix))
    scores.sort(reverse=True)
    return scores[0][1], scores[0][0] - scores[1][0]


def key_map(chroma: np.ndarray, frame_seconds: float, parts: list[tuple[float, float]]) -> dict:
    """Tono inicial y modulaciones: el tono de cada parte, uniendo las seguidas iguales;
    una modulación cuenta si dura al menos MIN_KEY_SECONDS."""
    if not parts:
        dur = chroma.shape[1] * frame_seconds
        parts = [(float(t), min(dur, float(t) + 30.0)) for t in np.arange(0, dur, 30.0)]
    runs: list[list] = []
    for start, end in parts:
        a, b = int(start / frame_seconds), int(end / frame_seconds)
        frames = chroma[:, a:b]
        frames = frames[:, frames.sum(axis=0) > 0]
        if frames.shape[1] < 20:
            continue
        key, _ = key_of(frames.mean(axis=1))
        if runs and runs[-1][0] == key:
            runs[-1][2] = end
        else:
            runs.append([key, start, end])

    def join_equal():
        k = 0
        while k < len(runs) - 1:
            if runs[k][0] == runs[k + 1][0]:
                runs[k][2] = runs[k + 1][2]
                del runs[k + 1]
            else:
                k += 1

    # Tramos cortos: se quedan con el tono de alrededor (el anterior, o el siguiente si es el primero).
    while len(runs) > 1:
        short = [i for i, r in enumerate(runs) if r[2] - r[1] < MIN_KEY_SECONDS]
        if not short:
            break
        i = short[0]
        j = i - 1 if i > 0 else i + 1
        runs[j][1], runs[j][2] = min(runs[j][1], runs[i][1]), max(runs[j][2], runs[i][2])
        del runs[i]
        join_equal()
    if not runs:
        return {"key": None, "confidence": 0.0, "changes": []}
    whole = chroma[:, chroma.sum(axis=0) > 0]
    confidence = key_of(whole.mean(axis=1))[1] if whole.shape[1] else 0.0
    return {
        "key": runs[0][0],
        "confidence": round(float(confidence), 3),
        "changes": [{"id": f"sep_key_{uuid.uuid4().hex[:10]}", "offsetSeconds": round(float(start), 4), "key": key}
                    for key, start, _ in runs[1:]],
    }


# --------------------------------------------------------------------------
# Todo junto
# --------------------------------------------------------------------------
@dataclass
class BeatGrid:
    beat_logits: np.ndarray
    down_logits: np.ndarray
    beats: np.ndarray       # pulsos limpios (s)
    bars: np.ndarray        # índices de los pulsos que son tiempo 1
    main: int = 4           # pulsos por compás (6 en 6/8)
    denom: int = 4          # figura del pulso: 4 = negra, 8 = corchea

    @property
    def downbeats(self) -> np.ndarray:
        return self.beats[self.bars]


def beat_grid(mix_path: Path, device: str) -> BeatGrid:
    """Pulsos y compases de la mezcla (Beat This! + limpieza + compases)."""
    beat_logits, down_logits = beat_activations(mix_path, device)
    raw, _ = dbn_beats(beat_logits, down_logits)
    beats = clean_beats(fix_double_time(refine(raw, beat_logits), beat_logits))
    try:
        onsets = onset_envelope(mix_path)
    except Exception as e:  # sin golpes: el tempo de al lado
        log.warning("Sin envolvente de ataques: %s", e)
        onsets = None
    beats = steady_weak_beats(beats, beat_logits, onsets)
    scores = downbeat_scores(beats, down_logits)
    main, denom = estimate_meter(scores)
    log.info("compás principal: %d/%d", main, denom)
    bars = rephase_weak_bars(bar_lines(scores, main=main), scores, main)
    return BeatGrid(beat_logits, down_logits, beats, bars, main, denom)


def lock_to_click(grid: BeatGrid, click_times: np.ndarray, max_gap: float = 0.06) -> BeatGrid:
    """Con click en la canción, el tempo es el del click, al milisegundo: cada pulso
    detectado se lleva al golpe de click más cercano (si está a menos de 60 ms)."""
    if not len(click_times):
        return grid
    beats = grid.beats.copy()
    for i, b in enumerate(beats):
        j = int(np.argmin(np.abs(click_times - b)))
        if abs(click_times[j] - b) < max_gap:
            beats[i] = click_times[j]
    order = np.argsort(beats)
    if not np.all(order == np.arange(len(beats))) or np.any(np.diff(beats) <= 0.05):
        return grid  # algo raro (dos pulsos en el mismo click): mejor sin tocar
    return BeatGrid(grid.beat_logits, grid.down_logits, beats, grid.bars, grid.main, grid.denom)


def _main_bpm(tempo: list[dict], duration: float) -> float:
    """El tempo que más dura en la canción (no la media de las marcas: un final libre con
    muchas marcas cortas no debe decidirlo)."""
    starts = [m["start"] for m in tempo] + [max(duration, tempo[-1]["start"])]
    weight: dict[float, float] = {}
    for m, a, b in zip(tempo, starts, starts[1:]):
        key = round(m["bpm"], 1)
        weight[key] = weight.get(key, 0.0) + max(0.0, b - a)
    return round(max(weight, key=weight.get), 2) if weight else 120.0


def summarize(grid: BeatGrid, parts: list[dict], stems: dict[str, Path], duration: float) -> dict:
    """Marcas de tempo, compás, partes y tono a partir de los pulsos y las partes."""
    beats, bars = grid.beats, grid.bars
    marks = libretracks_markers(beats, bars, denom=grid.denom, beat_logits=grid.beat_logits)
    bar_times = marks["bar_times"]  # tiempos 1 del metrónomo: ahí van las partes
    sections = section_markers(parts, bar_times, beats)
    try:
        chroma, fs = harmonic_chroma([stems["other"], stems["bass"]])
        spans = [(m["startSeconds"], sections[i + 1]["startSeconds"] if i + 1 < len(sections) else duration)
                 for i, m in enumerate(sections)]
        if sections and sections[0]["startSeconds"] > 1.0:
            spans.insert(0, (0.0, sections[0]["startSeconds"]))
        keys = key_map(chroma, fs, spans)
    except Exception as e:
        log.warning("No se pudo detectar el tono: %s", e)
        keys = {"key": None, "confidence": 0.0, "changes": []}
    return {
        "base_bpm": _main_bpm(marks["tempo"], duration),
        "base_signature": f"{int(np.bincount(np.diff(bars)).argmax()) if len(bars) > 1 else grid.main}/{grid.denom}",
        "tempo_markers": marks["tempo"],
        "signature_markers": marks["signature"],
        "section_markers": sections,
        "key": keys.get("key"),
        "key_confidence": keys.get("confidence"),
        "key_changes": keys.get("changes", []),
        "segments": parts,
        "beats": [round(float(x), 4) for x in beats],
        "downbeats": [round(float(x), 4) for x in bar_times],
        "tolerance_ms": round(TEMPO_TOLERANCE * 1000, 1),
    }


def safe_sections(stems: dict[str, Path], work: Path, device: str) -> list[dict]:
    try:
        return detect_sections(stems, work, device)
    except Exception as e:  # las partes son un extra: sin ellas el tempo sigue sirviendo
        log.warning("No se pudieron detectar las partes: %s", e)
        return []


def analyze(mix_path: Path, stems: dict[str, Path], work: Path, duration: float, device: str,
            on_progress=None) -> dict:
    """Todo de una vez (pruebas y uso suelto)."""
    step = on_progress or (lambda f: None)
    work.mkdir(parents=True, exist_ok=True)
    grid = beat_grid(mix_path, device)
    step(0.4)
    parts = safe_sections(stems, work, device)
    step(0.8)
    out = summarize(grid, parts, stems, duration)
    step(1.0)
    return out
