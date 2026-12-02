/**
 * Cliente TypeScript del Separador de secuencias (API v1).
 *
 * Sin dependencias: usa fetch/FormData, así que funciona en el navegador, en el
 * webview de Tauri (LibreTracks) y en Node >= 18. Cópialo tal cual a tu proyecto.
 *
 *   const sep = new SeparatorClient("http://localhost:8000");
 *   const { id } = await sep.createJob(file, { preset: "libretracks" });
 *   await sep.waitForJob(id, (j) => console.log(Math.round(j.progress * 100) + "%"));
 *   const manifest = await sep.getManifest(id);
 *   for (const t of manifest.tracks) {
 *     const audio = await sep.download(t.url); // ArrayBuffer -> guárdalo como t.file
 *   }
 */

export type SeparationMode = "max" | "fast";
export type OutputFormat = "wav24" | "wav16" | "wav32f" | "flac";
export type PresetKey = "recomendado" | "libretracks" | "karaoke" | "secuencias" | "todo";
export type JobStatus = "queued" | "running" | "done" | "error" | "canceled";

/** Claves de pista principales (ver GET /api/v1/info -> stems). */
export type StemKey =
  | "vocals" | "lead_vocals" | "backing_vocals"
  | "bass" | "guitar" | "piano" | "synth" | "organ" | "strings" | "brass" | "woodwind"
  | "kick" | "snare" | "toms" | "hihat" | "ride" | "crash"
  | "tambourine" | "congas" | "perc_other" | "fx";

/** Pistas combinadas: suma exacta de varias pistas. */
export type CombinedKey = "vocals_all" | "drums_all" | "percussion_all" | "instrumental";

export interface JobOptions {
  /** "max" = máxima calidad (voz principal y coros separados); "fast" = rápido. */
  mode?: SeparationMode;
  /** Pistas a generar. undefined/null = todas las del modo. */
  stems?: StemKey[] | null;
  combined?: CombinedKey[];
  /** Instrumentos individuales extra (violín, trompeta…). Bastante más lento. */
  extras?: boolean;
  format?: OutputFormat;
  sample_rate?: 44100 | 48000;
  names?: "es" | "en";
  /** Sin acentos ni símbolos. Necesario para LibreTracks (humanize_track_name parte en caracteres no ASCII). */
  ascii_names?: boolean;
  number_prefix?: boolean;
  song_prefix?: boolean;
  include_silent?: boolean;
  title?: string | null;
}

export interface Stage {
  key: string;
  label: string;
  status: "pending" | "running" | "done" | "error";
  progress?: number;
  started_at?: number;
  ended_at?: number;
}

export interface JobTrack {
  key: string;
  kind: "stem" | "combined" | "extra";
  label: string;
  /** Nombre de la pista tal como va en el nombre de archivo (sin número ni canción). */
  name: string;
  hint: string;
  group: string;
  color: string;
  filename: string;
  ext: "wav" | "flac";
  silent: boolean;
  rms_db: number;
  download_url: string;
  preview_url: string;
  peaks_url: string;
}

export interface Job {
  id: string;
  title: string;
  filename: string;
  mode: SeparationMode;
  options: Required<JobOptions>;
  preset: PresetKey | null;
  status: JobStatus;
  /** 0..1 */
  progress: number;
  queue_position: number;
  created_at: number;
  started_at?: number;
  ended_at?: number;
  duration?: number;
  device: string;
  stages: Stage[];
  stems: JobTrack[];
  error: string | null;
  zip_url?: string;
  manifest_url?: string;
  ltpkg_url?: string;
  /** BPM estimado automáticamente (null si no se pudo). */
  bpm?: number | null;
}

export interface ManifestTrack {
  key: string;
  /** Nombre de pista sugerido (coincide con el nombre del archivo sin extensión). */
  name: string;
  label: string;
  kind: "stem" | "combined" | "extra";
  group: string;
  color: string;
  file: string;
  silent: boolean;
  rms_db: number;
  url: string;
}

export interface Manifest {
  id: string;
  title: string;
  source_filename: string;
  duration_seconds: number;
  sample_rate: number;
  format: OutputFormat;
  mode: SeparationMode;
  gain_db: number;
  tracks: ManifestTrack[];
  zip_url: string;
}

export interface ServerInfo {
  name: string;
  version: string;
  device: string;
  precision: string;
  auth_required: boolean;
  /** can_open_here: el servidor puede abrir el .ltpkg con LibreTracks en este equipo. */
  libretracks: { package: boolean; can_open_here: boolean };
  limits: { max_upload_mb: number; keep_days: number };
  modes: { key: SeparationMode; label: string; description: string; stems: StemKey[] }[];
  stems: { key: StemKey; label: string; label_en: string; group: string; color: string; hint: string; modes: SeparationMode[] }[];
  combined: { key: CombinedKey; label: string; label_en: string; color: string; sources: string[] }[];
  extras: { key: string; label: string; label_en: string }[];
  formats: { key: OutputFormat; label: string; ext: string }[];
  sample_rates: number[];
  defaults: Required<JobOptions>;
  presets: { key: PresetKey; label: string; description: string; options: JobOptions }[];
}

export class SeparatorError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

export class SeparatorClient {
  private base: string;
  private token?: string;

