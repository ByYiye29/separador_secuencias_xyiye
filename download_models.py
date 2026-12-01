"""Descarga por adelantado todos los modelos (≈4 GB) a ./models."""
import logging
from pathlib import Path

from audio_separator.separator import Separator

import separator_pipeline as sp

MODELS = Path(__file__).resolve().parent / "models"
MODELS.mkdir(exist_ok=True)

for m in (sp.M_VOCALS, sp.M_KARAOKE, sp.M_SW6, sp.M_DRUMSEP):
    print(f"→ {m}")
    s = Separator(log_level=logging.WARNING, model_file_dir=str(MODELS), output_dir=str(MODELS / "_tmp"))
    s.load_model(model_filename=m)
print(f"→ {sp.MEGA_CKPT} (1.4 GB)")
sp.ensure_mega(MODELS)
print("Modelos listos en", MODELS)
