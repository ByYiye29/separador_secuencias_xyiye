# El separador en Modal

[Modal](https://modal.com) pone el separador en una GPU que **solo se paga mientras trabaja** (por segundos), **sin cola, sin pestañas abiertas y con un enlace fijo**: lo pegas una vez en LibreTracks y siempre funciona. Hace lo mismo que el cuaderno completo de Kaggle (`Separador_Voz_IA`): separa en pistas (con la voz de dos modelos promediada), analiza tempo, compás, tono y partes, y crea los anuncios IA de la voz guía. Además descarga de YouTube para LibreTracks en el móvil (audio o video), donde yt-dlp no puede correr.

- **GPU:** H100 por defecto (la más rápida que vale la pena para esto, unas 6–8 veces una T4 de Kaggle) con 8 núcleos y 32 GB de memoria, y todos los modelos cargados a la vez.
- **Calidad «ultra»** (más que el cuaderno de Kaggle): la voz se separa con 4 modelos y se promedian (los dos BS-Roformer de siempre, más BS-Roformer Resurrection y Mel-Roformer Big Beta 6X), voz principal y coros con 3 modelos karaoke, y las ventanas se solapan el doble. Cada modelo se equivoca en sitios distintos, así que el promedio quita ruidos y restos de una pista en otra (voz que queda en los instrumentos, instrumentos que se cuelan en la voz). Además, contra el «bleed»: el instrumental pasa por un modelo que le quita la voz que quedó (Bleed Suppressor) antes de separar los instrumentos; bajo, guitarra y piano salen de dos modelos promediados (BS-Roformer-SW y MVSep Mega); y en los silencios de cada pista se quita el resto de otros instrumentos (muy por debajo de su nivel: lo que suena no se toca). Todo lo quitado va a «Efectos y ambiente», así que las pistas siguen sumando la canción exacta. Si la grabación trae el **click de los músicos metido** (un cover, un video en vivo), el separador lo detecta solo (un tono puro en casi todos los pulsos, aunque esté paneado o con reverb), lo saca de la mezcla antes de separar y de cada pista donde aún se note, y lo entrega en su propia pista «Click grabado» (carpeta «Click y guía», silenciada). Si no hay click, no aparece. Añade unos 2–3 minutos por canción. Para volver a la calidad del cuaderno: `SEPARADOR_CALIDAD=max bash modal/instalar.sh`.
- **Costo:** se descuenta de los créditos de tu cuenta de Modal: unos 0,30–0,45 USD por canción con la calidad «ultra» (paga solo los minutos que trabaja); un anuncio de voz, un par de centavos. Revisa tu saldo y pon un **límite de gasto** en *Settings → Billing* de modal.com.
- **Encendido:** la GPU se enciende sola cuando LibreTracks pide algo (la primera vez tarda 1–2 min) y al terminar de descargar la canción o el anuncio LibreTracks pregunta «¿Apagarlo?» (Apagar / Mantener encendido 15 min). Junto al enlace hay botones Encender y Apagar. Si nadie la apaga, se apaga sola a los 2 minutos sin uso.

## Instalarlo (una vez)

Desde la **Terminal** de tu Mac (Aplicaciones → Utilidades → Terminal):

1. Si es la primera vez que usas `git` en la Mac, macOS ofrecerá instalar las «herramientas de línea de comandos»: acepta y espera a que terminen.
2. No hace falta instalar Python: el instalador usa [uv](https://docs.astral.sh/uv/), que descarga sola la versión que necesita.
3. Copia y pega:

```bash
git clone https://github.com/ByYiye29/separador_secuencias_xyiye.git
```

```bash
cd separador_secuencias_xyiye && bash modal/instalar.sh
```

El instalador:
1. instala uv y la herramienta de Modal;
2. abre el navegador para que inicies sesión en tu cuenta de Modal (solo la primera vez);
3. crea tu clave (y conserva la de la primera instalación);
4. descarga los modelos (≈7 GB) a tu cuenta de Modal, una sola vez (10–20 min, sin gastar GPU);
5. publica el separador y te muestra **tu clave**.

LibreTracks ya trae la dirección del separador: escribe tu clave una vez en **Separar canción en pistas → Clave** (sirve también para los anuncios IA de la voz guía).

## Claves: una por persona

Cada persona que use tu separador (tú en cada dispositivo, tus amigos) escribe **una clave** una sola vez en LibreTracks; la dirección ya viene puesta en la app. Las claves se guardan solo en tu computadora (`~/.separador_modal_claves`) y en tu cuenta de Modal.

```bash
cd ~/separador_secuencias_xyiye && bash modal/claves.sh nueva "Ana"
```
crea la clave de Ana (algo como `cedro-gozo-luz-41`): díselas y que la escriba en **Separar canción en pistas → Clave**.

```bash
cd ~/separador_secuencias_xyiye && bash modal/claves.sh
```
muestra todas las claves, y `bash modal/claves.sh quitar "Ana"` le quita el acceso sin tocar las demás.

Seguridad: sin una clave válida el separador no hace nada; si alguien sin clave enciende la máquina, se apaga enseguida, y quien prueba claves al azar queda bloqueado. Pon además un límite de gasto en Modal.

## Actualizarlo

Cuando haya cambios en el separador:

```bash
cd separador_secuencias_xyiye && git pull && bash modal/instalar.sh
```

El enlace y la clave no cambian. Si la actualización trae modelos nuevos (como la calidad «ultra»), descarga solo esos (unos minutos, sin gastar GPU).

## Opciones

- Otra GPU: `SEPARADOR_GPU=A10G bash modal/instalar.sh` (más barata por hora, unas 3 veces más lenta) o `SEPARADOR_GPU=B200 bash modal/instalar.sh` (más nueva; aquí apenas gana y cuesta más)
- Sin la voz de dos modelos (un poco más rápido): `SEPARADOR_VOZ_DOBLE=0 bash modal/instalar.sh`
- Que espere más antes de apagarse sola (si LibreTracks no la apagó): `SEPARADOR_MINUTOS_ENCENDIDA=10 bash modal/instalar.sh`
- Volver a descargar los modelos: `DESCARGAR=1 bash modal/instalar.sh`

## Si algo falla

- **«No responde» la primera vez:** la GPU se está encendiendo; espera 1–2 minutos y pulsa otra vez «Probar conexión».
- **Ver qué pasa en el servidor:** en modal.com → *Apps* → `separador` → *Logs*.
