"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const fmt = (s) => {
  if (!isFinite(s) || s < 0) s = 0;
  const m = Math.floor(s / 60), sec = Math.floor(s % 60);
  return `${m}:${sec.toString().padStart(2, "0")}`;
};
const fmtDur = (s) => (s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`
  : s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);
const fmtDate = (t) => new Date(t * 1000).toLocaleString("es", { dateStyle: "short", timeStyle: "short" });
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* ------------------------------------------------------------------ */
/* API (con token opcional)                                            */
/* ------------------------------------------------------------------ */
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
  del(k) { try { localStorage.removeItem(k); } catch {} },
};
const token = () => store.get("apiToken", "");
const withToken = (url) => (token() ? url + (url.includes("?") ? "&" : "?") + "token=" + encodeURIComponent(token()) : url);
async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (token()) headers.Authorization = "Bearer " + token();
  const r = await fetch("/api/v1" + path, { ...opts, headers });
  let data = null;
  try { data = await r.json(); } catch {}
  if (!r.ok) throw new Error((data && data.detail) || `Error ${r.status}`);
  return data;
}

let INFO = null;
const STATUS = {
  queued: ["En cola", "st-queued"], running: ["Procesando", "st-running"], done: ["Terminado", "st-done"],
  error: ["Error", "st-error"], canceled: ["Cancelado", "st-canceled"],
};

/* ------------------------------------------------------------------ */
/* Navegación                                                          */
/* ------------------------------------------------------------------ */
let currentView = null;
let pollTimer = null;
function route() {
  // compatibilidad con enlaces antiguos /?job=<id>
  const legacy = new URLSearchParams(location.search).get("job");
  if (legacy) { history.replaceState(null, "", "/#/trabajo/" + legacy); }
  const h = location.hash.replace(/^#\/?/, "") || "nuevo";
  const [view, arg] = h.split("/");
  clearTimeout(pollTimer);
  if (currentView === "trabajo" && view !== "trabajo") teardownPlayer();
  currentView = view;
  for (const v of $$(".view")) v.classList.toggle("hidden", v.id !== "view-" + view);
  for (const a of $$("[data-nav]")) a.classList.toggle("active", a.dataset.nav === view || (view === "trabajo" && a.dataset.nav === "trabajos"));
  if (view === "trabajos") loadJobs();
  else if (view === "trabajo" && arg) openJob(arg);
  else if (view === "ajustes") renderSettings();
  else if (view === "api") renderApi();
  else if (!$("#view-" + view)) location.hash = "#/nuevo";
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);

/* ------------------------------------------------------------------ */
/* Estado del servidor                                                 */
/* ------------------------------------------------------------------ */
async function loadInfo() {
  try {
    INFO = await api("/info");
    const pill = $("#serverPill");
    pill.textContent = `${INFO.device} · ${INFO.precision}`;
    pill.className = "server-pill ok";
    pill.title = `Versión ${INFO.version}`;
  } catch (e) {
    const pill = $("#serverPill");
    pill.textContent = e.message.includes("token") ? "falta el token (Ajustes)" : "sin conexión";
    pill.className = "server-pill bad";
    throw e;
  }
}

async function refreshActiveCount() {
  try {
    const jobs = await api("/jobs?limit=50");
    const n = jobs.filter((j) => j.status === "queued" || j.status === "running").length;
    const b = $("#activeCount");
    b.textContent = n;
    b.classList.toggle("hidden", !n);
  } catch {}
}
setInterval(refreshActiveCount, 10000);

/* ------------------------------------------------------------------ */
/* NUEVA SEPARACIÓN                                                    */
/* ------------------------------------------------------------------ */
let form = null;        // opciones actuales
let activePreset = null;
let chosenFile = null;

function factoryDefaults() { return JSON.parse(JSON.stringify(INFO.defaults)); }
function savedDefaults() { return store.get("defaultOptions", null); }

function allStemsFor(mode) { return INFO.modes.find((m) => m.key === mode).stems; }

function applyOptions(o) {
  form = { ...factoryDefaults(), ...o };
  if (!form.stems) form.stems = [...allStemsFor(form.mode)];
  renderForm();
}

function applyPreset(key) {
  const p = INFO.presets.find((x) => x.key === key);
  activePreset = key;
  const base = { ...factoryDefaults(), ...p.options };
  if (form && form.title) base.title = form.title;
  applyOptions(base);
}

function markCustom() {
  activePreset = null;
  renderPresetChips();
}

function renderPresetChips() {
  const box = $("#presetChips");
  box.innerHTML = "";
  for (const p of INFO.presets) {
    const b = document.createElement("button");
    b.className = "chip" + (activePreset === p.key ? " on" : "");
    b.textContent = p.label;
    b.onclick = () => applyPreset(p.key);
    box.appendChild(b);
  }
  const c = document.createElement("span");
  c.className = "chip ghost-chip" + (activePreset ? "" : " on");
  c.textContent = "Personalizado";
  box.appendChild(c);
  const p = INFO.presets.find((x) => x.key === activePreset);
  $("#presetDesc").textContent = p ? p.description : "Opciones a tu medida.";
}

function renderModes() {
  const box = $("#modeCards");
  box.innerHTML = "";
  for (const m of INFO.modes) {
    const l = document.createElement("label");
    l.className = "mode" + (form.mode === m.key ? " on" : "");
    l.innerHTML = `<input type="radio" name="mode" value="${m.key}" ${form.mode === m.key ? "checked" : ""}>
      <div><strong>${esc(m.label)}</strong><span class="muted small">${esc(m.description)}</span></div>`;
    l.querySelector("input").onchange = () => {
      const prevAll = form.stems.length === allStemsFor(form.mode).length;
      form.mode = m.key;
      // traduce las voces al cambiar de modo
      let st = new Set(form.stems);
      if (m.key === "fast" && (st.has("lead_vocals") || st.has("backing_vocals"))) { st.delete("lead_vocals"); st.delete("backing_vocals"); st.add("vocals"); }
      if (m.key === "max" && st.has("vocals")) { st.delete("vocals"); st.add("lead_vocals"); st.add("backing_vocals"); }
      form.stems = prevAll ? [...allStemsFor(m.key)] : allStemsFor(m.key).filter((k) => st.has(k));
      markCustom();
      renderForm();
    };
    box.appendChild(l);
  }
}

function renderStems() {
  const box = $("#stemGroups");
  box.innerHTML = "";
  const avail = new Set(allStemsFor(form.mode));
  const sel = new Set(form.stems);
  for (const g of INFO.groups.filter((g) => !["combined", "extras"].includes(g.key))) {
    const stems = INFO.stems.filter((s) => s.group === g.key && avail.has(s.key));
    if (!stems.length) continue;
    const sec = document.createElement("div");
    sec.className = "stem-group";
    const allOn = stems.every((s) => sel.has(s.key));
    sec.innerHTML = `<div class="sg-head"><h3>${esc(g.label)}</h3><button class="ghost xs">${allOn ? "Quitar todas" : "Marcar todas"}</button></div><div class="checks"></div>`;
    sec.querySelector("button").onclick = () => {
      const s2 = new Set(form.stems);
      for (const s of stems) allOn ? s2.delete(s.key) : s2.add(s.key);
      form.stems = allStemsFor(form.mode).filter((k) => s2.has(k));
      markCustom(); renderForm();
    };
    const checks = sec.querySelector(".checks");
    for (const s of stems) checks.appendChild(checkItem(s, sel.has(s.key), (on) => {
      const s2 = new Set(form.stems);
      on ? s2.add(s.key) : s2.delete(s.key);
      form.stems = allStemsFor(form.mode).filter((k) => s2.has(k));
      markCustom(); renderForm();
    }));
    box.appendChild(sec);
  }
  const cbox = $("#combinedChecks");
  cbox.innerHTML = "";
  const csel = new Set(form.combined);
  for (const c of INFO.combined) cbox.appendChild(checkItem(c, csel.has(c.key), (on) => {
    const s2 = new Set(form.combined);
    on ? s2.add(c.key) : s2.delete(c.key);
    form.combined = INFO.combined.map((x) => x.key).filter((k) => s2.has(k));
    markCustom(); renderForm();
  }));
  $("#optExtras").checked = !!form.extras;
}

function checkItem(s, on, cb) {
  const l = document.createElement("label");
  l.className = "check" + (on ? " on" : "");
  l.innerHTML = `<input type="checkbox" ${on ? "checked" : ""}><span class="dot" style="background:${s.color || "#868e96"}"></span><span>${esc(s.label)}${s.hint ? `<span class="muted xsmall"> · ${esc(s.hint)}</span>` : ""}</span>`;
  l.querySelector("input").onchange = (e) => cb(e.target.checked);
  return l;
}

