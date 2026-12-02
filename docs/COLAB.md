# Usarlo gratis en Google Colab (sin instalar nada)

[![Abrir en Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/ByYiye29/separador_secuencias_xyiye/blob/main/colab/Separador_Colab.ipynb)

Google Colab presta una **GPU gratuita**. Con ella el separador trabaja en **máxima calidad** (solapamiento 4, bloques nativos, fp16) y una canción de 4 minutos tarda unos minutos en lugar de horas. En tu ordenador no se instala ni se guarda nada: los modelos (≈4 GB) se descargan en la máquina de Google y desaparecen al cerrar.

## Pasos

1. Abre el enlace de arriba con tu cuenta de Google (desde LibreTracks: **Archivo → Herramientas → Separar canción en pistas → Abrir en Google Colab**).
2. Pulsa **Ctrl+F9** (en Mac, **⌘+F9**), o **Entorno de ejecución → Ejecutar todas**. La GPU T4 ya viene elegida en el cuaderno. La primera vez, si Colab avisa de que el cuaderno no es de Google, pulsa "Ejecutar de todos modos".
3. A los ~5 minutos aparece el recuadro **"✅ Tu separador está listo"**. Pulsa **"📋 Copiar enlace"**.
4. Pega el enlace en la primera casilla de la ventana de LibreTracks: guarda la dirección y la clave y **se conecta solo**. (Ese mismo enlace, abierto en el navegador, muestra la web completa del separador.)
5. **Deja la pestaña de Colab abierta** mientras trabajas.

## Bueno saber

- **El enlace cambia en cada sesión.** Cada vez que ejecutes el cuaderno, copia el enlace nuevo y pégalo en LibreTracks. Si la sesión terminó, LibreTracks lo avisa al abrir la ventana.
- **Límites del plan gratuito:** Colab desconecta tras un rato sin actividad (unos 90 minutos) y las sesiones duran como mucho unas 12 horas. Algunos días puede no haber GPU libre; inténtalo más tarde. Al desconectarse se pierden las canciones procesadas: descárgalas o envíalas a LibreTracks antes.
- **Privacidad:** el token aleatorio impide que otra persona use tu separador aunque conozca la dirección.
- **Alternativa también gratuita:** Kaggle Notebooks ofrece unas 30 h de GPU a la semana (hay que verificar la cuenta con un teléfono para activar internet y la GPU). El mismo cuaderno funciona con pequeños cambios de rutas (`/kaggle/working` en lugar de `/content`).

## Cómo funciona

El cuaderno clona este repositorio, instala las dependencias (PyTorch con CUDA ya viene en Colab), descarga los modelos con `download_models.py` y arranca el servidor con:

| Variable | Valor | Por qué |
|---|---|---|
| `STEM_API_TOKEN` | aleatorio | Solo tú puedes usarlo |
| `STEM_CORS_ORIGINS` | `*` | LibreTracks (y cualquier navegador) puede llamarlo; el token lo protege |
| `STEM_OPEN_LIBRETRACKS` | `0` | En Colab no hay LibreTracks: "Enviar a LibreTracks" descarga el `.ltpkg` |
| `STEM_CACHE_MODELS` | `1` | Los modelos se quedan en memoria: a partir de la segunda canción, más rápido |

Después lo publica con un túnel gratuito de Cloudflare (`cloudflared tunnel --url`), que no necesita cuenta.
