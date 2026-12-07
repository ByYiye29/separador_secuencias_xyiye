#!/usr/bin/env bash
# Instala el separador en tu cuenta de Modal (una vez) y te da el enlace para LibreTracks.
#   bash modal/instalar.sh            # A10G
#   SEPARADOR_GPU=A100 bash modal/instalar.sh
# Volver a ejecutarlo actualiza el separador a la última versión (no repite la descarga
# de modelos salvo que pongas DESCARGAR=1).
set -euo pipefail
cd "$(dirname "$0")/.."

echo "▶ 1/5 Herramienta de Modal"
# Modal necesita Python 3.11 o más nuevo (el «python3» que trae la Mac suele ser 3.9).
PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "⚠️ Falta Python 3.11 o más nuevo. Instálalo desde https://www.python.org/downloads/ (botón amarillo «Download Python»),"
  echo "   cierra y vuelve a abrir la Terminal, y ejecuta otra vez: bash modal/instalar.sh"
  exit 1
fi
echo "  usando $($PY --version)"
$PY -m pip install --user --quiet --upgrade modal
MODAL="$PY -m modal"

echo "▶ 2/5 Sesión de Modal (se abre el navegador la primera vez)"
if ! $MODAL token info >/dev/null 2>&1; then
  $MODAL setup
fi

echo "▶ 3/5 Clave para que solo tu LibreTracks use el separador"
CLAVE_FILE="$HOME/.separador_modal_clave"
if [ ! -s "$CLAVE_FILE" ]; then
  $PY -c "import secrets; print(secrets.token_urlsafe(18))" > "$CLAVE_FILE"
  chmod 600 "$CLAVE_FILE"
fi
CLAVE="$(cat "$CLAVE_FILE")"
$MODAL secret create --force separador STEM_API_TOKEN="$CLAVE" >/dev/null

echo "▶ 4/5 Modelos (≈7 GB, solo la primera vez: 10–20 min, sin gastar GPU)"
if [ "${DESCARGAR:-0}" = "1" ] || [ ! -f "$HOME/.separador_modal_modelos" ]; then
  $MODAL run modal_app.py::descargar
  date > "$HOME/.separador_modal_modelos"
else
  echo "  ya estaban (DESCARGAR=1 para repetir)"
fi

echo "▶ 5/5 Publicar el separador"
SALIDA="$($MODAL deploy modal_app.py 2>&1 | tee /dev/stderr)"
URL="$(printf '%s\n' "$SALIDA" | grep -Eo 'https://[A-Za-z0-9.-]+\.modal\.run' | head -1)"
echo
if [ -n "$URL" ]; then
  echo "✅ Listo. Pega este enlace en LibreTracks (Separar canción en pistas, o Voz guía → anuncios IA):"
  echo
  echo "   $URL/?token=$CLAVE"
  echo
  echo "La primera vez tarda ~1–2 min en responder (enciende la GPU); luego es inmediato."
else
  echo "⚠️ No encontré el enlace en la salida de arriba: búscalo (termina en .modal.run) y añádele /?token=$CLAVE"
fi