function renderExport() {
  const sel = $("#optFormat");
  sel.innerHTML = INFO.formats.map((f) => `<option value="${f.key}" ${f.key === form.format ? "selected" : ""}>${esc(f.label)}</option>`).join("");
  const rate = $("#optRate");
  rate.innerHTML = INFO.sample_rates.map((r) => `<button data-v="${r}" class="${r === form.sample_rate ? "on" : ""}">${(r / 1000).toLocaleString("es")} kHz</button>`).join("");
  for (const b of $$("button", rate)) b.onclick = () => { form.sample_rate = +b.dataset.v; markCustom(); renderForm(); };
  for (const b of $$("#optNames button")) {
    b.classList.toggle("on", b.dataset.v === form.names);
    b.onclick = () => { form.names = b.dataset.v; markCustom(); renderForm(); };
  }
  $("#optAscii").checked = form.ascii_names;
  $("#optNumber").checked = form.number_prefix;
  $("#optSong").checked = form.song_prefix;
  $("#optSilent").checked = form.include_silent;
  if (document.activeElement !== $("#optTitle")) $("#optTitle").value = form.title || "";
  // ejemplo de nombre de archivo
  const ext = INFO.formats.find((f) => f.key === form.format).ext;
  const first = INFO.stems.find((s) => form.stems.includes(s.key)) || INFO.stems.find((s) => s.key === "bass");
  let name = form.names === "en" ? first.label_en : first.label;
  let song = form.title || (chosenFile ? chosenFile.name.replace(/\.[^.]+$/, "") : "Canción");
  if (form.ascii_names) { name = asciiName(name); song = asciiName(song); }
  let f = (form.number_prefix ? "01 " : "") + name;
  if (form.song_prefix) f = `${song} - ${f}`;
  $("#nameExample").textContent = `${f}.${ext}`;
}

function asciiName(s) {
  return s.normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/[^A-Za-z0-9 ()&+-]+/g, " ").replace(/\s+/g, " ").trim();
}

