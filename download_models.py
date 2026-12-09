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
if sp.ULTRA:
    extra = (sp.M_VOCALS_2,)
for m in (sp.M_VOCALS, *extra, sp.M_KARAOKE, sp.M_SW6, sp.M_DRUMSEP):
    print(f"→ {m}")
    s = Separator(log_level=logging.WARNING, model_file_dir=str(MODELS), output_dir=str(MODELS / "_tmp"))
    s.load_model(model_filename=m)
if sp.ULTRA:  # calidad «ultra» (Modal): los modelos que se promedian (los que ya están no se bajan otra vez)
    for m in (*sp.VOCALS_ULTRA[2:], *sp.KARAOKE_ULTRA[1:], sp.M_BLEED):
        print(f"→ {m} («ultra»)")
        for intento in range(3):  # son grandes (hasta 1,7 GB): una descarga cortada se repite
            try:
                s = Separator(log_level=logging.WARNING, model_file_dir=str(MODELS), output_dir=str(MODELS / "_tmp"))
                s.load_model(model_filename=m)
                break
            except Exception as error:  # el separador funciona igual sin él (se promedian los demás)
                print(f"  ⚠️ {m}: {error}" if intento == 2 else f"  reintento ({error})")
print(f"→ {sp.MEGA_CKPT} (1.4 GB)")
sp.ensure_mega(MODELS)

# Tempo, compás, tono y partes (notebook «Estructura»): HTDemucs 6 para las pistas que
# espera All-In-One, Beat This! (pulsos y tiempos 1) y All-In-One (partes).
if os.environ.get("STEM_STRUCTURE", "0").lower() in ("1", "true", "yes", "on"):
    print(f"→ {sp.M_DEMUCS_6S}")
    s = Separator(log_level=logging.WARNING, model_file_dir=str(MODELS), output_dir=str(MODELS / "_tmp"))
    s.load_model(model_filename=sp.M_DEMUCS_6S)
    print("→ Beat This! (final0)")
    from beat_this.inference import load_checkpoint
    load_checkpoint("final0")
    print("→ All-In-One (harmonix-all, 8 modelos)")
    from allin1_infer.models.loaders import load_ensemble_model
    load_ensemble_model("harmonix-all", device="cpu")
print("Modelos listos en", MODELS)
