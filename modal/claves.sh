#!/usr/bin/env bash
# Claves del separador en Modal: una por persona, fácil de escribir en LibreTracks.
#   bash modal/claves.sh                 # ver las claves
#   bash modal/claves.sh nueva "Ana"     # crear la clave de Ana (y decírsela)
#   bash modal/claves.sh quitar "Ana"    # quitarle el acceso a Ana
set -euo pipefail
cd "$(dirname "$0")/.."
. modal/_cli.sh >/dev/null
touch "$CLAVES_FILE"; chmod 600 "$CLAVES_FILE"

case "${1:-}" in
  nueva)
    nombre="${2:?Escribe el nombre: bash modal/claves.sh nueva \"Ana\"}"
    nombre="${nombre//[:,]/ }"
    if grep -q "^${nombre}:" "$CLAVES_FILE"; then
      echo "Ya existe una clave para «${nombre}»:"; grep "^${nombre}:" "$CLAVES_FILE" | cut -d: -f2-; exit 0
    fi
    clave="${3:-$(nueva_clave)}"
    echo "${nombre}:${clave}" >> "$CLAVES_FILE"
    subir_claves
    $MODAL deploy modal_app.py >/dev/null
    echo "✅ Clave de «${nombre}»: $clave"
    echo "   Que la escriba una vez en LibreTracks (Separar canción en pistas → Clave)."
    ;;
  quitar)
    nombre="${2:?Escribe el nombre: bash modal/claves.sh quitar \"Ana\"}"
    if ! grep -q "^${nombre}:" "$CLAVES_FILE"; then echo "No hay clave para «${nombre}»."; exit 1; fi
    grep -v "^${nombre}:" "$CLAVES_FILE" > "$CLAVES_FILE.tmp" || true
    mv "$CLAVES_FILE.tmp" "$CLAVES_FILE"
    if [ ! -s "$CLAVES_FILE" ]; then echo "⚠️ No puedes quitar la última clave."; exit 1; fi
    subir_claves
    $MODAL deploy modal_app.py >/dev/null
    echo "✅ «${nombre}» ya no puede usar el separador."
    ;;
  *)
    echo "Claves del separador (nombre: clave):"
    sed 's/:/: /' "$CLAVES_FILE"
    ;;
esac