function planFor(o) {
  const vocal = new Set(["vocals", "lead_vocals", "backing_vocals"]);
  const st = new Set(o.stems);
  const split = o.mode === "max" && (st.has("lead_vocals") || st.has("backing_vocals"));
  const full = [...st].some((k) => !vocal.has(k)) || o.combined.some((c) => !["vocals_all", "instrumental"].includes(c));
  const stages = [];
  if (o.mode === "fast") stages.push(full ? "Mega 53 (todo)" : "Mega 53 (voces)");
  else {
    stages.push("Voces");
    if (split) stages.push("Voz principal / coros");
    if (full) stages.push("Bajo, guitarra, piano", "Percusión e instrumentos");
  }
  if (full) stages.push("Batería pieza a pieza");
  if (o.extras) stages.push("Instrumentos extra");
  stages.push("Exportar");
  return stages;
}

function renderSummary() {
  $("#planSummary").innerHTML = planFor(form).map((s) => `<span class="plan-step">${esc(s)}</span>`).join('<span class="arrow">→</span>');
  const n = form.stems.length + form.combined.length;
  $("#trackSummary").textContent = `${n} pista${n === 1 ? "" : "s"}${form.extras ? " + instrumentos extra" : ""} · ${INFO.formats.find((f) => f.key === form.format).label} · ${(form.sample_rate / 1000).toLocaleString("es")} kHz`;
  $("#startBtn").disabled = !chosenFile || (!n && !form.extras);
}

function renderForm() {
  renderPresetChips();
  renderModes();
  renderStems();
  renderExport();
  renderSummary();
}

function bindFormEvents() {
  const drop = $("#drop"), fileInput = $("#fileInput");
  const pick = (f) => {
    if (!f) return;
    chosenFile = f;
    $("#fileName").textContent = `${f.name} · ${(f.size / 1048576).toFixed(1)} MB`;
    renderExport(); renderSummary();
  };
  fileInput.addEventListener("change", () => pick(fileInput.files[0]));
  ["dragenter", "dragover"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (ev) => pick(ev.dataTransfer.files[0]));

  $("#optTitle").addEventListener("input", (e) => { form.title = e.target.value.trim() || null; renderExport(); });
  $("#optFormat").addEventListener("change", (e) => { form.format = e.target.value; markCustom(); renderForm(); });
  const tog = (id, key) => $(id).addEventListener("change", (e) => { form[key] = e.target.checked; markCustom(); renderForm(); });
  tog("#optExtras", "extras"); tog("#optAscii", "ascii_names"); tog("#optNumber", "number_prefix");
  tog("#optSong", "song_prefix"); tog("#optSilent", "include_silent");
  for (const b of $$("[data-sel]")) b.onclick = () => {
    form.stems = b.dataset.sel === "all" ? [...allStemsFor(form.mode)] : [];
    if (b.dataset.sel === "none") form.combined = [];
    markCustom(); renderForm();
  };
  $("#saveDefaultsBtn").onclick = () => {
    const o = { ...form, title: null };
    store.set("defaultOptions", { options: o, preset: activePreset });
    toast("Opciones guardadas como predeterminadas");
  };
  $("#startBtn").onclick = startJob;
}

function startJob() {
  if (!chosenFile) return;
  const fd = new FormData();
  fd.append("file", chosenFile);
  fd.append("options", JSON.stringify(form));
  if (activePreset) fd.append("preset", activePreset);
  const bar = $("#uploadBar"), fill = $("#uploadFill"), err = $("#uploadErr");
  $("#startBtn").disabled = true;
  err.classList.add("hidden");
  bar.classList.remove("hidden");
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/v1/jobs");
  if (token()) xhr.setRequestHeader("Authorization", "Bearer " + token());
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) fill.style.width = (e.loaded / e.total) * 100 + "%"; };
  xhr.onload = () => {
    bar.classList.add("hidden");
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch {}
    if (xhr.status >= 200 && xhr.status < 300 && data.id) {
      chosenFile = null;
      $("#fileName").textContent = "";
      $("#fileInput").value = "";
      refreshActiveCount();
      location.hash = "#/trabajo/" + data.id;
    } else {
      err.textContent = data.detail || `Error al subir (${xhr.status})`;
      err.classList.remove("hidden");
      renderSummary();
    }
  };
  xhr.onerror = () => {
    bar.classList.add("hidden");
    err.textContent = "No se pudo conectar con el servidor.";
    err.classList.remove("hidden");
    renderSummary();
  };
  xhr.send(fd);
}

