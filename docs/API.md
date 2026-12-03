# API v1

Base: `http://<servidor>:8000/api/v1`. Con el servidor en marcha, la documentación interactiva está en `/docs` (Swagger) y el esquema en `/openapi.json`. Las rutas antiguas `/api/...` siguen funcionando.

Si el servidor se arrancó con `STEM_API_TOKEN`, todas las peticiones necesitan la cabecera `Authorization: Bearer <token>` o el parámetro `?token=<token>`. El parámetro sirve para `<audio src>` y para los enlaces de descarga.

## Flujo

```bash
# 1. Crear el trabajo
curl -F file=@cancion.mp3 -F preset=libretracks http://localhost:8000/api/v1/jobs
# {"id":"a1b2c3d4e5f6","status":"queued","url":"/api/v1/jobs/a1b2c3d4e5f6"}

# 2. Consultar hasta que status sea "done" (o "error" / "canceled")
curl http://localhost:8000/api/v1/jobs/a1b2c3d4e5f6

# 3. Manifiesto y descargas
curl http://localhost:8000/api/v1/jobs/a1b2c3d4e5f6/manifest
curl -OJ http://localhost:8000/api/v1/jobs/a1b2c3d4e5f6/zip
```

## Endpoints

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/info` | Versión, dispositivo (CPU/GPU), precisión, límites, catálogo de pistas, combinadas, extras, formatos, frecuencias, valores por defecto y presets |
| GET | `/presets` | Solo los presets |
| POST | `/analyses` | Multipart: `file` y `mode` (`max`/`fast`). Analiza qué suena (fragmentos repartidos por la canción, ~1 min de audio con MVSep Mega 53). Devuelve `{id, status, url}` |
| GET | `/analyses/{id}` | `status`, `progress`, `duration` y `groups[]`: cada grupo (voces, batería, percusión, bajo, guitarras, teclados, cuerdas, metales, vientos, otros, efectos, instrumental) con `whole` (la pista del grupo completo, o `null`) e `items[]` (individuales). Cada pista: `key`, `kind` (`stem`/`combined`/`extra`), `label`, `level` (`fuerte`/`medio`/`poco`/`casi nada`), `level_db` y `suggested` |
| POST | `/jobs` | Multipart: `file` **o** `analysis_id` (separa la canción ya subida para el análisis, sin volver a subirla), `preset`, `options` (JSON) y `mode` (atajo). Devuelve `{id, status, url}` |
| GET | `/jobs` | Lista de trabajos, del más reciente al más antiguo. `?status=queued\|running\|done\|error\|canceled`, `?limit=` |
| GET | `/jobs/{id}` | Trabajo completo: `status`, `progress` (0–1), `queue_position`, `stages[]`, `stems[]` con sus URLs, `zip_url` y `manifest_url` |
| POST | `/jobs/{id}/cancel` | Cancela un trabajo en cola (al instante) o en proceso (en pocos segundos) |
| DELETE | `/jobs/{id}` | Borra el trabajo y sus archivos. Devuelve 409 si sigue en proceso |
| GET | `/jobs/{id}/manifest` | Pistas exportadas (sin las vacías, salvo con `include_silent`): `name`, `file`, `url`, `kind`, `group`, `color`, `rms_db` |
| GET | `/jobs/{id}/stems/{clave}.{wav\|flac}` | Descarga una pista con su nombre final |
| GET | `/jobs/{id}/stems/{clave}.mp3` | Vista previa en MP3. Se crea la primera vez que se pide (no al separar); `STEM_PREVIEWS=1` las crea todas al terminar |
| GET | `/jobs/{id}/stems/{clave}.json` | Forma de onda (`{"peaks": [0..1]}`) |
| GET | `/jobs/{id}/zip` | Todas las pistas en un ZIP. Se genera al pedirlo y no ocupa espacio en disco |
| GET | `/jobs/{id}/libretracks.ltpkg` | Paquete de canción de LibreTracks: al abrirlo, la canción entra en el setlist de la sesión abierta (ver [LIBRETRACKS.md](LIBRETRACKS.md)) |
| POST | `/jobs/{id}/libretracks/open` | Crea el `.ltpkg` y lo abre con LibreTracks en este equipo. Solo se acepta desde el propio equipo; si no, devuelve 403 |

## Opciones (`options`, JSON)

| Campo | Valores | Por defecto | Descripción |
|---|---|---|---|
| `mode` | `max`, `fast` | `max` | `max`: modelos especializados, con voz principal y coros por separado. `fast`: una pasada de MVSep Mega 53, con las voces juntas |
| `stems` | lista de claves | `null` (todas las del modo) | Pistas a generar. `[]` = ninguna (útil si solo quieres combinadas) |
| `combined` | `vocals_all`, `drums_all`, `percussion_all`, `keys_all`, `instrumental` | `[]` | Sumas exactas de varias pistas |
| `extras` | bool | `false` | Instrumentos individuales extra (34 del modelo Mega; solo se exportan los que suenan) |
| `extras_list` | lista de claves `x_*` | `null` | Solo esos instrumentos extra (implica `extras`). Mucho más rápido que todos |
| `format` | `wav24`, `wav16`, `wav32f`, `flac` | `wav24` | `wav32f` no ajusta la ganancia; los demás aplican la misma ganancia a todas las pistas si alguna supera 0 dBFS |
| `sample_rate` | `44100`, `48000` | `44100` | El remuestreo usa soxr VHQ |
| `names` | `es`, `en` | `es` | Idioma de los nombres de archivo |
| `ascii_names` | bool | `false` | Quita acentos y símbolos (necesario para LibreTracks) |
| `number_prefix` | bool | `true` | Añade el número de pista: `03 Bajo` |
| `song_prefix` | bool | `true` | Añade el nombre de la canción: `Canción - 03 Bajo` |
| `include_silent` | bool | `false` | Incluye las pistas casi vacías en el ZIP y el manifiesto |
| `title` | texto | nombre del archivo | Nombre de la canción |

Primero se aplica el `preset` y después `options` sobrescribe cada campo que indiques.

**Solo se calcula lo necesario para las pistas pedidas.** Sin voz principal/coros no se ejecuta el modelo karaoke; sin batería por piezas ni «Efectos» no se ejecuta DrumSep y MVSep Mega solo calcula las pistas pedidas; los extras, solo los de `extras_list`. Si se piden piezas de batería o `fx` se hace todo lo de siempre, porque esas pistas son «lo que sobra» al restar las demás. Las pistas calculadas salen idénticas a las de una separación completa.

### Claves de pista

| Grupo | Claves |
|---|---|
| Voces | `lead_vocals`, `backing_vocals` (modo max) · `vocals` (modo fast) |
| Instrumentos | `bass`, `guitar`, `piano`, `synth`, `organ`, `strings`, `brass`, `woodwind` · `guitar_l`, `guitar_r` (guitarras de cada lado, en mono; solo si se piden) |
| Batería | `kick`, `snare`, `toms`, `hihat`, `ride`, `crash` · `overhead_l`, `overhead_r` (platos, un canal en mono; solo si se piden) |
| Percusión | `tambourine`, `congas`, `perc_other` |
| Efectos | `fx` |
| Extras | `x_violin`, `x_trumpet`, `x_acoustic_guitar`, … (lista completa en `/info` → `extras`) |

### Presets

| Clave | Qué hace |
|---|---|
| `recomendado` | Todo con los valores por defecto |
| `libretracks` | 48 kHz, nombres sin acentos ni prefijos |
| `karaoke` | Solo voz principal, coros e instrumental. Se saltan las etapas de instrumentos, así que es mucho más rápido |
| `secuencias` | Voces, bajo, guitarra, teclados, metales, vientos, efectos, batería completa y percusión completa, para tocar en directo |
| `todo` | Todas las pistas, todas las combinadas y los extras |

## Etapas

Solo se ejecutan las etapas que necesitan las pistas pedidas:

| Pides | Etapas (modo max) |
|---|---|
| Solo voces o instrumental | Voces (+ voz principal/coros si pides esas pistas) |
| Cualquier instrumento, batería, percusión o efectos | Voces → (voz principal/coros) → bajo/guitarra/piano → percusión e instrumentos → batería |
| `extras: true` | Además, una etapa con el modelo Mega completo |

## Estados

`queued` → `running` → `done` | `error` | `canceled`. Si el servidor se reinicia, los trabajos que estaban en curso pasan a `error` y hay que volver a subirlos.

## Ejemplo de manifiesto

```json
{
  "id": "75ab8c796d62", "title": "control", "duration_seconds": 20.0,
  "sample_rate": 48000, "format": "wav24", "mode": "fast", "gain_db": -2.03,
  "tracks": [
    {"key": "vocals", "name": "Voces", "kind": "stem", "group": "vocals", "color": "#ff6b9a",
     "file": "Voces.wav", "silent": false, "rms_db": -16.4,
     "url": "/api/v1/jobs/75ab8c796d62/stems/vocals.wav"}
  ],
  "zip_url": "/api/v1/jobs/75ab8c796d62/zip"
}
```

## Cliente TypeScript

`clients/separator-client.ts` (sin dependencias). Lo tienes explicado en [LIBRETRACKS.md](LIBRETRACKS.md).
