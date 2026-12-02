# Integración con LibreTracks

Hay dos formas de llevar una separación a LibreTracks:

1. **Botón "Enviar a LibreTracks" (ya funciona, sin tocar LibreTracks).** El separador genera un `.ltpkg` y la canción entra en el setlist de la sesión abierta, lista para editar en cualquier vista.
2. **Botón "Separar en pistas" dentro de LibreTracks** (opcional). Usa la API para que todo ocurra sin salir de LibreTracks. Se explica más abajo.

## 1. "Enviar a LibreTracks" con un paquete `.ltpkg`

En el resultado de una separación (y en la lista de trabajos) hay un botón **⇪ Enviar a LibreTracks**:

- **Si el separador corre en el mismo ordenador que LibreTracks**, el servidor crea el `.ltpkg` y lo abre con la app asociada del sistema. LibreTracks lo recibe por su "Abrir con" (`commands/open_with.rs` → `openWithFile.ts` → `importSongPackage`) y **añade la canción al setlist de la sesión abierta**, igual que el menú Archivo → Importar canción.
- **Si el separador está en otro equipo** (o falla la apertura directa), el botón descarga el `.ltpkg` y basta con abrirlo con doble clic.
- **Necesita una sesión abierta en LibreTracks.** Si no hay ninguna, LibreTracks avisa y no importa nada, porque un `.ltpkg` es una canción y necesita un setlist donde entrar.

Qué contiene el paquete (el mismo formato que exporta LibreTracks, `SongPackageManifest` en `crates/libretracks-project/src/package.rs`):

| Campo | Valor |
|---|---|
| `songTitle` | Nombre de la canción |
| `baseBpm` | BPM estimado automáticamente (librosa), para que la rejilla y el metrónomo cuadren. Se puede corregir en LibreTracks. Si no se puede estimar, 120 |
| `baseTimeSignature` | `4/4` |
| `tracks` | Una carpeta por grupo (Voces, Instrumentos, Batería, Percusión, Efectos, Combinadas, Instrumentos individuales) y dentro **una pista de audio por stem**, con su color |
| `clips` | Un clip por pista, de 0 a la duración de la canción, con ganancia 1 |
| `audio/…` | Los WAV/FLAC de las pistas, dentro del paquete (`bundledAudio: true`), así que funciona en cualquier equipo |

Para que el multitrack suene igual que la canción original, las pistas que duplicarían sonido entran **silenciadas**: las combinadas que se solapan con sus partes (por ejemplo, "Batería completa" si también van bombo, caja…) y los instrumentos individuales extra. Las pistas casi vacías no se incluyen, salvo con `include_silent`.

Al importar, LibreTracks reutiliza las pistas que ya existan en la sesión con el mismo nombre y tipo (`SongImportTrackMode::MergeIntoExisting`). Si tu setlist ya tiene una pista "Bajo", el bajo de la nueva canción cae en ella. Por eso conviene separar todas las canciones de un set con el mismo idioma de nombres.

**Comprobado con el código de LibreTracks:** tres paquetes generados por el separador se importaron seguidos con `import_song_package` del crate `libretracks-project` (rama v1.18.1). Quedaron como tres canciones consecutivas del setlist, cada clip con su audio, y la canción resultante pasó `validate_song`.

API: `GET /api/v1/jobs/{id}/libretracks.ltpkg` (descarga) y `POST /api/v1/jobs/{id}/libretracks/open` (abrir en este equipo; solo se acepta desde el propio equipo y se desactiva con `STEM_OPEN_LIBRETRACKS=0`).

## 2. Botón "Separar en pistas" dentro de LibreTracks

> **Ya está hecho** en la rama `xYiye` de LibreTracks: `Herramientas > Separar canción en pistas…`.
> Sigue la opción C de abajo: sube la canción, muestra las etapas y el tiempo restante,
> baja el `.ltpkg` con el comando Rust `separator_download_package` y lo importa con el
> mismo flujo que "Importar canción". Acepta tal cual el enlace que imprime el cuaderno
> de Colab (`https://….trycloudflare.com/?token=…`) y tiene un botón para abrir Colab.
> Código: `apps/desktop/src/features/transport/separator/` y
> `apps/desktop/src-tauri/src/commands/separator.rs`.

### Cómo encajan