/* ------------------------------------------------------------------ */
/* TRABAJOS                                                            */
/* ------------------------------------------------------------------ */
let jobFilter = "";
async function loadJobs() {
  clearTimeout(pollTimer);
  let jobs = [];
  try { jobs = await api("/jobs"); } catch (e) { $("#jobList").innerHTML = `<div class="error">${esc(e.message)}</div>`; return; }
  const list = $("#jobList");
  const shown = jobs.filter((j) => !jobFilter || (jobFilter === "active" ? ["queued", "running"].includes(j.status) : j.status === jobFilter
    || (jobFilter === "error" && j.status === "canceled")));
  $("#jobEmpty").classList.toggle("hidden", jobs.length > 0);
  list.innerHTML = shown.map((j) => {
    const [label, cls] = STATUS[j.status] || [j.status, ""];
    const active = j.status === "queued" || j.status === "running";
    const pct = Math.round((j.progress || 0) * 100);
    const preset = j.preset ? (INFO.presets.find((p) => p.key === j.preset) || {}).label || j.preset : "Personalizado";
    return `<div class="job" data-id="${j.id}">
      <div class="job-main">
        <a class="job-title" href="#/trabajo/${j.id}">${esc(j.title || j.filename)}</a>
        <div class="muted small">${fmtDate(j.created_at)} · ${j.mode === "fast" ? "Rápido" : "Máxima calidad"} · ${esc(preset)}${j.duration ? " · " + fmt(j.duration) : ""}${j.status === "done" ? ` · ${j.tracks} pistas` : ""}</div>
        ${active ? `<div class="bar thin"><div class="bar-fill" style="width:${Math.max(3, pct)}%"></div></div>` : ""}
        ${j.error && j.status !== "canceled" ? `<div class="muted small err-text">${esc(j.error)}</div>` : ""}
      </div>
      <span class="status ${cls}">${label}${j.status === "running" ? ` ${pct}%` : j.status === "queued" && j.queue_position ? ` (${j.queue_position}º)` : ""}</span>
      <div class="job-actions">
        <a class="btn sm" href="#/trabajo/${j.id}">Abrir</a>
        ${j.status === "done" ? `<a class="btn sm" href="${withToken(`/api/v1/jobs/${j.id}/zip`)}">ZIP</a><button class="sm lt-btn" data-act="lt" title="Enviar a LibreTracks">⇪ LibreTracks</button>` : ""}
        ${active ? `<button class="sm ghost danger" data-act="cancel">Cancelar</button>` : `<button class="sm ghost" data-act="delete" title="Borrar">🗑</button>`}
      </div>
    </div>`;
  }).join("") || (jobs.length ? '<p class="muted">Ningún trabajo con este filtro.</p>' : "");
  for (const b of $$("[data-act]", list)) b.onclick = async () => {
    const id = b.closest(".job").dataset.id;
    if (b.dataset.act === "lt") { sendToLibreTracks({ id }, b); return; }
    try {
      if (b.dataset.act === "cancel") await api(`/jobs/${id}/cancel`, { method: "POST" });
      else if (confirm("¿Borrar este trabajo y sus pistas del disco?")) await api(`/jobs/${id}`, { method: "DELETE" });
    } catch (e) { alert(e.message); }
    loadJobs();
  };
  if (jobs.some((j) => ["queued", "running"].includes(j.status)) && currentView === "trabajos") pollTimer = setTimeout(loadJobs, 3000);
}
for (const b of $$("#jobFilter button")) b.onclick = () => {
  jobFilter = b.dataset.v;
  for (const x of $$("#jobFilter button")) x.classList.toggle("on", x === b);
  loadJobs();
};

/* ------------------------------------------------------------------ */
/* TRABAJO: progreso                                                   */
/* ------------------------------------------------------------------ */
let openJobId = null;
async function openJob(id) {
  clearTimeout(pollTimer);
  if (openJobId !== id) teardownPlayer();
  openJobId = id;
  let job;
  try { job = await api(`/jobs/${id}`); } catch (e) {
    $("#progressBox").classList.remove("hidden");
    $("#mixerBox").classList.add("hidden");
    $("#progTitle").textContent = "No se encontró el trabajo";
    $("#progSub").textContent = e.message;
    $("#stageList").innerHTML = "";
    return;
  }
  if (currentView !== "trabajo" || openJobId !== id) return;
  if (job.status === "done") {
    $("#progressBox").classList.add("hidden");
    $("#mixerBox").classList.remove("hidden");
    if (!player.jobId || player.jobId !== id) buildMixer(job);
    return;
  }
  $("#progressBox").classList.remove("hidden");
  $("#mixerBox").classList.add("hidden");
  renderProgress(job);
  if (job.status === "queued" || job.status === "running") pollTimer = setTimeout(() => openJob(id), 1500);
  refreshActiveCount();
}

function renderProgress(job) {
  const now = Date.now() / 1000;
  $("#progBar").style.width = Math.max(3, (job.progress || 0) * 100) + "%";
  const running = job.stages.find((s) => s.status === "running");
  const titles = { queued: job.queue_position > 0 ? `En cola (posición ${job.queue_position})…` : "Preparando…",
    error: "Ha habido un error", canceled: "Trabajo cancelado" };
  $("#progTitle").textContent = titles[job.status] || (running ? running.label + "…" : "Procesando…");
  const elapsed = job.started_at ? (job.ended_at || now) - job.started_at : 0;
  const dev = job.device ? ` · ${job.device}${job.device.startsWith("CPU") ? " (sin GPU: puede tardar bastante)" : ""}` : "";
  $("#progSub").textContent = `${job.title || job.filename} · ${job.mode === "max" ? "máxima calidad" : "rápido"}${dev}` + (elapsed ? ` · ${fmtDur(elapsed)}` : "");
  const icons = { pending: "○", running: "◐", done: "✓", error: "✕" };
  $("#stageList").innerHTML = job.stages.map((s) => {
    let el = "";
    if (s.started_at) el = fmtDur((s.ended_at || now) - s.started_at);
    if (s.status === "running" && s.progress > 0.02 && s.progress < 1) {
      const spent = now - s.started_at;
      el = `${Math.round(s.progress * 100)}% · quedan ~${fmtDur((spent / s.progress) * (1 - s.progress))} · ${el}`;
    }
    return `<li class="${s.status}"><span class="st">${icons[s.status] || "○"}</span><span>${esc(s.label)}</span><span class="el">${el}</span></li>`;
  }).join("");
  const err = $("#progErr");
  const finished = ["error", "canceled"].includes(job.status);
  err.textContent = job.error || "";
  err.classList.toggle("hidden", !job.error);
  $("#cancelBtn").classList.toggle("hidden", finished);
  $("#progErrActions").classList.toggle("hidden", !finished);
}

