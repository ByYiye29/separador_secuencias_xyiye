"""Click grabado dentro del audio (un cover o un video en vivo donde se coló el
metrónomo de los músicos): detectarlo, sacarlo de la mezcla y de cada pista, y
devolverlo en su propia pista.

Un click de secuencia es un tono puro (un «beep», a menudo dos: uno más agudo en el
tiempo 1) que suena en casi todos los pulsos. Se distingue de la música por tres
cosas a la vez: (1) en las frecuencias del tono sobresale en los golpes frente a
medio pulso después; (2) lo hace en casi todos los golpes (una nota de la canción
no); (3) es un tono puro, no un ruido ancho como un platillo.

Para quitarlo, en las frecuencias de sus tonos y armónicos (la música apenas se toca):
- se aprende el sonido de cada tono (con su reverb) promediando los golpes, cada uno
  colocado donde suena de verdad (con fracción de muestra), y se resta con el volumen
  de cada golpe;
- lo que quede (cada golpe suena un poco distinto: reverb, edición) se baja con una
  resta espectral en esos armónicos, golpe a golpe.
Probado con «Gracia Sublime» (video, click a la derecha, dos tonos, con reverb):
baja 7–11 dB el click sin tocar la música; en canciones sin click no lo detecta.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
from scipy.signal import butter, sosfiltfilt

log = logging.getLogger("clicks")

SR = 44100
MIN_PROMINENCE_DB = 8.0     # el tono sobresale en los golpes al menos esto
MIN_PRESENT = 0.65          # ...en al menos este tanto de los golpes
MIN_PURITY = 0.05           # energía en ±30 Hz / en ±30 % (un platillo da ~0,01)
TEMPLATE_SECONDS = 0.35     # el golpe con su reverb
HARMONICS = 8


@dataclass
class ClickInfo:
    found: bool
    reason: str = ""
    channel: str = "mid"                      # "mid" (centro) o "side" (paneado)
    tones: list[float] = field(default_factory=list)
    beats: np.ndarray = field(default_factory=lambda: np.zeros(0))


def _signal(x: np.ndarray, channel: str) -> np.ndarray:
    if x.ndim == 1 or x.shape[1] == 1:
        return x.reshape(len(x), -1)[:, 0]
    return x[:, 1] - x[:, 0] if channel == "side" else x.mean(axis=1)


def _band(sig: np.ndarray, lo: float, hi: float, order: int = 3) -> np.ndarray:
    return sosfiltfilt(butter(order, [max(lo, 20.0), min(hi, SR / 2 - 100)], btype="band", fs=SR, output="sos"),
                       sig, axis=0)


def _comb(sig: np.ndarray, f0: float, harmonics: int = HARMONICS, width: float = 45.0) -> np.ndarray:
    out = np.zeros_like(sig)
    for h in range(1, harmonics + 1):
        if f0 * h + width >= SR / 2 - 200:
            break
        out += _band(sig, f0 * h - width, f0 * h + width)
    return out


def _spec(sig: np.ndarray, times: np.ndarray, n: int = 4096) -> np.ndarray:
    W = [sig[int(t * SR):int(t * SR) + n] * np.hanning(n) for t in times
         if 0 <= int(t * SR) and int(t * SR) + n < len(sig)]
    if not W:
        return np.zeros(n // 2 + 1)
    return 20 * np.log10(np.abs(np.fft.rfft(W, axis=1)).mean(0) + 1e-12)


def _tones(sig: np.ndarray, beats: np.ndarray, period: float) -> list[tuple[float, float]]:
    """Hasta dos tonos que sobresalen en los golpes, mirando cada posición del compás
    por separado (el acento suena solo en el 1). -> [(frecuencia, prominencia dB)]"""
    f = np.fft.rfftfreq(4096, 1 / SR)
    ok = (f > 500) & (f < 6000)
    cands = []
    for r in range(4):
        d = _spec(sig, beats[r::4]) - _spec(sig, beats[r::4] + period / 2)
        for i in np.argsort(np.where(ok, d, -99))[::-1][:3]:
            cands.append((float(d[i]), float(f[i])))
    cands.sort(reverse=True)
    out: list[tuple[float, float]] = []
    for prom, fc in cands:
        if prom < MIN_PROMINENCE_DB:
            break
        if all(abs(fc - o) > 150 for o, _ in out):
            out.append((fc, prom))
        if len(out) == 2:
            break
    return out


def detect(x: np.ndarray, beats: np.ndarray) -> ClickInfo:
    """¿Hay un click grabado? `x` (n, canales) a 44,1 kHz; `beats` (s) de la canción."""
    beats = np.asarray(beats, float)
    beats = beats[(beats > 0.1) & (beats < len(x) / SR - TEMPLATE_SECONDS - 0.1)]
    if len(beats) < 24:
        return ClickInfo(False, "canción demasiado corta")
    period = float(np.median(np.diff(beats)))
    best = None
    for channel in ("mid", "side"):
        sig = _signal(x, channel)
        if np.std(sig) < 1e-3 * (np.std(x) + 1e-12):
            continue  # un lado vacío (canción mono): ahí no hay nada
        good = []
        for f0, prom in _tones(sig, beats, period):
            narrow = _band(sig, f0 - 30, f0 + 30)
            wide = _band(sig, f0 * 0.7, f0 * 1.3)
            on = np.array([np.sum(narrow[int(t * SR):int((t + 0.08) * SR)] ** 2) for t in beats])
            off = np.array([np.sum(narrow[int((t + period / 2) * SR):int((t + period / 2 + 0.08) * SR)] ** 2) for t in beats])
            present = float(np.mean(10 * np.log10((on + 1e-12) / (off + 1e-12)) > 6))
            purity = float(np.median([np.sum(narrow[int(t * SR):int((t + 0.08) * SR)] ** 2)
                                      / (np.sum(wide[int(t * SR):int((t + 0.08) * SR)] ** 2) + 1e-12) for t in beats]))
            log.info("click? %s %.0f Hz: sobresale %.1f dB, en %.0f%% de los golpes, pureza %.2f",
                     channel, f0, prom, 100 * present, purity)
            if present >= MIN_PRESENT * (0.8 if good else 1.0) and purity >= MIN_PURITY:
                good.append(f0)
        if good and (best is None or len(good) > len(best[1])):
            best = (channel, good)
    if best is None:
        return ClickInfo(False, "no hay un tono de click en casi todos los golpes")
    return ClickInfo(True, "", best[0], best[1], beats)


def _frac_shift(w: np.ndarray, d: float) -> np.ndarray:
    n = len(w)
    F = np.fft.rfft(w, 2 * n)
    f = np.fft.rfftfreq(2 * n)
    return np.fft.irfft(F * np.exp(-2j * np.pi * f * d), 2 * n)[:n]


def _hits(x: np.ndarray, info: ClickInfo) -> np.ndarray:
    """Inicio de cada golpe (muestras): la subida del tono más fuerte cerca de cada pulso."""
    sig = _signal(x, info.channel)
    bands = [_band(sig, f0 - 40, f0 + 40) for f0 in info.tones]
    L = int(TEMPLATE_SECONDS * SR)
    hits = []
    for b in info.beats:
        a, z = int((b - 0.06) * SR), int((b + 0.06) * SR)
        if a < 200 or z + L + 200 >= len(sig):
            continue
        k = int(np.argmax([np.sum(bd[a:z] ** 2) for bd in bands]))
        env = np.convolve(np.abs(bands[k][a:z]), np.ones(64) / 64, "same")
        j = int(np.argmax(env))
        i = j
        while i > 0 and env[i] > 0.3 * env[j]:
            i -= 1
        hits.append(a + i - int(0.004 * SR))
    return np.array(hits, float)


def _template_pass(x: np.ndarray, info: ClickInfo, hits: np.ndarray) -> np.ndarray:
    """El click de cada tono aprendido y restado golpe a golpe (con su volumen) -> pista de click."""
    L = int(TEMPLATE_SECONDS * SR)
    track = np.zeros_like(x)
    for f0 in info.tones:
        band = _comb(x, f0)
        for ch in range(x.shape[1]):
            starts = hits.copy()
            W = np.array([band[int(s):int(s) + L, ch] for s in starts])
            T = W.mean(0)
            for _ in range(3):
                new = []
                for s in starts:
                    seg = band[int(s) - 60:int(s) + L + 60, ch]
                    c = np.correlate(seg, T, "valid")
                    j = int(np.argmax(c))
                    frac = 0.0
                    if 0 < j < len(c) - 1:
                        y0, y1, y2 = c[j - 1], c[j], c[j + 1]
                        den = y0 - 2 * y1 + y2
                        frac = 0.5 * (y0 - y2) / den if den < 0 else 0.0
                    new.append(int(s) - 60 + j + frac)
                starts = np.array(new)
                W = np.array([_frac_shift(band[int(s) - 8:int(s) - 8 + L + 16, ch], -(s - int(s)))[8:8 + L]
                              for s in starts])
                ncc = (W @ T) / (np.linalg.norm(W, axis=1) * np.linalg.norm(T) + 1e-12)
                weights = np.clip(ncc, 0, None) ** 2
                T = (weights[:, None] * W).sum(0) / (weights.sum() + 1e-12)
            ncc = (W @ T) / (np.linalg.norm(W, axis=1) * np.linalg.norm(T) + 1e-12)
            gains = np.clip((W @ T) / (T @ T + 1e-12), 0, None) * (ncc > 0.3)
            for s, g in zip(starts, gains):
                if g <= 0:
                    continue
                i0 = int(s)
                seg = _frac_shift(np.concatenate([np.zeros(8), T * g, np.zeros(8)]), s - i0)
                track[i0 - 8:i0 - 8 + len(seg), ch] += seg
    return track


def _spectral_pass(x: np.ndarray, info: ClickInfo, n_fft: int = 4096, hop: int = 256,
                   half_bins: int = 4, floor: float = 0.05) -> np.ndarray:
    """Lo que quede del click, bajado en sus armónicos golpe a golpe (resta espectral) -> la mezcla sin él."""
    period = float(np.median(np.diff(info.beats)))
    win = np.hanning(n_fft)
    bins = np.array(sorted({int(round(f0 * h * n_fft / SR)) + d for f0 in info.tones for h in range(1, HARMONICS + 1)
                            for d in range(-half_bins, half_bins + 1) if f0 * h < SR / 2 - 200}))
    tail = int(TEMPLATE_SECONDS * SR / hop)
    out = np.zeros_like(x)
    for ch in range(x.shape[1]):
        pad = np.pad(x[:, ch], (n_fft // 2, n_fft // 2))
        frames = 1 + (len(pad) - n_fft) // hop
        X = np.empty((frames, n_fft // 2 + 1), complex)
        for i in range(0, frames, 2048):  # por partes: una canción larga no llena la memoria
            idx = np.arange(n_fft)[None, :] + hop * np.arange(i, min(frames, i + 2048))[:, None]
            X[i:i + len(idx)] = np.fft.rfft(pad[idx] * win, axis=1)
        M = np.abs(X)
        hf = np.round((info.beats - 0.02) * SR / hop).astype(int)
        hf = hf[(hf > 0) & (hf + tail < frames)]
        mid = np.round((info.beats + period / 2 - 0.02) * SR / hop).astype(int)
        mid = mid[(mid > 0) & (mid + 6 < frames)]
        if len(hf) < 8 or len(mid) < 8:
            out[:, ch] = x[:, ch]
            continue
        base = np.median(np.stack([M[m:m + 6][:, bins] for m in mid]), axis=(0, 1))
        prof = np.clip(np.median(np.stack([M[h:h + tail][:, bins] for h in hf]), axis=0) - base[None, :], 0, None)
        G = np.ones((frames, len(bins)))
        for h in hf:
            seg = M[h:h + tail][:, bins]
            scale = float(np.clip(np.sum(seg * prof) / (np.sum(prof * prof) + 1e-12), 0, 3))
            gain = np.sqrt(np.clip(1 - (scale * prof) ** 2 / (seg ** 2 + 1e-12), floor ** 2, 1))
            G[h:h + tail] = np.minimum(G[h:h + tail], gain)
        X[:, bins] *= G
        y = np.zeros(n_fft + hop * (frames - 1))
        wsum = np.zeros_like(y)
        for i in range(0, frames, 2048):
            part = np.fft.irfft(X[i:i + 2048], n_fft, axis=1) * win
            for j, row in enumerate(part):
                k = (i + j) * hop
                y[k:k + n_fft] += row
                wsum[k:k + n_fft] += win ** 2
        y /= np.maximum(wsum, 1e-8)
        out[:, ch] = y[n_fft // 2:n_fft // 2 + len(x)]
    return out


def remove(x: np.ndarray, info: ClickInfo) -> tuple[np.ndarray, np.ndarray]:
    """(pista de click, audio sin click); las dos suman `x` exacto."""
    if not info.found or x.ndim != 2:
        return np.zeros_like(x), x
    hits = _hits(x, info)
    if len(hits) < 8:
        return np.zeros_like(x), x
    first = x - _template_pass(x, info, hits)
    clean = _spectral_pass(first, info).astype(x.dtype)
    return x - clean, clean


def present_in(x: np.ndarray, info: ClickInfo) -> float:
    """Cuánto sobresale el click en esta pista (dB, golpes vs. medio pulso después)."""
    if not info.found:
        return 0.0
    period = float(np.median(np.diff(info.beats)))
    sig = _signal(x, info.channel)
    best = -99.0
    for f0 in info.tones:
        narrow = _band(sig, f0 - 30, f0 + 30)
        on = np.mean([np.sum(narrow[int(t * SR):int((t + 0.08) * SR)] ** 2) for t in info.beats])
        off = np.mean([np.sum(narrow[int((t + period / 2) * SR):int((t + period / 2 + 0.08) * SR)] ** 2)
                       for t in info.beats])
        best = max(best, 10 * np.log10((on + 1e-12) / (off + 1e-12)))
    return float(best)
