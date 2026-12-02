"""Inferencia directa de modelos BS-Roformer (formato Music-Source-Separation-Training).

Se usa para modelos que audio-separator no trae en su catálogo, como
"MVSep Mega 53 Stems" (ZFTurbo, MIT), que separa percusión, pandereta, congas,
triángulo, campanas, cuerdas, metales, sintes, etc.

- La configuración YAML se lee con un cargador seguro (solo admite !!python/tuple).
- Los pesos se cargan con weights_only=True (nunca se ejecuta código del archivo).
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Callable

import numpy as np
import torch
import yaml

log = logging.getLogger("roformer")


class _SafeTupleLoader(yaml.SafeLoader):
    pass


_SafeTupleLoader.add_constructor(
    "tag:yaml.org,2002:python/tuple", lambda loader, node: tuple(loader.construct_sequence(node))
)


def load_config(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.load(f, Loader=_SafeTupleLoader)


_MODEL_KEYS = {
    "dim", "depth", "stereo", "num_stems", "time_transformer_depth", "freq_transformer_depth",
    "linear_transformer_depth", "freqs_per_bands", "dim_head", "heads", "attn_dropout", "ff_dropout",
    "flash_attn", "dim_freqs_in", "stft_n_fft", "stft_hop_length", "stft_win_length", "stft_normalized",
    "mask_estimator_depth", "mlp_expansion_factor", "skip_connection",
}


def pick_device() -> torch.device:
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


class RoformerModel:
    def __init__(self, config_path: Path, ckpt_path: Path, device: torch.device | None = None,
                 keep: list[str] | None = None):
        from audio_separator.separator.uvr_lib_v5.roformer.bs_roformer import BSRoformer

        self.cfg = load_config(config_path)
        self.instruments: list[str] = list(self.cfg["training"]["instruments"])
        self.device = device or pick_device()
        mcfg = {k: v for k, v in self.cfg["model"].items() if k in _MODEL_KEYS}
        if self.device.type == "cpu":
            mcfg["flash_attn"] = False
        # Construir sin inicialización aleatoria (los pesos se sobrescriben al cargar):
        # con 53 pistas hay miles de capas y la inicialización tardaba ~30 s.
        saved_reset = torch.nn.Linear.reset_parameters
        torch.nn.Linear.reset_parameters = lambda self: None
        try:
            self.model = BSRoformer(**mcfg)
        finally:
            torch.nn.Linear.reset_parameters = saved_reset
        # mmap: los pesos se leen del disco bajo demanda en vez de copiarse en RAM
        # (con assign=True el modelo usa directamente esos tensores). Importante en
        # equipos con 8 GB: evita tener el checkpoint y el modelo duplicados.
        sd = torch.load(ckpt_path, map_location="cpu", weights_only=True, mmap=True)
        if isinstance(sd, dict) and "state_dict" in sd:
            sd = sd["state_dict"]
        missing, unexpected = self.model.load_state_dict(sd, strict=False, assign=True)
        # rotary freqs son buffers que pueden faltar/sobrar según versión; el resto debe cuadrar
        bad = [k for k in list(missing) + list(unexpected) if "rotary" not in k]
        if bad:
            raise RuntimeError(f"Los pesos no coinciden con la arquitectura: {bad[:5]}")
        if keep:
            # Se podan las pistas no usadas ANTES de convertir a fp32: menos memoria
            self.keep_only(keep)
        # El checkpoint viene en fp16 y, con assign=True, el modelo hereda ese tipo.
        # La CPU no acelera fp16 (va en un solo núcleo y ~50x más lento): se pasa a fp32.
        # En GPU NVIDIA se usa fp16 (rápido y la mitad de memoria).
        # En GPU NVIDIA: autocast fp16 (las capas pesadas en fp16, la STFT en fp32).
        # Convertir el modelo entero con .half() rompería la STFT (ventana fp32).
        self.half = self.device.type == "cuda" and os.environ.get("STEM_FP32") != "1"
        self.model = self.model.float().eval().to(self.device)
        hop = self.cfg["model"].get("stft_hop_length", 512)
        dim_t = self.cfg.get("inference", {}).get("dim_t") or self.cfg["audio"].get("dim_t", 801)
        self.chunk = int(hop * (dim_t - 1))

    def keep_only(self, names: list[str]) -> None:
        """Deja solo los estimadores de máscara de las pistas pedidas (libera memoria).

        Las pistas que se conservan salen idénticas; las demás no se calculan
        (en el modelo de 53 pistas ahorra buena parte del tiempo)."""
        idx = [self.instruments.index(n) for n in names]
        self.model.mask_estimators = torch.nn.ModuleList([self.model.mask_estimators[i] for i in idx])
        self.model.num_stems = len(idx)
        self.instruments = [self.instruments[i] for i in idx]

    def _select(self, names: list[str] | None):
        """Activa temporalmente solo las pistas pedidas; devuelve la función para restaurar."""
        if not names:
            return lambda: None
        full_masks, full_names, full_n = self.model.mask_estimators, self.instruments, self.model.num_stems
        idx = [full_names.index(n) for n in names]
        self.model.mask_estimators = torch.nn.ModuleList([full_masks[i] for i in idx])
        self.model.num_stems = len(idx)
        self.instruments = [full_names[i] for i in idx]

        def restore():
            self.model.mask_estimators, self.instruments, self.model.num_stems = full_masks, full_names, full_n

        return restore

    def separate(self, mix: np.ndarray, overlap: int = 2, chunk_seconds: float | None = None,
                 on_progress: Callable[[float], None] | None = None,
                 stems: list[str] | None = None) -> dict[str, np.ndarray]:
        restore = self._select(stems)
        try:
            return self._separate(mix, overlap, chunk_seconds, on_progress)
        finally:
            restore()

    @torch.no_grad()
    def _separate(self, mix: np.ndarray, overlap: int = 2, chunk_seconds: float | None = None,
                  on_progress: Callable[[float], None] | None = None) -> dict[str, np.ndarray]:
        """mix: (2, n) float32 -> {instrumento: (2, n) float32}

        chunk_seconds: longitud de bloque. La atención crece con el cuadrado de
        esta longitud, así que en CPU bloques más cortos son mucho más rápidos.
        """
        n = mix.shape[1]
        sr = self.cfg["audio"].get("sample_rate", 44100)
        C = int(chunk_seconds * sr) if chunk_seconds else self.chunk
        step = max(1, C // max(1, overlap))
        # relleno con silencio al principio y al final para que los bordes reciban ventanas completas
        pad = C - step
        n_steps = max(1, int(np.ceil((n + pad) / step)))
        total = (n_steps - 1) * step + C
        x = np.pad(mix, ((0, 0), (pad, total - n - pad)), mode="constant")
        starts = list(range(0, total - C + 1, step))
        window = torch.hamming_window(C, periodic=False, device=self.device)
        S = len(self.instruments)
        # En GPU el resultado se suma en la RAM del sistema: con muchas pistas y una
        # canción larga ocuparía varios GB de la memoria de vídeo (en una T4 de
        # 15 GB no cabe junto al modelo). Cada bloque se calcula en la GPU y se copia.
        acc = torch.device("cpu") if self.device.type == "cuda" else self.device
        window_acc = window.to(acc)
        out = torch.zeros((S, 2, total), dtype=torch.float32, device=acc)
        cnt = torch.zeros((total,), dtype=torch.float32, device=acc)
        xt = torch.from_numpy(x).to(self.device)
        from contextlib import nullcontext
        amp = torch.autocast("cuda", dtype=torch.float16) if self.half else nullcontext()
        for i, s in enumerate(starts):
            if on_progress:
                on_progress(i / len(starts))
            part = xt[:, s:s + C].unsqueeze(0)
            with amp:
                y = self.model(part)[0].float()  # (S, 2, C)
            if y.dim() == 2:  # un solo stem
                y = y.unsqueeze(0)
            L = min(C, y.shape[-1])
            out[..., s:s + L] += (y[..., :L] * window[:L]).to(acc)
            cnt[s:s + L] += window_acc[:L]
            del y
        if on_progress:
            on_progress(1.0)
        out.div_(cnt.clamp(min=1e-8))
        out = out[..., pad:pad + n].cpu().numpy()
        return {name: out[i] for i, name in enumerate(self.instruments)}