$("#cancelBtn").onclick = async () => {
  if (!openJobId || !confirm("¿Cancelar este trabajo?")) return;
  try { await api(`/jobs/${openJobId}/cancel`, { method: "POST" }); } catch (e) { alert(e.message); }
  openJob(openJobId);
};
$("#deleteFailedBtn").onclick = async () => {
  if (!openJobId) return;
  try { await api(`/jobs/${openJobId}`, { method: "DELETE" }); location.hash = "#/trabajos"; } catch (e) { alert(e.message); }
};

/* ------------------------------------------------------------------ */
/* TRABAJO: mezclador / reproductor multipista                         */
/* ------------------------------------------------------------------ */
// Cada pista es un <audio> (preview MP3, ligero de transmitir) conectado a un
// GainNode. Todas suenan siempre a la vez y el mute/solo solo cambia la
// ganancia, así permanecen sincronizadas. Un bucle corrige la deriva.
const player = { ctx: null, master: null, tracks: [], playing: false, duration: 0, raf: 0, jobId: null };

function teardownPlayer() {
  if (player.playing) pause();
  cancelAnimationFrame(player.raf);
  for (const t of player.tracks) { try { t.audio.pause(); t.audio.removeAttribute("src"); t.audio.load(); } catch {} }
  player.tracks = [];
  player.duration = 0;
  player.jobId = null;
  if (player.ctx) { try { player.ctx.close(); } catch {} }
  player.ctx = null; player.master = null;
  $("#trackGroups").innerHTML = "";
}

function ensureCtx() {
  if (player.ctx) return;
  const AC = window.AudioContext || window.webkitAudioContext;
  player.ctx = new AC();
  player.master = player.ctx.createGain();
  player.master.gain.value = parseFloat($("#masterVol").value);
  player.master.connect(player.ctx.destination);
  for (const t of player.tracks) connectTrack(t);
  applyGains();
}
function connectTrack(t) {
  t.src = player.ctx.createMediaElementSource(t.audio);
  t.gain = player.ctx.createGain();
  t.src.connect(t.gain).connect(player.master);
}

const refTrack = () => player.tracks[0];
const curTime = () => (refTrack() ? refTrack().audio.currentTime : 0);
const anySolo = () => player.tracks.some((t) => t.solo);

function applyGains() {
  const solo = anySolo();
  for (const t of player.tracks) {
    const audible = solo ? t.solo : !t.mute;
    if (t.gain) t.gain.gain.setTargetAtTime(audible ? t.vol : 0, player.ctx.currentTime, 0.01);
    t.el.classList.toggle("inaudible", !audible);
    t.el.classList.toggle("soloed", t.solo);
    $(".mute", t.el).classList.toggle("on", t.mute);
    $(".solo", t.el).classList.toggle("on", t.solo);
    const exclusive = t.solo && player.tracks.filter((x) => x.solo).length === 1;
    $(".play-one", t.el).classList.toggle("on", exclusive && player.playing);
  }
}

async function play() {
  if (!player.tracks.length) return;
  ensureCtx();
  if (player.ctx.state === "suspended") await player.ctx.resume();
  const t0 = curTime();
  for (const t of player.tracks) { t.audio.currentTime = t0; t.audio.playbackRate = 1; }
  try { await Promise.all(player.tracks.map((t) => t.audio.play())); } catch (e) { console.warn(e); }
  player.playing = true;
  $("#playAllBtn").textContent = "❚❚";
  applyGains();
  loop();
}

function pause() {
  for (const t of player.tracks) t.audio.pause();
  player.playing = false;
  $("#playAllBtn").textContent = "▶";
  cancelAnimationFrame(player.raf);
  const t0 = curTime();
  for (const t of player.tracks) t.audio.currentTime = t0;
  applyGains();
  drawAll(true);
}

function seek(sec) {
  sec = Math.max(0, Math.min(player.duration || 0, sec));
  for (const t of player.tracks) t.audio.currentTime = sec;
  drawAll(true);
  updateClock();
}

function loop() {
  cancelAnimationFrame(player.raf);
  const step = () => {
    if (!player.playing) return;
    const ref = refTrack().audio;
    const rt = ref.currentTime;
    for (let i = 1; i < player.tracks.length; i++) {
      const a = player.tracks[i].audio;
      if (a.paused || a.ended) continue;
      const d = a.currentTime - rt;
      if (Math.abs(d) > 0.12) { a.currentTime = rt; a.playbackRate = 1; }
      else if (Math.abs(d) > 0.01) a.playbackRate = d > 0 ? 0.98 : 1.02;
      else if (a.playbackRate !== 1) a.playbackRate = 1;
    }
    if (ref.ended) { pause(); seek(0); return; }
    updateClock();
    drawAll(false);
    player.raf = requestAnimationFrame(step);
  };
  player.raf = requestAnimationFrame(step);
}

