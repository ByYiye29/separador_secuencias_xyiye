# Herramienta de Modal con uv (lo usan instalar.sh y claves.sh). Define $MODAL.
# Con uv se usa una Python 3.11 propia y piezas ya compiladas (cbor2 6.x no tiene versión
# para Macs Intel y pediría Rust: la 5.x es Python puro y Modal funciona igual).
if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ] && [ ! -x "$HOME/.cargo/bin/uv" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
UV="$(command -v uv 2>/dev/null || true)"
[ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ] && UV="$HOME/.local/bin/uv"
[ -z "$UV" ] && [ -x "$HOME/.cargo/bin/uv" ] && UV="$HOME/.cargo/bin/uv"
if [ -z "$UV" ]; then
  echo "⚠️ No se pudo instalar uv. Cierra y abre la Terminal y vuelve a intentarlo."
  exit 1
fi
"$UV" tool install --quiet --python 3.11 --force --with "cbor2<6" modal
MODAL="$UV tool run --python 3.11 --with cbor2<6 modal"

CLAVES_FILE="$HOME/.separador_modal_claves"   # «Nombre:clave» por línea (solo en tu computadora)

# Una clave fácil de escribir: tres palabras y dos números (p. ej. cedro-gozo-41).
nueva_clave() {
  local palabras=(alba arpa aurora bosque brisa cedro cielo coral cosecha cruz cumbre dulce
    estrella fe flauta fuente gloria gozo gracia himno isla jardin lago luz llama manantial
    mar mesa miel monte nube oasis olivo paz perla piedra pino playa pradera rio roca rosa
    sal salmo sol sendero tierra trigo valle vid viento vina zafiro arco ancla canto coro
    bendicion amor alegria esperanza luna fuego rocio senda faro puerta camino nardo lirio)
  local n=${#palabras[@]}
  local a b c
  a=${palabras[$(( $(od -An -N2 -tu2 /dev/urandom) % n ))]}
  b=${palabras[$(( $(od -An -N2 -tu2 /dev/urandom) % n ))]}
  c=${palabras[$(( $(od -An -N2 -tu2 /dev/urandom) % n ))]}
  printf '%s-%s-%s-%02d' "$a" "$b" "$c" $(( $(od -An -N2 -tu2 /dev/urandom) % 100 ))
}

# Sube las claves a Modal (secreto «separador») y reinicia el separador para usarlas.
subir_claves() {
  local lista
  lista="$(grep -v '^[[:space:]]*$' "$CLAVES_FILE" | paste -sd, -)"
  $MODAL secret create --force separador STEM_API_TOKEN="$lista" >/dev/null
}
