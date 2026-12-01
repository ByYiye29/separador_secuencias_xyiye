#!/usr/bin/env bash
# Arranca Stem Splitter en http://localhost:8000
set -e
cd "$(dirname "$0")"
. .venv/bin/activate
# Mac: si alguna operación no existe en la GPU de Apple, se hace en la CPU en vez de fallar
export PYTORCH_ENABLE_MPS_FALLBACK=1
exec uvicorn app:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}" --no-access-log
