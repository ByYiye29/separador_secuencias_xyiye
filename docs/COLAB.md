# Usarlo gratis en Google Colab o Kaggle (sin instalar nada)

[![Abrir en Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/ByYiye29/separador_secuencias_xyiye/blob/main/colab/Separador_Colab.ipynb)

Google Colab presta una **GPU gratuita**. Con ella el separador trabaja en **máxima calidad** (solapamiento 4, bloques nativos, fp16) y una canción de 4 minutos tarda unos minutos en lugar de horas. En tu ordenador no se instala ni se guarda nada: los modelos (≈4 GB) se descargan en la máquina de Google y desaparecen al cerrar.

## Pasos en Colab gratis (subir la canción y descargar el paquete)

1. Abre el enlace de arriba con tu cuenta de Google.
2. Pulsa **Ctrl+F9** (en Mac, **⌘+F9**), o **Entorno de ejecución → Ejecutar todas**. La GPU T4 ya viene elegida. La primera vez, si Colab avisa de que el cuaderno no es de Google, pulsa "Ejecutar de todos modos".
3. En el **paso 5** acepta el permiso de **Google Drive**, pulsa **"Elegir archivos"** y elige la canción (o varias). Verás el porcentaje mientras se separa.
4. Al terminar, el **.ltpkg** (audio FLAC sin pérdida) queda en **Google Drive → Mi unidad → Separador de secuencias**. Descárgalo y en LibreTracks usa **Archivo → Importar canción**. (Descargarlo directo desde Colab suele fallar con archivos de cientos de MB; si se corta, la canción ya separada se guarda al volver a pulsar ▶ en el paso 5, sin separarla otra vez.)
5. Para otra canción, pulsa ▶ solo en el paso 5. Deja la pestaña abierta y a la vista mientras se separa.

**Por qué así y no con un enlace:** las normas de Colab gratis restringen "conectarse a proxies remotos" y "usar una interfaz web en lugar del cuaderno", y Google cierra esas sesiones sin avisar. El enlace para que LibreTracks se conecte solo (paso 6) funciona en Kaggle o en Colab con unidades de pago.

## Cuaderno experimental (Kaggle con dos GPU)

[`colab/Separador_Experimental.ipynb`](../colab/Separador_Experimental.ipynb) es igual que el normal, pero en Kaggle con **GPU T4 x2** usa las dos GPU a la vez (más rápido) y separa la voz con dos modelos gemelos promediados (algo más limpia, sin tardar más). Además, en el paso 5 **analiza la canción y te deja elegir las pistas** (cada grupo completo o por piezas: batería con overhead L/R, percusión con pandereta, congas, triángulo…, metales con trompeta, trombón, saxo…, guitarras L/R) y solo separa lo marcado. Si la segunda GPU falla o se cuelga, su trabajo se repite en la primera. Ábrelo en Kaggle con [este enlace](https://kaggle.com/kernels/welcome?src=https://github.com/ByYiye29/separador_secuencias_xyiye/blob/main/colab/Separador_Experimental.ipynb). El cuaderno normal no cambia.

[`colab/Separador_Estructura.ipynb`](../colab/Separador_Estructura.ipynb) es el experimental **más el análisis de la canción** para LibreTracks: el paquete `.ltpkg` llega con las **marcas de tempo** (si la canción se grabó en vivo sin metrónomo, el tempo sigue a la batería compás a compás para que el click vaya junto a ella; si es de estudio a tempo fijo, una sola marca con el BPM exacto), los **cambios de compás** (2/4, 3/4… sueltos), el **tono** con sus modulaciones y las **partes** (intro, verso, coro, puente, solo, final…, numeradas) en su tiempo 1. El click y la voz guía los pone LibreTracks a partir de esas marcas. Usa Beat This! (pulsos y tiempos 1) y All-In-One (partes) y añade ~1 minuto de GPU por canción. Ábrelo en Kaggle con [este enlace](https://kaggle.com/kernels/welcome?src=https://github.com/ByYiye29/separador_secuencias_xyiye/blob/main/colab/Separador_Estructura.ipynb). Por API: opción `structure: true` (o `STEM_STRUCTURE=1` en el servidor) y `GET /api/v1/jobs/{id}/structure`.

[`colab/Separador_Voz_IA.ipynb`](../colab/Separador_Voz_IA.ipynb) es el de Estructura **más los anuncios IA de la voz guía**: en LibreTracks, *Voz guía → Anuncios personalizados → ＋ Crear anuncio personalizado IA*, escribes la instrucción y el separador la crea con **la misma voz, tono y volumen** que las guías de fábrica, con la receta de LibreTracks (`scripts/voice-guide`): F5-TTS clona la voz a partir de varias guías del paquete (`voice_ref/`; en español el ajuste F5-Spanish), se hacen 4 tomas, Whisper se queda con la que dice exactamente el texto y se lleva a 44,1 kHz, 16 bits, estéreo y a la sonoridad mediana de las guías del idioma (−14,9 LUFS en español, −18,7 en inglés). LibreTracks la guarda como `ia_<texto>.wav` en la carpeta de anuncios personalizados y la ofrece en el menú «Guías personalizadas IA». F5-TTS va en su propio entorno (`f5env`, que ve el PyTorch de la máquina) para no tocar las dependencias del separador. Ábrelo en Kaggle con [este enlace](https://kaggle.com/kernels/welcome?src=https://github.com/ByYiye29/separador_secuencias_xyiye/blob/main/colab/Separador_Voz_IA.ipynb). Por API: `POST /api/v1/voice-cues` (texto e idioma), `GET /api/v1/voice-cues/{id}` y `…/audio.wav`; el servidor necesita `STEM_VOICE_CUES=1` y `STEM_VOICE_PYTHON` (el Python con F5-TTS). Ojo: el modelo base de F5-TTS es de uso no comercial.

## Bueno saber

- **El enlace cambia en cada sesión.** Cada vez que ejecutes el cuaderno, copia el enlace nuevo y pégalo en LibreTracks. Si la sesión terminó, LibreTracks lo avisa al abrir la ventana.
- **Límites del plan gratuito:** Colab desconecta tras un rato sin actividad (unos 90 minutos) y las sesiones duran como mucho unas 12 horas. Algunos días puede no haber GPU libre; inténtalo más tarde. Al desconectarse se pierden las canciones procesadas: descárgalas o envíalas a LibreTracks antes.
- **Privacidad:** el token aleatorio impide que otra persona use tu separador aunque conozca la dirección.

## Si Colab dice "No hay ningún backend con GPU disponible": Kaggle

Google reparte sus GPU gratis según la demanda. Si no hay, pulsa **Cancelar** y usa **Kaggle**, también gratis (≈30 h de GPU a la semana) y con el **mismo cuaderno**: detecta dónde se ejecuta y se adapta solo.

1. **Solo la primera vez:** crea una cuenta en kaggle.com y verifica tu teléfono (foto de perfil → *Settings → Phone verification*). Sin eso Kaggle no deja usar GPU ni internet.
2. Abre [el cuaderno en Kaggle](https://kaggle.com/kernels/welcome?src=https://github.com/ByYiye29/separador_secuencias_xyiye/blob/main/colab/Separador_Colab.ipynb).
3. Menú **Settings**: **Accelerator → GPU T4 x2** (no P100) y **Turn on internet**.
4. **Run → Run all**. Al final sale el mismo botón **"📋 Copiar enlace"**; pégalo en LibreTracks.
5. Deja la pestaña abierta mientras separas y, al terminar, apaga la sesión (⏻) para no gastar horas.

Si falta algo, el paso 1 del cuaderno lo dice y se detiene: sin internet, sin GPU o con una P100 que no funcione.

Otras opciones: probar Colab más tarde, o **Conectar** sin GPU en Colab (funciona, pero una canción en "Máxima calidad" puede tardar más de una hora; elige "Rápido").

## Volver a empezar

Ejecuta siempre **todo** el cuaderno, nunca un paso suelto: el paso 2 descarga la última versión del separador y el 4 apaga el servidor anterior.

- **Colab:** *Entorno de ejecución → Desconectar y eliminar entorno de ejecución*, y luego **Ctrl+F9**.
- **Kaggle:** botón de apagar (⏻) y luego **Run → Run all**.

## Cómo funciona

El cuaderno clona este repositorio, instala las dependencias (PyTorch con CUDA ya viene en Colab), descarga los modelos con `download_models.py` y arranca el servidor con:

| Variable | Valor | Por qué |
|---|---|---|
| `STEM_API_TOKEN` | aleatorio | Solo tú puedes usarlo |
| `STEM_CORS_ORIGINS` | `*` | LibreTracks (y cualquier navegador) puede llamarlo; el token lo protege |
| `STEM_OPEN_LIBRETRACKS` | `0` | En Colab no hay LibreTracks: "Enviar a LibreTracks" descarga el `.ltpkg` |
| `STEM_CACHE_MODELS` | `0` | Un modelo cada vez en la GPU: todos juntos no caben en los 15 GB de la T4 (cargar cada uno tarda segundos) |
| `STEM_MULTI_GPU` | `0` (desactivado) | Con `auto`, en Kaggle («GPU T4 x2») usaría las dos GPU a la vez: algunas etapas van en la segunda mientras la primera hace otras. Mismo resultado, menos tiempo |
| `PYTORCH_CUDA_ALLOC_CONF` | `expandable_segments:True` | Menos memoria de vídeo desperdiciada por fragmentación |

Después lo publica con un túnel gratuito que no necesita cuenta: primero Cloudflare (`cloudflared tunnel --url`), con reintentos si responde 429 (pasa a menudo por las IP compartidas de Colab); si no, localhost.run y, por último, Pinggy (sesiones de 60 min), los dos por SSH.