```
LibreTracks (Tauri)                         Separador (este repo, http://localhost:8000)
───────────────────                         ────────────────────────────────────────────
1. elige canción  ── POST /api/v1/jobs ───▶ separa (preset "libretracks")
2. muestra progreso ◀── GET /api/v1/jobs/{id} (status, progress 0..1, etapas)
3. lee el manifiesto ◀── GET /api/v1/jobs/{id}/manifest  (nombre + URL de cada pista)
4. descarga cada WAV ◀── GET /api/v1/jobs/{id}/stems/{clave}.wav
5. importa con su pipeline existente (importAudioFilesFromBytes / importAudioFilesFromPaths)
```

El separador corre como servicio aparte (`./run.sh`), en el mismo equipo o en otro con GPU.

## Por qué el preset `libretracks`

| Opción | Valor | Motivo en LibreTracks |
|---|---|---|
| `ascii_names` | `true` | `humanize_track_name` (crates/libretracks-project/src/importer.rs) trocea el nombre en los caracteres no ASCII: "Órgano" acabaría como "Rgano" y "bongós" como "Bong S". |
| `number_prefix` / `song_prefix` | `false` | El nombre del archivo pasa a ser el nombre del track: "Bajo.wav" → track **Bajo**, no "Cancion 03 Bajo". También facilita que las plantillas lo asignen con `matchAliases`. |
| `sample_rate` | `48000` | `plan_sample_rate` prefiere 48 kHz; así no hay conversión al preparar las fuentes. |
| `format` | `wav24` | Lo lee cualquier backend del motor (libsndfile, symphonia). |

Para nombres en inglés ("Kick", "Snare", "Lead Vocal"…), añade `"names": "en"`.

Las pistas que salen casi vacías (por ejemplo, "Metales" en una canción sin metales) no se incluyen en el manifiesto ni en el ZIP. Si las quieres, usa `"include_silent": true`.

## Opción A: todo desde el frontend (lo más rápido de montar)

1. Copia `clients/separator-client.ts` a `packages/shared/src/separator/separatorClient.ts`. No tiene dependencias.
2. Úsalo junto con `importAudioFilesFromBytes`, que ya existe en `packages/shared/src/desktopApi.ts`:

```ts
import { SeparatorClient } from "./separator/separatorClient";
import { importAudioFilesFromBytes } from "../desktopApi";

const sep = new SeparatorClient(localStorage.getItem("separatorUrl") ?? "http://localhost:8000");

export async function separateIntoCurrentSong(file: File, onProgress: (pct: number, label: string) => void) {
  const manifest = await sep.separate(file, {
    preset: "libretracks",
    onProgress: (job) => {
      const stage = job.stages.find((s) => s.status === "running");
      onProgress(Math.round(job.progress * 100), stage?.label ?? job.status);
    },
  });
  const files = [];
  for (const track of manifest.tracks) {
    const buf = await sep.download(track.url);
    files.push({ fileName: track.file, bytes: new Uint8Array(buf) });
  }
  return importAudioFilesFromBytes(files); // -> LibraryImportResult
}
```

Aviso: `importAudioFilesFromBytes` envía los bytes por IPC. Con 15–20 pistas de 4 minutos a 48 kHz y 24 bits son varios cientos de MB. Funciona, pero es lento y gasta mucha memoria. Para canciones largas usa la opción B.

## Opción B: comando Rust (recomendada)

El backend ya usa `reqwest` 0.12 (`apps/desktop/src-tauri/Cargo.toml`). Solo hay que añadir la feature `multipart` para subir el archivo:

```toml
reqwest = { version = "0.12", default-features = false, features = ["rustls-tls", "json", "stream", "multipart"] }
```

El comando sube la canción, espera, descarga los WAV a una carpeta temporal y los entrega a la misma ruta que usa el selector de archivos (`import_audio_files_from_paths`). Es un esquema: no se ha compilado dentro de LibreTracks, así que ajusta los tipos y los imports a tu código.

