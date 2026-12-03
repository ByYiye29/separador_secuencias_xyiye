# Separador de secuencias

Web app y API para subir una canción y separarla en pistas individuales (WAV o FLAC), con los mejores modelos abiertos de separación que existen (comunidad UVR / `audio-separator` y MVSep Mega). Se integra con **LibreTracks**: con un botón, la canción separada entra en el setlist como multitrack listo para editar.


## ⚡ Gratis, rápido y sin ocupar espacio: Google Colab

[![Abrir en Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/ByYiye29/separador_secuencias_xyiye/blob/main/colab/Separador_Colab.ipynb)

Si tu ordenador no tiene espacio o no tiene tarjeta gráfica, abre el cuaderno de Colab: usa una **GPU gratuita de Google**, separa en **máxima calidad** en pocos minutos por canción y te da una dirección para usarlo desde el navegador o desde **LibreTracks**. En tu equipo no se instala nada. Los pasos están en [docs/COLAB.md](docs/COLAB.md).

## Qué pistas genera

| Grupo | Pistas |
|---|---|
| Voces | Voz principal, Coros |
| Instrumentos | Bajo, Guitarra, Piano, Sintetizadores, Órgano, Cuerdas (violín, viola, chelo), Metales, Vientos |
| Batería | Bombo, Caja, Toms, Hi‑hat, Ride, Crash |
| Percusión | Pandereta, Congas / bongós, Otras percusiones (shakers, cencerro, palmas, triángulo…) |
| Efectos y ambiente | FX, ruidos, ambiente y todo lo que no encaja en otra pista |

Son 20 pistas en modo **Máxima calidad** y 19 en modo **Rápido**, donde las voces salen en una sola pista. Las pistas sumadas reconstruyen **exactamente** la mezcla original. Los instrumentos que no suenan en una canción aparecen plegados en "Pistas casi vacías".

### Cómo se separa (en cascada)

**Máxima calidad**
1. **BS‑Roformer (viperx 1297)**: mezcla → voces + instrumental.
2. **Mel‑Roformer Karaoke**: voces → voz principal + coros.
3. **BS‑Roformer‑SW**: instrumental → bajo, guitarra, piano.
4. **MVSep Mega 53 Stems** ([ZFTurbo](https://github.com/ZFTurbo/Music-Source-Separation-Training/releases/tag/v1.0.21), licencia MIT): instrumental → pandereta, congas, percusión, sintes, órgano, cuerdas, metales, vientos.
5. **MDX23C DrumSep**: todo lo que no es voz ni instrumento reconocido → bombo, caja, toms, hi‑hat, ride, crash.
6. **Efectos y ambiente**: instrumental menos todas las pistas anteriores, es decir, lo que ningún modelo reconoce como instrumento.

**Rápido**: una sola pasada de MVSep Mega sobre la mezcla completa (voces, bajo, guitarra, piano, percusión e instrumentos), seguida de los pasos 5 y 6. En la mezcla de prueba separó la percusión y los efectos algo mejor que el modo máximo (6,9 dB frente a 6,6 dB, y el 55 % de los efectos frente al 42 %). Como contrapartida, las voces salen en una sola pista y el bajo, la guitarra y el piano tienen menos calidad que con los modelos especializados.

### Formato de salida
- WAV **PCM 24 bits, 44.1 kHz, estéreo**: el formato estándar de estudio, compatible con cualquier reproductor y DAW. Si alguna pista supera 0 dBFS, se aplica la misma ganancia a todas para que no recorten, sin alterar su balance. El formato se elige en cada separación: WAV 24 bits (por defecto), WAV 16 bits, FLAC 24 bits (sin pérdida, la mitad de tamaño) o WAV 32 bits float (sin ajuste de ganancia, pero algunos reproductores de móvil no lo abren y muestran 0:00). También se puede exportar a 44,1 o 48 kHz.
- **Las pistas conservan su nivel original.** Por defecto, audio-separator normaliza cada pista por separado. La app lo desactiva, así que al cargar los WAV en tu DAW suenan con el balance de la canción. En la etapa voz/instrumental, la suma reconstruye la mezcla de forma exacta.
- En la web, la reproducción usa previews MP3 192k para que cargue rápido (`STEM_PREVIEW_BITRATE`). Las descargas siempre son el WAV original.

## La interfaz

Al abrir **http://localhost:8000** tienes cinco secciones:

| Sección | Qué hace |
|---|---|
| **Nueva separación** | Subir la canción y elegir: preset, modo (máxima calidad / rápido), **qué pistas** quieres (por grupos), pistas combinadas, instrumentos extra, formato (WAV 24/16/32f, FLAC), 44,1 o 48 kHz, idioma y estilo de los nombres de archivo. Muestra las etapas que se van a ejecutar (si pides menos pistas, se saltan etapas y tarda menos) y te permite guardar tus opciones como predeterminadas. |
| **Trabajos** | La cola y el historial, con su progreso, filtros, cancelar, borrar, ZIP y **⇪ LibreTracks**. |
| **Resultado** | El mezclador multipista: ▶ por pista (escucharla sola), ▶ general (todas sincronizadas, también con la barra espaciadora), M/S, volumen por pista y master, forma de onda (clic para saltar), descarga por pista, ZIP, manifiesto y **⇪ Enviar a LibreTracks**. Las pistas casi vacías se pliegan al final y no se cargan hasta que las abres. |
| **Ajustes** | Información del servidor (CPU/GPU, precisión, caché, límites), el token de la API y tus opciones predeterminadas. |
| **Integración / API** | Endpoints, ejemplos con curl y TypeScript y tabla de opciones. La documentación interactiva está en `/docs`. |

### Presets

| Preset | Para qué |
|---|---|
| Recomendado | Todas las pistas, en WAV de 24 bits a 44,1 kHz |
| LibreTracks | 48 kHz, nombres sin acentos ni prefijos (cada archivo se convierte en una pista con nombre limpio) |
| Karaoke / ensayo | Solo voz principal, coros e instrumental. Mucho más rápido |
| Secuencias en vivo | Voces, bajo, guitarra, teclados, metales, vientos, efectos, batería completa y percusión completa |
| Todo | Todas las pistas, todas las combinadas y los instrumentos individuales extra |

## Enviar a LibreTracks

El botón **⇪ Enviar a LibreTracks** crea un **paquete de canción de LibreTracks (`.ltpkg`)** con el audio dentro:
- una pista por stem, agrupadas en carpetas (Voces, Instrumentos, Batería, Percusión…), con sus colores;
- el BPM estimado automáticamente;
- las pistas que duplicarían sonido (combinadas y extras), silenciadas.

Si el separador corre en el mismo ordenador que LibreTracks, el paquete se abre solo y **la canción entra en el setlist de la sesión abierta**, lista para editar en cualquier vista. Si está en otro equipo, se descarga el `.ltpkg` y basta con abrirlo con doble clic. LibreTracks necesita tener una sesión abierta.

El formato se comprobó importando paquetes generados por el separador con el propio código de LibreTracks (`import_song_package` + `validate_song`). Los detalles y las opciones para integrarlo dentro de LibreTracks están en [docs/LIBRETRACKS.md](docs/LIBRETRACKS.md).

## API para otras apps

Todo lo que hace la interfaz está disponible por HTTP en `/api/v1` (referencia en [docs/API.md](docs/API.md), Swagger en `/docs`). Para TypeScript hay un cliente sin dependencias en [`clients/separator-client.ts`](clients/separator-client.ts):

```ts
const sep = new SeparatorClient("http://localhost:8000");
const manifest = await sep.separate(file, { preset: "libretracks", onProgress: (j) => console.log(j.progress) });
```

## Requisitos de memoria (medidos)

Con una canción de **4 minutos**, en las mismas condiciones que un equipo de 8 GB (sin caché de modelos):

| Modo | Pico de RAM del proceso |
|---|---|
| Rápido | **3,4 GB** |
| Máxima calidad | **3,5 GB** (en la etapa de voz principal y coros) |

- **Con 8 GB de RAM funciona.** Cierra los programas pesados mientras procesa: Windows y el navegador ya ocupan 3–4 GB. Cada vez se carga un solo modelo, y los pesos del modelo grande se leen del disco bajo demanda.
- Con menos de 12 GB, la caché de modelos se desactiva sola (`STEM_CACHE_MODELS=auto`). Con 16 GB o más se activa y usa unos 6 GB.
- La memoria crece con la duración: para canciones de más de 6–7 minutos, conviene tener 12 GB o cortar la canción.
- **Disco**: ver [Espacio en disco](#espacio-en-disco).
- **Tiempo en un portátil normal sin GPU**: en un procesador sin bf16 (la mayoría de los portátiles) cuenta con unos **40–60 min por canción en modo rápido** y **2–3 h en máxima calidad**. Son estimaciones; lo medido aquí son 82 min en modo máximo con un Xeon de 4 núcleos con bf16.

## Espacio en disco

| Qué | Espacio |
|---|---|
| Python + librerías (Mac o CPU) | ~1,5 GB (~6 GB con GPU NVIDIA/CUDA) |
| Modelos (se descargan una vez) | 3,8 GB |
| Por cada canción de 4 min, mientras se procesa | ~4 GB temporales |
| Por cada canción de 4 min, ya terminada | ~1,5 GB (pistas WAV 24 bits + previews) |

**Recomendado: unos 15 GB libres.** El ZIP se genera al descargarlo y no se guarda. Para liberar espacio, usa el botón **🗑 Borrar del disco** en la página de resultados. Además, las canciones se borran solas a los 7 días (`STEM_KEEP_DAYS`). En FLAC, cada canción ocupa más o menos la mitad.

## Instalación

Necesitas Python 3.10–3.13 y **ffmpeg**.

```bash
cd stem-splitter
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
```

**Con GPU NVIDIA (muy recomendado, unas 10–20 veces más rápido):**
```bash
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu124
pip install "audio-separator[gpu]" fastapi "uvicorn[standard]" python-multipart
```

**Solo CPU (Windows / Linux):**
```bash
pip install -r requirements.txt
```

**Mac (Apple Silicon M1–M4 o Intel):**
```bash
# 1. Homebrew (si no lo tienes): https://brew.sh
brew install python@3.12 ffmpeg
# 2. Entorno y dependencias
cd stem-splitter
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python download_models.py
./run.sh            # y abre http://localhost:8000
```
En los Mac con chip M1–M4, la app usa la GPU de Apple (MPS) automáticamente, con ajustes de memoria conservadores porque la GPU comparte la RAM con el sistema. Las operaciones que MPS no soporta se ejecutan en la CPU (`PYTORCH_ENABLE_MPS_FALLBACK=1`, ya incluido en `run.sh`). El Python que trae macOS es demasiado antiguo: usa el de Homebrew (3.10–3.13).

Descarga los modelos (≈4 GB, solo la primera vez). Si te saltas este paso, se descargan solos al procesar la primera canción.
```bash
python download_models.py
```

Arranca la app:
```bash
./run.sh                 # Linux / Mac
```
En Windows, haz doble clic en `run.bat`, que además abre el navegador. También puedes lanzarlo a mano con `uvicorn app:app --host 0.0.0.0 --port 8000`.
y abre **http://localhost:8000**.

### Instalar todo en un disco duro externo

Funciona igual. Copia la carpeta `stem-splitter` al disco externo y haz **toda la instalación desde allí**: el entorno `.venv`, los modelos (`models/`) y las canciones (`data/`) quedan dentro de esa carpeta. En el disco interno solo quedan Python y ffmpeg (~0,5 GB).

```bash
cd /Volumes/MiDisco/stem-splitter          # Mac  (Windows: cd /d E:\stem-splitter)
python3.12 -m venv --copies .venv          # --copies es necesario en discos exFAT
source .venv/bin/activate                  # Windows: .venv\Scripts\activate
pip install --no-cache-dir -r requirements.txt   # --no-cache-dir: no llena el disco interno
python download_models.py
./run.sh                                    # Windows: run.bat
```

- **Formato del disco:** en Mac va mejor **APFS** o **Mac OS Plus**. **exFAT** también sirve (y es compatible con Windows) si creas el entorno con `--copies`. En Windows, NTFS o exFAT.
- **SSD o USB 3** recomendado. Con un disco duro mecánico funciona, pero cargar los modelos añade alrededor de 1 minuto por canción.
- **No desconectes el disco** mientras se procesa una canción.
- Si cambias la carpeta de sitio o de disco, borra `.venv` y vuelve a crearlo, porque guarda rutas absolutas. Los modelos y las canciones sí se pueden mover sin problema.

## Tiempos aproximados (canción de 4 min)

| Equipo | Máxima calidad | Rápido |
|---|---|---|
| GPU NVIDIA (RTX 3060 o superior) | ~4–8 min | ~1–2 min |
| Apple M1–M4 (MPS) | ~15–30 min | ~5–10 min |
| CPU de 4 núcleos (medido) | ~80–95 min | ~25 min |

La fila de CPU está medida en un servidor de 4 vCPU (Intel Xeon con bf16): 20 s de audio tardan 411–468 s en modo máximo y 122 s en modo rápido. Las filas de GPU y Mac son estimaciones. **Con una GPU NVIDIA la diferencia es enorme.** Sin GPU, el modo **Rápido** es la opción práctica, y puedes dejar varias canciones en cola.

### Optimizaciones de velocidad incluidas
- **Solo se calculan las pistas que se usan**: del modelo de 53 pistas se calculan 9 (13 en modo rápido), y de BS‑Roformer‑SW 3 de 6. El resultado es idéntico y Mega va 3,4 veces más rápido.
- **bf16 automático en CPU** cuando el procesador lo acelera: entre 1,3 y 2 veces más rápido según el modelo, sin diferencia audible (más de 44 dB de SNR frente a fp32). **fp16 en GPU NVIDIA.**
- **Bloques de 5 s en CPU para Mega**: 3 veces más rápido que los 12,8 s nativos, con una pérdida inferior a 1 dB.
- **Modelos en caché entre canciones**, y una carga de Mega en 5 s en lugar de 37 s.
- **Se omite la separación de coros** si la canción no tiene voz.
- **En la web**: previews MP3 de 192k, y las pistas vacías no se descargan hasta que las abres.

### Docker
```bash
docker build -t stem-splitter .
docker run -p 8000:8000 -v $PWD/models:/app/models -v $PWD/data:/app/data stem-splitter
```

## Configuración (variables de entorno)

| Variable | Por defecto | Qué hace |
|---|---|---|
| `STEM_OVERLAP` | 4 con GPU, 2 en CPU | Solapamiento de ventanas de los modelos Roformer/MDX23C. Más alto = menos artefactos y más lento (con 4 tarda el doble que con 2) |
| `STEM_MEGA_CHUNK` | nativo (12,8 s) con GPU, 5 s en CPU | Longitud de bloque del modelo Mega. En CPU, los bloques cortos son ~3 veces más rápidos y casi igual de buenos |
| `STEM_BF16` | `auto` | En CPU usa bf16 si el procesador lo acelera (Intel con AVX512‑BF16/AMX). `0` lo desactiva y `1` lo fuerza |
| `STEM_CACHE_MODELS` | `auto` (con ≥ 12 GB de RAM) | Mantiene los modelos cargados entre canciones. Usa unos 6 GB de RAM y ahorra la recarga |
| `STEM_MULTI_GPU` | `0` (desactivado) | `auto`: con 2 o más GPU NVIDIA (p. ej. Kaggle «T4 x2») usa la segunda a la vez: voz principal/coros y bajo/guitarra/piano mientras Mega corre en la primera, e instrumentos extra mientras se divide la batería. Mismo resultado, bit a bit. `0` lo desactiva |
| `STEM_VOCALS_ENSEMBLE` | `0` | Voz separada con dos modelos gemelos (BS‑Roformer ep_317 y ep_368) y promediada. `auto`: solo si hay segunda GPU (no cuesta tiempo); `1`: siempre (con una GPU tarda más) |
| `STEM_WORKER_TIMEOUT` | `600` | Segundos sin señales tras los que el proceso de la segunda GPU se da por colgado: se detiene y su trabajo se repite en la principal |
| `STEM_PREVIEW_BITRATE` | `192k` | Calidad del MP3 que se escucha en la web |
| `STEM_API_TOKEN` | (vacío) | Si se define, la API exige `Authorization: Bearer <token>`. Úsalo si el separador es accesible desde la red |
| `STEM_CORS_ORIGINS` | orígenes de Tauri y `localhost:1420` | Qué apps web/escritorio pueden llamar a la API. `*` = cualquiera |
| `STEM_OPEN_LIBRETRACKS` | `1` | `0` desactiva que "Enviar a LibreTracks" abra el paquete en el equipo del servidor |
| `STEM_MAX_UPLOAD_MB` | `300` | Tamaño máximo de subida |
| `STEM_KEEP_DAYS` | `7` | Días que se guardan los resultados antes de borrarse |
| `STEM_DATA_DIR`, `STEM_MODEL_DIR` | `./data`, `./models` | Carpetas de trabajos y modelos |
| `HOST`, `PORT` | `0.0.0.0`, `8000` | Dirección de escucha de `run.sh` |

## Límites honestos
- **Percusión**: la pandereta y las congas salen en su propia pista, y el resto (shakers, cencerro, palmas…) en "Otras percusiones". En una mezcla de prueba con pistas conocidas, la pandereta se separó con 4 dB de SDR y el conjunto de la percusión con 6,6 dB. Se oye claramente, pero con algo de sangrado de otros instrumentos. Los shakers muy parecidos a un hi‑hat o a una caja pueden repartirse entre esas pistas.
- **Efectos**: no existe un modelo abierto de "efectos musicales", así que esta pista es lo que queda cuando se resta todo lo reconocido. Contiene los FX, pero también ruido de fondo, reverberación y restos de otros instrumentos. En la prueba recogió el 42 % de los efectos.
- **Batería**: si hay varios toms o varios crash, salen juntos en la misma pista.
- La calidad depende de la entrada. Usa WAV o FLAC antes que MP3 cuando puedas.
- El pipeline está en `separator_pipeline.py`. Para cambiar un modelo, basta con editar las constantes `M_*`.