let seeking = false;
function updateClock() {
  const t = curTime();
  $("#curTime").textContent = fmt(t);
  if (!seeking && player.duration) $("#seek").value = Math.round((t / player.duration) * 1000);
}

function drawWave(t, force) {
  const c = t.canvas;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = c.clientHeight;
  if (!w) return;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
    c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); force = true;
  }
  const prog = player.duration ? curTime() / player.duration : 0;
  const px = Math.round(prog * w);
  if (!force && px === t.lastPx) return;
  t.lastPx = px;
  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const peaks = t.peaks || [];
  const n = peaks.length, mid = h / 2;
  if (n) {
    const barW = 2, gap = 1, bars = Math.floor(w / (barW + gap));
    for (let i = 0; i < bars; i++) {
      const a = Math.floor((i / bars) * n), b = Math.max(a + 1, Math.floor(((i + 1) / bars) * n));
      let m = 0;
      for (let j = a; j < b; j++) if (peaks[j] > m) m = peaks[j];
      const x = i * (barW + gap), bh = Math.max(1, m * (h - 6));
      g.fillStyle = x < px ? t.stem.color : t.stem.color + "55";
      g.fillRect(x, mid - bh / 2, barW, bh);
    }
  }
  g.fillStyle = "#fff";
  g.fillRect(px, 0, 1, h);
}
function drawAll(force) {
  for (const t of player.tracks) drawWave(t, force);
  const box = document.querySelector(".empty-group");
  if (box && box.open) for (const t of box._tracks || []) if (!t.audio) drawWave(t, force);
}
window.addEventListener("resize", () => drawAll(true));

function buildMixer(job) {
  teardownPlayer();
  player.jobId = job.id;
  $("#songTitle").textContent = job.title || job.filename;
  const o = job.options || {};
  const took = job.ended_at && job.started_at ? ` · separada en ${fmtDur(job.ended_at - job.started_at)}` : "";
  const fmtLabel = INFO ? (INFO.formats.find((f) => f.key === (o.format || "wav24")) || {}).label : "";
  const nSilent = job.stems.filter((s) => s.silent).length;
  const nTracks = `${job.stems.length - nSilent} pistas${nSilent ? ` (+${nSilent} casi vacías)` : ""}`;
  $("#songMeta").textContent = `${nTracks} · ${job.mode === "max" ? "máxima calidad" : "rápido"} · ${fmtLabel || ""} · ${((o.sample_rate || 44100) / 1000).toLocaleString("es")} kHz${took}`;
  $("#zipBtn").href = withToken(job.zip_url);
  $("#ltBtn").onclick = () => sendToLibreTracks(job);
  $("#manifestBtn").href = withToken(job.manifest_url);

  const groupsEl = $("#trackGroups");
  const groups = {};
  for (const g of job.groups) {
    const sec = document.createElement("div");
    sec.className = "group";
    sec.innerHTML = `<h3>${esc(g.label)}</h3>`;
    groupsEl.appendChild(sec);
    groups[g.key] = sec;
  }
  const tpl = $("#trackTpl");
  const audible = job.stems.filter((st) => !st.silent);
  const silent = job.stems.filter((st) => st.silent);
  let ready = 0;
  const note = $("#loadingNote");
  note.textContent = "Cargando pistas…";

  let emptyBox = null;
  if (silent.length) {
    emptyBox = document.createElement("details");
    emptyBox.className = "group empty-group";
    emptyBox.innerHTML = `<summary>Pistas casi vacías (${silent.length}) <span class="muted small">— instrumentos que no suenan en esta canción</span></summary>`;
    groupsEl.appendChild(emptyBox);
    emptyBox._tracks = [];
    emptyBox.addEventListener("toggle", () => {
      if (!emptyBox.open) return;
      for (const t of emptyBox._tracks) if (!t.audio) attachAudio(t);
      requestAnimationFrame(() => drawAll(true));
    });
  }

  function attachAudio(t) {
    const audio = new Audio();
    audio.preload = "auto";
    audio.src = withToken(t.stem.preview_url);
    t.audio = audio;
    audio.addEventListener("loadedmetadata", () => {
      player.duration = Math.max(player.duration, audio.duration || 0);
      $("#durTime").textContent = fmt(player.duration);
    });
    audio.addEventListener("canplay", () => {
      if (t._ready) return;
      t._ready = true; ready++;
      note.textContent = ready >= player.tracks.length ? "" : `Cargando pistas… ${ready}/${player.tracks.length}`;
    }, { once: true });
    if (player.ctx) connectTrack(t);
    const now = curTime();
    player.tracks.push(t);
    audio.currentTime = now;
    if (player.playing) audio.play().catch(() => {});
    if (player.ctx) applyGains();
  }

  for (const stem of [...audible, ...silent]) {
    const el = tpl.content.firstElementChild.cloneNode(true);
    $(".dot", el).style.background = stem.color;
    $(".t-name", el).textContent = stem.label;
    $(".t-name", el).title = stem.filename;
    $(".t-hint", el).textContent = stem.hint || "";
    if (stem.silent) $(".silent", el).classList.remove("hidden");
    const dl = $(".dl", el);
    dl.href = withToken(stem.download_url);
    dl.setAttribute("download", stem.filename);
    dl.title = "Descargar " + stem.filename;
    dl.textContent = "⬇ " + (stem.ext || "wav").toUpperCase();
    const t = { stem, el, audio: null, canvas: $(".wave", el), vol: 1, mute: false, solo: false, peaks: null, lastPx: -1 };
    if (stem.silent) { emptyBox.appendChild(el); emptyBox._tracks.push(t); }
    else { (groups[stem.group] || groupsEl).appendChild(el); attachAudio(t); }
    fetch(withToken(stem.peaks_url)).then((r) => r.json()).then((p) => { t.peaks = p.peaks; drawWave(t, true); }).catch(() => {});
    $(".mute", el).onclick = () => { t.mute = !t.mute; ensureCtx(); applyGains(); };
    $(".solo", el).onclick = () => { t.solo = !t.solo; ensureCtx(); applyGains(); };
    $(".vol", el).oninput = (e) => { t.vol = parseFloat(e.target.value); ensureCtx(); applyGains(); };
    $(".play-one", el).onclick = async () => {
      ensureCtx();
      const exclusive = t.solo && player.tracks.filter((x) => x.solo).length === 1;
      if (exclusive && player.playing) { t.solo = false; applyGains(); return; }
      for (const x of player.tracks) x.solo = x === t;
      applyGains();
      if (!player.playing) await play();
    };
    t.canvas.addEventListener("click", (e) => {
      const r = t.canvas.getBoundingClientRect();
      seek(((e.clientX - r.left) / r.width) * player.duration);
    });
  }
  for (const g of Object.values(groups)) if (!g.querySelector(".track")) g.classList.add("hidden");
  if (!player.tracks.length) note.textContent = "";
  requestAnimationFrame(() => drawAll(true));
}