```rust
#[tauri::command]
pub async fn separate_and_import(
    source_path: String,
    separator_url: String,
    app: tauri::AppHandle,
    state: tauri::State<'_, DesktopState>,
) -> Result<LibraryImportResult, String> {
    let http = reqwest::Client::new();
    let base = separator_url.trim_end_matches('/');

    // 1. Subir con el preset de LibreTracks
    let bytes = tokio::fs::read(&source_path).await.map_err(|e| e.to_string())?;
    let name = std::path::Path::new(&source_path).file_name().unwrap().to_string_lossy().to_string();
    let form = reqwest::multipart::Form::new()
        .part("file", reqwest::multipart::Part::bytes(bytes).file_name(name))
        .text("preset", "libretracks");
    let created: serde_json::Value = http.post(format!("{base}/api/v1/jobs")).multipart(form)
        .send().await.map_err(|e| e.to_string())?.json().await.map_err(|e| e.to_string())?;
    let id = created["id"].as_str().ok_or("respuesta sin id")?.to_string();

    // 2. Esperar (emite el progreso a la UI)
    loop {
        let job: serde_json::Value = http.get(format!("{base}/api/v1/jobs/{id}")).send().await
            .map_err(|e| e.to_string())?.json().await.map_err(|e| e.to_string())?;
        let _ = app.emit("separator-progress", &job);
        match job["status"].as_str() {
            Some("done") => break,
            Some("error") | Some("canceled") => return Err(job["error"].as_str().unwrap_or("error").into()),
            _ => tokio::time::sleep(std::time::Duration::from_secs(2)).await,
        }
    }

    // 3. Descargar las pistas del manifiesto
    let manifest: serde_json::Value = http.get(format!("{base}/api/v1/jobs/{id}/manifest")).send().await
        .map_err(|e| e.to_string())?.json().await.map_err(|e| e.to_string())?;
    let dir = std::env::temp_dir().join(format!("separator-{id}"));
    tokio::fs::create_dir_all(&dir).await.map_err(|e| e.to_string())?;
    let mut files = Vec::new();
    for t in manifest["tracks"].as_array().ok_or("manifiesto sin pistas")? {
        let file = t["file"].as_str().unwrap().to_string();
        let data = http.get(format!("{base}{}", t["url"].as_str().unwrap())).send().await
            .map_err(|e| e.to_string())?.bytes().await.map_err(|e| e.to_string())?;
        let path = dir.join(&file);
        tokio::fs::write(&path, &data).await.map_err(|e| e.to_string())?;
        files.push(AudioFilePathImportPayload { file_name: file, source_path: path.to_string_lossy().into() });
    }

    // 4. Importar con el pipeline existente
    import_audio_files_from_paths(files, state).await
}
```

Desde el frontend:

```ts
const result = await invoke<LibraryImportResult>("separate_and_import", {
  sourcePath, separatorUrl: "http://localhost:8000",
});
```

(Para emitir eventos con `app.emit`, recuerda importar `tauri::Emitter`. Si `import_audio_files_from_paths` se ejecuta en la misma sesión que ya hace `spawn_blocking`, puedes llamarlo tal cual.)

## Opción C: descargar el `.ltpkg` desde LibreTracks (lo más corto)

Si prefieres no importar pista a pista, el comando Rust de la opción B puede limitarse a esperar el trabajo, descargar `GET /api/v1/jobs/{id}/libretracks.ltpkg` a un archivo temporal e importarlo con el mismo flujo que ya usa LibreTracks para los paquetes (`importSongPackageFromPathWithProgress(path, atSeconds)` en el frontend). Así obtienes las carpetas, los colores, las pistas silenciadas y el BPM, todo en una llamada.

## Progreso y cancelación

- `GET /api/v1/jobs/{id}` devuelve `progress` (de 0 a 1), `stages[]` (cada una con `label`, `status` y `progress`) y `queue_position`.
- `POST /api/v1/jobs/{id}/cancel` detiene el trabajo en pocos segundos y borra sus archivos temporales.
- `DELETE /api/v1/jobs/{id}` borra el trabajo y sus pistas cuando ya las has importado.

## Seguridad

- CORS: por defecto se aceptan las peticiones de `tauri://localhost`, `http(s)://tauri.localhost` y `http://localhost:1420` / `http://127.0.0.1:1420` (el `devUrl` de LibreTracks). Para cambiarlo, usa `STEM_CORS_ORIGINS`.
- Si el separador corre en otro equipo de la red, arráncalo con `STEM_API_TOKEN=<secreto>` y pasa `{ token }` al `SeparatorClient`, o la cabecera `Authorization: Bearer <secreto>` en Rust.

## Plantillas de LibreTracks

Con `ascii_names` y sin prefijos, los archivos se llaman siempre igual: `Voz principal.wav`, `Coros.wav`, `Bajo.wav`, `Bombo.wav`, `Caja.wav`, `Hi-hat.wav`, etc. (en inglés: `Lead Vocal.wav`, `Kick.wav`…). Añade esas palabras a los `matchAliases` de los tracks de tu plantilla y cada pista caerá automáticamente en su sitio.
