#!/usr/bin/env bash
# Instala el separador en tu cuenta de Modal (una vez) y te da el enlace para LibreTracks.
#   bash modal/instalar.sh            # A10G
#   SEPARADOR_GPU=A100 bash modal/instalar.sh
# Volver a ejecutarlo actualiza el separador a la última versión (no repite la descarga
# de modelos salvo que pongas DESCARGAR=1).
set -euo pipefail
cd "$(dirname "$0")/.."

echo "▶ 1/5 Herramienta de Modal"
# Con uv: descarga sola una Python compatible (la misma 3.11 que usa el separador en Modal) y
# piezas ya compiladas. Con la Python del sistema, en Macs Intel, pip intentaba compilar cbor2.
if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ] && [ ! -x "$HOME/.cargo/bin/uv" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
UV="$(command -v uv 2>/dev/null || true)"
[ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ] && UV="$HOME/.local/bin/uv"
[ -z "$UV" ] && [ -x "$HOME/.cargo/bin/uv" ] && UV="$HOME/.cargo/bin/uv"
if [ -z "$UV" ]; then
  echo "⚠️ No se pudo instalar uv. Cierra y abre la Terminal y vuelve a ejecutar: bash modal/instalar.sh"
  exit 1
fi
# cbor2 6.x no trae versión lista para Macs Intel (pediría compilar con Rust): la 5.x es
# Python puro y Modal funciona igual con ella.
"$UV" tool install --quiet --python 3.11 --force --with "cbor2<6" modal
MODAL="$UV tool run --python 3.11 --with cbor2<6 modal"
$MODAL --version

echo "▶ 2/5 Sesión de Modal (se abre el navegador la primera vez)"
if ! $MODAL token info >/dev/null 2>&1; then
  $MODAL setup
fi

echo "▶ 3/5 Clave para que solo tu LibreTracks use el separador"
CLAVE_FILE="$HOME/.separador_modal_clave"
if [ ! -s "$CLAVE_FILE" ]; then
  openssl rand -base64 18 | tr '+/' '-_' | tr -d '=\n' > "$CLAVE_FILE"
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