$("#playAllBtn").onclick = () => (player.playing ? pause() : play());
$("#stopBtn").onclick = () => { if (player.playing) pause(); seek(0); };
$("#unsoloBtn").onclick = () => {
  for (const t of player.tracks) { t.solo = false; t.mute = false; }
  if (player.ctx) applyGains(); else player.tracks.forEach((t) => t.el.classList.remove("inaudible", "soloed"));
};
$("#masterVol").oninput = (e) => { if (player.master) player.master.gain.value = parseFloat(e.target.value); };
const seekEl = $("#seek");
seekEl.addEventListener("input", () => { seeking = true; $("#curTime").textContent = fmt((seekEl.value / 1000) * player.duration); });
seekEl.addEventListener("change", () => { seeking = false; seek((seekEl.value / 1000) * player.duration); });
$("#deleteBtn").onclick = async () => {
  if (!openJobId || !confirm("¿Borrar esta canción y todas sus pistas del disco? Descárgalas antes si las necesitas.")) return;
  teardownPlayer();
  try { await api(`/jobs/${openJobId}`, { method: "DELETE" }); location.hash = "#/trabajos"; } catch (e) { alert(e.message); }
};
document.addEventListener("keydown", (e) => {
  if (currentView !== "trabajo" || $("#mixerBox").classList.contains("hidden")) return;
  if (["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName) && e.target.type !== "range") return;
  if (e.code === "Space") { e.preventDefault(); player.playing ? pause() : play(); }
});

/* ------------------------------------------------------------------ */
/* ENVIAR A LIBRETRACKS                                                */
/* ------------------------------------------------------------------ */
// Si el separador corre en este mismo equipo, el servidor crea el .ltpkg y lo
// abre con LibreTracks, que añade la canción al setlist de la sesión abierta.
// Si no (servidor remoto o sin LibreTracks instalado), se descarga el .ltpkg
// para abrirlo con doble clic.
function downloadLtpkg(job) {
  const link = document.createElement("a");
  link.href = withToken(job.ltpkg_url || `/api/v1/jobs/${job.id}/libretracks.ltpkg`);
  link.download = "";
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}

async function sendToLibreTracks(job, btn) {
  btn = btn || $("#ltBtn");
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Preparando paquete…";
  try {
    if (INFO && INFO.libretracks && INFO.libretracks.can_open_here) {
      try {
        await api(`/jobs/${job.id}/libretracks/open`, { method: "POST" });
        toast("Enviado a LibreTracks: la canción se añade al setlist de la sesión abierta");
        return;
      } catch (e) {
        console.warn("No se pudo abrir LibreTracks directamente:", e.message);
      }
    }
    downloadLtpkg(job);
    toast("Descargando el .ltpkg: ábrelo con LibreTracks (doble clic) con tu sesión abierta");
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

/* ------------------------------------------------------------------ */
/* AJUSTES                                                             */
/* ------------------------------------------------------------------ */
function renderSettings() {
  const kv = $("#serverInfo");
  if (INFO) {
    const rows = [
      ["Versión", INFO.version], ["Dispositivo", INFO.device], ["Precisión", INFO.precision],
      ["Modelos en memoria entre canciones", INFO.cache_models ? "sí" : "no (equipo con poca RAM)"],
      ["Tamaño máximo de subida", INFO.limits.max_upload_mb + " MB"],
      ["Las canciones se borran a los", INFO.limits.keep_days + " días"],
      ["Token obligatorio", INFO.auth_required ? "sí" : "no"],
    ];
    kv.innerHTML = rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
  } else kv.innerHTML = "<dd>Sin conexión con el servidor.</dd>";
  $("#tokenInput").value = token();
  const d = savedDefaults();
  $("#defaultsView").textContent = d ? JSON.stringify(d, null, 2) : "(valores de fábrica)";
}
$("#saveTokenBtn").onclick = async () => {
  store.set("apiToken", $("#tokenInput").value.trim());
  try { await loadInfo(); toast("Token guardado"); initForm(); } catch { toast("El servidor no acepta ese token"); }
  renderSettings();
};
$("#resetDefaultsBtn").onclick = () => {
  store.del("defaultOptions");
  initForm();
  renderSettings();
  toast("Valores de fábrica restablecidos");
};

/* ------------------------------------------------------------------ */
/* INTEGRACIÓN / API                                                   */
/* ------------------------------------------------------------------ */
function renderApi() {
  const base = location.origin;
  $("#apiBase").textContent = base + "/api/v1";
  const auth = INFO && INFO.auth_required ? ' \\\n  -H "Authorization: Bearer $TOKEN"' : "";
  $("#curlExample").textContent =
`# 1. Subir una canción con el preset de LibreTracks
curl -F file=@cancion.mp3 -F preset=libretracks${auth} \\
  ${base}/api/v1/jobs
# -> {"id":"a1b2c3d4e5f6","status":"queued", ...}

# 2. Consultar el progreso (status: queued | running | done | error | canceled)
curl${auth} ${base}/api/v1/jobs/a1b2c3d4e5f6

# 3. Cuando status = "done": manifiesto y descarga
curl${auth} ${base}/api/v1/jobs/a1b2c3d4e5f6/manifest
curl -OJ${auth} ${base}/api/v1/jobs/a1b2c3d4e5f6/zip

# Opciones a medida (JSON):
curl -F file=@cancion.wav \\
  -F 'options={"mode":"max","stems":["lead_vocals","bass"],"combined":["drums_all"],"format":"flac","sample_rate":48000}'${auth} \\
  ${base}/api/v1/jobs`;
  $("#tsExample").textContent =
`import { SeparatorClient } from "./separator-client";

const sep = new SeparatorClient("${base}"${INFO && INFO.auth_required ? ', { token: "TU_TOKEN" }' : ""});

// Subir y esperar (con progreso)
const { id } = await sep.createJob(file, { preset: "libretracks" });
const job = await sep.waitForJob(id, (j) => console.log(Math.round(j.progress * 100) + "%"));

// Pistas listas para importar: nombre de pista + URL del WAV
const manifest = await sep.getManifest(id);
for (const track of manifest.tracks) {
  const wav = await sep.download(track.url);   // ArrayBuffer
  // -> guárdalo como track.file y pásalo al importador de LibreTracks
}`;
  const desc = {
    mode: ["max | fast", "Calidad o velocidad"], stems: ["lista de claves", "Pistas a generar (null = todas las del modo)"],
    combined: ["vocals_all, drums_all, percussion_all, instrumental", "Sumas exactas de varias pistas"],
    extras: ["true | false", "Instrumentos individuales extra (más lento)"],
    format: [INFO ? INFO.formats.map((f) => f.key).join(" | ") : "", "Formato de los archivos"],
    sample_rate: ["44100 | 48000", "Frecuencia de muestreo"], names: ["es | en", "Idioma de los nombres"],
    ascii_names: ["true | false", "Sin acentos ni símbolos (LibreTracks)"], number_prefix: ["true | false", "Número de pista delante"],
    song_prefix: ["true | false", "Nombre de la canción delante"], include_silent: ["true | false", "Incluir pistas casi vacías en ZIP/manifiesto"],
    title: ["texto", "Nombre de la canción"],
  };
  const d = INFO ? INFO.defaults : {};
  $("#optionsTable tbody").innerHTML = Object.entries(desc).map(([k, [vals, txt]]) =>
    `<tr><td><code>${k}</code></td><td>${esc(vals)}</td><td><code>${esc(JSON.stringify(d[k]))}</code></td><td>${esc(txt)}</td></tr>`).join("")
    + `<tr><td><code>preset</code></td><td>${INFO ? INFO.presets.map((p) => p.key).join(" | ") : ""}</td><td>—</td><td>Campo aparte del formulario; las options lo sobrescriben</td></tr>`;
}

/* ------------------------------------------------------------------ */
/* Utilidades                                                          */
/* ------------------------------------------------------------------ */
let toastTimer = 0;
function toast(msg) {
  let t = $("#toast");
  if (!t) { t = document.createElement("div"); t.id = "toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 2500);
}

function initForm() {
  if (!INFO) return;
  const d = savedDefaults();
  if (d) { activePreset = d.preset || null; applyOptions(d.options); }
  else applyPreset("recomendado");
}

/* ------------------------------------------------------------------ */
/* Inicio                                                              */
/* ------------------------------------------------------------------ */
(async function init() {
  // Enlace con ?token=… (p. ej. el que imprime el cuaderno de Colab): se guarda
  // y se quita de la barra de direcciones para que no quede a la vista.
  const params = new URLSearchParams(location.search);
  const urlToken = params.get("token");
  if (urlToken) {
    store.set("apiToken", urlToken);
    params.delete("token");
    const q = params.toString();
    history.replaceState(null, "", location.pathname + (q ? "?" + q : "") + location.hash);
  }
  bindFormEvents();
  try { await loadInfo(); initForm(); } catch {}
  $$("#jobFilter button")[0].classList.add("on");
  refreshActiveCount();
  route();
})();
