# El separador en Modal

[Modal](https://modal.com) pone el separador en una GPU que **solo se paga mientras trabaja** (por segundos), **sin cola, sin pestañas abiertas y con un enlace fijo**: lo pegas una vez en LibreTracks y siempre funciona. Hace lo mismo que el cuaderno completo de Kaggle (`Separador_Voz_IA`): separa en pistas (con la voz de dos modelos promediada), analiza tempo, compás, tono y partes, y crea los anuncios IA de la voz guía.

- **GPU:** A10G por defecto, unas 2–3 veces más rápida que una T4 de Kaggle.
- **Costo:** se descuenta de los créditos de tu cuenta de Modal. Una canción cuesta unos centavos de dólar; un anuncio de voz, menos de un centavo. Revisa tu saldo y pon un **límite de gasto** en *Settings → Billing* de modal.com.
- **Encendido:** la GPU se enciende sola cuando LibreTracks pide algo (la primera vez tarda 1–2 min) y se apaga sola a los 5 minutos sin uso.

## Instalarlo (una vez)

Desde la **Terminal** de tu Mac (Aplicaciones → Utilidades → Terminal):

1. Si es la primera vez que usas `git` en la Mac, macOS ofrecerá instalar las «herramientas de línea de comandos»: acepta y espera a que terminen.
2. Necesitas **Python 3.11 o más nuevo**. Si no lo tienes, el instalador te avisa: descárgalo de https://www.python.org/downloads/ (botón amarillo), instálalo, cierra y vuelve a abrir la Terminal.
3. Copia y pega:

```bash
git clone https://github.com/ByYiye29/separador_secuencias_xyiye.git
```

```bash
cd separador_secuencias_xyiye && bash modal/instalar.sh
```

El instalador:
1. instala la herramienta de Modal;
2. abre el navegador para que inicies sesión en tu cuenta de Modal (solo la primera vez);
3. crea una clave para que solo tu LibreTracks pueda usar tu separador;
4. descarga los modelos (≈7 GB) a tu cuenta de Modal, una sola vez (10–20 min, sin gastar GPU);
5. publica el separador y te muestra **el enlace para LibreTracks**: `https://….modal.run/?token=…`

Pega ese enlace en LibreTracks, en **Separar canción en pistas** o en **Voz guía → Anuncios personalizados → ＋ Crear anuncio personalizado IA**. Es la misma conexión para las dos cosas: basta pegarlo una vez.

## Actualizarlo

Cuando haya cambios en el separador:

```bash
cd separador_secuencias_xyiye && git pull && bash modal/instalar.sh
```

El enlace y la clave no cambian, y no vuelve a descargar los modelos.

## Opciones

- Otra GPU (más rápida, algo más cara por hora pero termina antes): `SEPARADOR_GPU=A100 bash modal/instalar.sh`
- Sin la voz de dos modelos (un poco más rápido): `SEPARADOR_VOZ_DOBLE=0 bash modal/instalar.sh`
- Que se mantenga encendida más tiempo entre canciones: `SEPARADOR_MINUTOS_ENCENDIDA=15 bash modal/instalar.sh`
- Volver a descargar los modelos: `DESCARGAR=1 bash modal/instalar.sh`

## Si algo falla

- **«No responde» la primera vez:** la GPU se está encendiendo; espera 1–2 minutos y pulsa otra vez «Probar conexión».
- **Error de certificados (SSL) al instalar:** abre la carpeta de Python en Aplicaciones y ejecuta «Install Certificates.command».
- **Ver qué pasa en el servidor:** en modal.com → *Apps* → `separador` → *Logs*.
