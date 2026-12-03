"""Segundo proceso del separador: ejecuta etapas en otra GPU a la vez que la principal.

Con dos GPU (Kaggle da «T4 x2") la etapa más larga (MVSep Mega) corre en la
GPU 0 mientras este proceso hace, en la GPU 1, la voz principal/coros y el
bajo/guitarra/piano (y, en una segunda fase, los instrumentos extra mientras la
GPU 0 divide la batería). Es un proceso aparte, con CUDA_VISIBLE_DEVICES
apuntando a la otra GPU, para que los dos no compartan memoria ni contexto.

Lo lanza `separator_pipeline._GpuWorker` con la tarea en JSON como argumento y
lee su salida: cada línea que empieza por `@@LT ` es un evento JSON
(`start`, `progress`, `done`, `error`). Todo lo demás (avisos de las
librerías) se ignora.
"""
from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

MARK = "@@LT "


def emit(**event) -> None:
    sys.stdout.write(MARK + json.dumps(event) + "\n")
    sys.stdout.flush()


def main() -> int:
    spec = json.loads(sys.argv[1])
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import separator_pipeline as sp

    current = {"key": None, "last": 0.0}

    def progress(frac: float) -> None:
        now = time.monotonic()
        if frac >= 1 or now - current["last"] >= 0.5:
            current["last"] = now
            emit(progress=current["key"], frac=round(float(frac), 4))

    runner = sp.Runner(Path(spec["model_dir"]), Path(spec["work_dir"]), progress)
    for task in spec["tasks"]:
        key = task["key"]
        current["key"] = key
        emit(start=key)
        try:
            if task["kind"] == "model":
                res = runner.run_model(task["model"], Path(task["input"]), task["out_sub"])
                files = {k: str(v) for k, v in res.items()}
            elif task["kind"] == "extras":
                files = sp.run_extras(runner, Path(task["input"]), Path(task["out_dir"]), int(task["n"]),
                                      task.get("names"))
                files = {k: str(v) for k, v in files.items()}
            else:
                raise ValueError(f"tarea desconocida: {task['kind']}")
        except BaseException as error:  # noqa: BLE001 — se informa y el proceso principal la repite
            traceback.print_exc()
            emit(error=key, message=f"{type(error).__name__}: {error}")
            return 1
        emit(done=key, files=files)
    return 0


if __name__ == "__main__":
    sys.exit(main())
