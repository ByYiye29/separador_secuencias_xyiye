"""Descarga por adelantado todos los modelos (≈4 GB) a ./models (o a STEM_MODEL_DIR)."""
import logging
import os
from pathlib import Path

# Solo hay que descargarlos: se cargan en CPU para no tocar la GPU, que puede
# estar ocupada por un servidor ya arrancado (en Colab, al volver a ejecutar todo).
os.environ["CUDA_VISIBLE_DEVICES"] = ""

from audio_separator.separator import Separator

import separator_pipeline as sp

MODELS = Path(os.environ.get("STEM_MODEL_DIR") or Path(__file__).resolve().parent / "models")
MODELS.mkdir(parents=True, exist_ok=True)

extra = (sp.M_VOCALS_2,) if os.environ.get("STEM_VOCALS_ENSEMBLE", "0").lower() not in ("0", "false", "no", "off") else ()
for m in (sp.M_VOCALS, *extra, sp.M_KARAOKE, sp.M_SW6, sp.M_DRUMSEP):
    print(f"→ {m}")
    s = Separator(log_level=logging.WARNING, model_file_dir=str(MODELS), output_dir=str(MODELS / "_tmp"))
    s.load_model(model_filename=m)
print(f"→ {sp.MEGA_CKPT} (1.4 GB)")
sp.ensure_mega(MODELS)
print("Modelos listos en", MODELS)