  /** @param baseUrl p. ej. "http://localhost:8000" (sin /api/v1) */
  constructor(baseUrl: string, opts: { token?: string } = {}) {
    this.base = baseUrl.replace(/\/+$/, "");
    this.token = opts.token;
  }

  /** URL absoluta (con ?token= si hace falta: útil para <audio src> o enlaces de descarga). */
  url(path: string): string {
    const u = path.startsWith("http") ? path : this.base + (path.startsWith("/api/") ? path : "/api/v1" + path);
    return this.token ? u + (u.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(this.token) : u;
  }

  private async req<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers);
    if (this.token) headers.set("Authorization", "Bearer " + this.token);
    const u = path.startsWith("http") ? path : this.base + (path.startsWith("/api/") ? path : "/api/v1" + path);
    const r = await fetch(u, { ...init, headers });
    if (!r.ok) {
      let msg = `HTTP ${r.status}`;
      try { msg = (await r.json()).detail ?? msg; } catch { /* sin cuerpo JSON */ }
      throw new SeparatorError(msg, r.status);
    }
    return r.json() as Promise<T>;
  }

  info(): Promise<ServerInfo> {
    return this.req("/info");
  }

  /**
   * Sube una canción y crea el trabajo. `preset` se aplica primero y `options`
   * lo sobrescribe campo a campo.
   */
  createJob(file: Blob, opts: { preset?: PresetKey; options?: JobOptions; filename?: string } = {}):
    Promise<{ id: string; status: JobStatus; url: string }> {
    const fd = new FormData();
    const name = opts.filename ?? (file as File).name ?? "cancion.wav";
    fd.append("file", file, name);
    if (opts.preset) fd.append("preset", opts.preset);
    if (opts.options) fd.append("options", JSON.stringify(opts.options));
    return this.req("/jobs", { method: "POST", body: fd });
  }

  getJob(id: string): Promise<Job> {
    return this.req(`/jobs/${id}`);
  }

  listJobs(status?: JobStatus): Promise<Partial<Job>[]> {
    return this.req(`/jobs${status ? `?status=${status}` : ""}`);
  }

  cancelJob(id: string): Promise<{ ok: boolean; status: string }> {
    return this.req(`/jobs/${id}/cancel`, { method: "POST" });
  }

  deleteJob(id: string): Promise<{ ok: boolean }> {
    return this.req(`/jobs/${id}`, { method: "DELETE" });
  }

  getManifest(id: string): Promise<Manifest> {
    return this.req(`/jobs/${id}/manifest`);
  }

  /** Espera a que el trabajo termine. Lanza SeparatorError si acaba en error o cancelado. */
  async waitForJob(id: string, onProgress?: (job: Job) => void,
    opts: { intervalMs?: number; signal?: AbortSignal } = {}): Promise<Job> {
    const every = opts.intervalMs ?? 2000;
    for (;;) {
      if (opts.signal?.aborted) throw new SeparatorError("Espera cancelada", 0);
      const job = await this.getJob(id);
      onProgress?.(job);
      if (job.status === "done") return job;
      if (job.status === "error" || job.status === "canceled") {
        throw new SeparatorError(job.error ?? job.status, 0);
      }
      await new Promise((r) => setTimeout(r, every));
    }
  }

  /** Descarga un archivo (pista o ZIP) como ArrayBuffer. */
  async download(pathOrUrl: string): Promise<ArrayBuffer> {
    const headers = new Headers();
    if (this.token) headers.set("Authorization", "Bearer " + this.token);
    const u = pathOrUrl.startsWith("http") ? pathOrUrl : this.base + pathOrUrl;
    const r = await fetch(u, { headers });
    if (!r.ok) throw new SeparatorError(`HTTP ${r.status}`, r.status);
    return r.arrayBuffer();
  }

  zipUrl(id: string): string {
    return this.url(`/jobs/${id}/zip`);
  }

  /** URL del paquete de canción de LibreTracks (.ltpkg) con todas las pistas dentro. */
  ltpkgUrl(id: string): string {
    return this.url(`/jobs/${id}/libretracks.ltpkg`);
  }

  /** Descarga el .ltpkg (ArrayBuffer): guárdalo como archivo e impórtalo con el flujo de paquetes de LibreTracks. */
  downloadLtpkg(id: string): Promise<ArrayBuffer> {
    return this.download(`/api/v1/jobs/${id}/libretracks.ltpkg`);
  }

  /** "Enviar a LibreTracks" en el mismo equipo: el servidor crea el .ltpkg y lo abre con LibreTracks. */
  openInLibreTracks(id: string): Promise<{ ok: boolean; path: string }> {
    return this.req(`/jobs/${id}/libretracks/open`, { method: "POST" });
  }

  /**
   * Todo en uno: sube, espera y devuelve el manifiesto con las pistas listas.
   * Pensado para un botón "Separar en pistas" dentro de otra app.
   */
  async separate(file: Blob, opts: { preset?: PresetKey; options?: JobOptions; onProgress?: (job: Job) => void; signal?: AbortSignal } = {}):
    Promise<Manifest> {
    const { id } = await this.createJob(file, { preset: opts.preset ?? "libretracks", options: opts.options });
    try {
      await this.waitForJob(id, opts.onProgress, { signal: opts.signal });
    } catch (e) {
      if (opts.signal?.aborted) await this.cancelJob(id).catch(() => undefined);
      throw e;
    }
    return this.getManifest(id);
  }
}
