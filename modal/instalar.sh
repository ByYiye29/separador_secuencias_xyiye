#!/usr/bin/env bash
# Instala el separador en tu cuenta de Modal (una vez) y te da el enlace para LibreTracks.
#   bash modal/instalar.sh            # A10G
#   SEPARADOR_GPU=A100 bash modal/instalar.sh
# Volver a ejecutarlo actualiza el separador a la última versión (no repite la descarga
# de modelos salvo que pongas DESCARGAR=1).
set -euo pipefail
cd "$(dirname "$0")/.."

echo "▶ 1/5 Herramienta de Modal"
. modal/_cli.sh
$MODAL --version

echo "▶ 2/5 Sesión de Modal (se abre el navegador la primera vez)"
if ! $MODAL token info >/dev/null 2>&1; then
  $MODAL setup
fi

echo "▶ 3/5 Claves: cada persona tiene la suya (bash modal/claves.sh nueva \"Nombre\")"
touch "$CLAVES_FILE"; chmod 600 "$CLAVES_FILE"
if [ ! -s "$CLAVES_FILE" ]; then
  # La clave de la primera instalación sigue valiendo (por si ya la pegaste en algún sitio).
  [ -s "$HOME/.separador_modal_clave" ] && echo "Primera:$(cat "$HOME/.separador_modal_clave")" >> "$CLAVES_FILE"
  echo "Yo:$(nueva_clave)" >> "$CLAVES_FILE"
fi
subir_claves
MI_CLAVE="$(grep '^Yo:' "$CLAVES_FILE" | head -1 | cut -d: -f2-)"
[ -z "$MI_CLAVE" ] && MI_CLAVE="$(head -1 "$CLAVES_FILE" | cut -d: -f2-)"

# Sube cuando cambian los modelos (2: calidad «ultra»; 3: anti-bleed): así una actualización
# baja solo los que faltan, sin repetir los que ya están. (LibreTracks lee este número.)
MODELOS_VERSION=3
echo "▶ 4/5 Modelos (≈7 GB la primera vez, 10–20 min; en una actualización solo los nuevos; sin gastar GPU)"
if [ "${DESCARGAR:-0}" = "1" ] || [ "$(head -1 "$HOME/.separador_modal_modelos" 2>/dev/null)" != "v$MODELOS_VERSION" ]; then
  $MODAL run modal_app.py::descargar
  { echo "v$MODELOS_VERSION"; date; } > "$HOME/.separador_modal_modelos"
else
  echo "  ya estaban (DESCARGAR=1 para repetir)"
fi

echo "▶ 5/5 Publicar el separador"
SALIDA="$($MODAL deploy modal_app.py 2>&1 | tee /dev/stderr)"
URL="$(printf '%s\n' "$SALIDA" | grep -Eo 'https://[A-Za-z0-9.-]+\.modal\.run' | head -1)"
echo
if [ -n "$URL" ]; then
  echo "✅ Listo. Separador: $URL"
  echo
  echo "   Tu clave: $MI_CLAVE"
  echo
  echo "LibreTracks ya trae la dirección: solo escribe tu clave una vez (Separar canción en pistas → Clave)."
  echo "Para tus amigos: bash modal/claves.sh nueva \"Nombre\"  (a cada uno, la suya)."
  echo "La primera vez tarda ~1–2 min en responder (enciende la GPU); luego es inmediato."
else
  echo "⚠️ No encontré el enlace en la salida de arriba (termina en .modal.run). Tu clave: $MI_CLAVE"
fi
