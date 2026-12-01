"use strict";

const $ = (s, r = document) => r.querySelector(s);
const fmt = (s) => {
  if (!isFinite(s) || s < 0) s = 0;
  const m = Math.floor(s / 60), sec = Math.floor(s % 60);
  return `${m}:${sec.toString().padStart(2, "0")}`;
};
const fmtDur = (s) => (s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);

/* ------------------------------------------------------------------ */
/* Vistas                                                              */
/* ------------------------------------------------------------------ */
function show(view) {
  for (const id of ["uploadView", "progressView", "mixerView"]) $("#" + id).classList.toggle("hidden", id !== view);
  $("#newBtn").classList.toggle("hidden", view === "uploadView");
}

/* ------------------------------------------------------------------ */
/* Subida                                                              */
/* ------------------------------------------------------------------ */
let chosenFile = null;
const drop = $("#drop"), fileInput = $("#fileInput"), startBtn = $("#startBtn");

function pickFile(f) {
  if (!f) return;
  chosenFile = f;
  $("#fileName").textContent = `${f.name} · ${(f.size / 1048576).toFixed(1)} MB`;
  startBtn.disabled = false;
}
fileInput.addEventListener("change", () => pickFile(fileInput.files[0]));
["dragenter", "dragover"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((e) => drop.addEventListener(e, (ev) => { ev.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (ev) => pickFile(ev.dataTransfer.files[0]));

startBtn.addEventListener("click", () => {
  if (!chosenFile) return;
  const mode = document.querySelector('input[name="mode"]:checked').value;
  const fd = new FormData();
  fd.append("file", chosenFile);
  fd.append("mode", mode);

  startBtn.disabled = true;
  $("#uploadErr").classList.add("hidden");
  show("progressView");
  $("#progTitle").textContent = "Subiendo canción…";
  $("#progSub").textContent = chosenFile.name;
  $("#stageList").innerHTML = "";

  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/jobs");
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) $("#progBar").style.width = (e.loaded / e.total) * 100 + "%"; };
  xhr.onload = () => {
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch {}
    if (xhr.status >= 200 && xhr.status < 300 && data.id) {
      history.replaceState(null, "", `/?job=${data.id}`);
      pollJob(data.id);
    } else {
      show("uploadView");
      startBtn.disabled = false;
      const err = $("#uploadErr");
      err.textContent = data.detail || `Error al subir (${xhr.status})`;
      err.classList.remove("hidden");
    }
  };
  xhr.onerror = () => {
    show("uploadView");
    startBtn.disabled = false;
    const err = $("#uploadErr");
    err.textContent = "No se pudo conectar con el servidor.";
    err.classList.remove("hidden");
  };
  xhr.send(fd);
});

/* ------------------------------------------------------------------ */
/* Progreso                                                            */
/* ------------------------------------------------------------------ */
let pollTimer = null;
async function pollJob(id) {
  clearTimeout(pollTimer);
  let job;
  try {
    const r = await fetch(`/api/jobs/${id}`);
    if (r.status === 404) {
      history.replaceState(null, "", "/");
      show("uploadView");
      return;
    }
    job = await r.json();
  } catch {
    pollTimer = setTimeout(() => pollJob(id), 3000);
    return;
  }

  if (job.status === "done") { buildMixer(job); return; }

  show("progressView");
  renderProgress(job);
  if (job.status === "error") return;
  pollTimer = setTimeout(() => pollJob(id), 1500);
}

function renderProgress(job) {
  const now = Date.now() / 1000;
  const total = job.stages.length || 1;
  const done = job.stages.filter((s) => s.status === "done").length;
  const running = job.stages.find((s) => s.status === "running");
  const frac = (done + (running ? (running.progress || 0) : 0)) / total;
  $("#progBar").style.width = Math.max(3, frac * 100) + "%";

  if (job.status === "queued") {
    $("#progTitle").textContent = job.queue_position > 0 ? `En cola (posición ${job.queue_position})…` : "Preparando…";
  } else if (job.status === "error") {
    $("#progTitle").textContent = "Ha habido un error";
  } else {
    $("#progTitle").textContent = running ? running.label + "…" : "Procesando…";
  }
  const elapsed = job.started_at ? now - job.started_at : 0;
  const dev = job.device ? ` · ${job.device}${job.device.startsWith("CPU") ? " (sin GPU: puede tardar bastante)" : ""}` : "";
  $("#progSub").textContent = `${job.filename} · modo ${job.mode === "max" ? "máxima calidad" : "rápido"}${dev}` + (elapsed ? ` · ${fmtDur(elapsed)} transcurridos` : "");

  const icons = { pending: "○", running: "◐", done: "✓", error: "✕", skipped: "–" };
  $("#stageList").innerHTML = job.stages
    .map((s) => {
      let el = "";
      if (s.started_at) el = fmtDur((s.ended_at || now) - s.started_at);
      if (s.status === "running" && s.progress > 0.02 && s.progress < 1) {
        const spent = now - s.started_at;
        const left = (spent / s.progress) * (1 - s.progress);
        el = `${Math.round(s.progress * 100)}% · quedan ~${fmtDur(left)} · ${el}`;
      }
      return `<li class="${s.status}"><span class="st">${icons[s.status] || "○"}</span><span>${s.label}</span><span class="el">${el}</span></li>`;
    })
    .join("");

  const err = $("#progErr");
  if (job.error) { err.textContent = job.error; err.classList.remove("hidden"); }
  else err.classList.add("hidden");
}

/* ------------------------------------------------------------------ */
/* Mezclador / reproductor multipista                                  */
/* ------------------------------------------------------------------ */
// Cada pista es un <audio> (preview MP3 320k, ligero de transmitir) conectado
// a un GainNode. Todas suenan siempre a la vez y el mute/solo solo cambia la
// ganancia, así permanecen sincronizadas. Un bucle corrige la deriva.
const player = {
  ctx: null,
  master: null,
  tracks: [],
  playing: false,
  duration: 0,
  raf: 0,
  lastDrawn: -1,
};

function ensureCtx() {
  if (player.ctx) return;
  const AC = window.AudioContext || window.webkitAudioContext;
  player.ctx = new AC();
  player.master = player.ctx.createGain();
  player.master.gain.value = parseFloat($("#masterVol").value);
  player.master.connect(player.ctx.destination);
  for (const t of player.tracks) {
    t.src = player.ctx.createMediaElementSource(t.audio);
    t.gain = player.ctx.createGain();
    t.src.connect(t.gain).connect(player.master);
  }
  applyGains();
}

const refTrack = () => player.tracks[0];
const curTime = () => (refTrack() ? refTrack().audio.currentTime : 0);
const anySolo = () => player.tracks.some((t) => t.solo);
const isAudible = (t) => (anySolo() ? t.solo : !t.mute);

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
  ensureCtx();
  if (player.ctx.state === "suspended") await player.ctx.resume();
  const t0 = curTime();
  for (const t of player.tracks) { t.audio.currentTime = t0; t.audio.playbackRate = 1; }
  try {
    await Promise.all(player.tracks.map((t) => t.audio.play()));
  } catch (e) {
    console.warn(e);
  }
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
  // alinea todas al reloj de referencia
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
    // Corrección de deriva entre pistas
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

/* --- Formas de onda --- */
function drawWave(t, force) {
  const c = t.canvas;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = c.clientHeight;
  if (!w) return;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
    c.width = Math.round(w * dpr);
    c.height = Math.round(h * dpr);
    force = true;
  }
  const prog = player.duration ? curTime() / player.duration : 0;
  const px = Math.round(prog * w);
  if (!force && px === t.lastPx) return;
  t.lastPx = px;

  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const peaks = t.peaks || [];
  const n = peaks.length;
  const mid = h / 2;
  if (n) {
    const barW = 2, gap = 1, bars = Math.floor(w / (barW + gap));
    for (let i = 0; i < bars; i++) {
      const a = Math.floor((i / bars) * n), b = Math.max(a + 1, Math.floor(((i + 1) / bars) * n));
      let m = 0;
      for (let j = a; j < b; j++) if (peaks[j] > m) m = peaks[j];
      const x = i * (barW + gap);
      const bh = Math.max(1, m * (h - 6));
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

/* --- Construcción de la vista --- */
function buildMixer(job) {
  show("mixerView");
  $("#songTitle").textContent = job.filename;
  const took = job.ended_at && job.started_at ? ` · separada en ${fmtDur(job.ended_at - job.started_at)}` : "";
  $("#songMeta").textContent = `${job.stems.length} pistas · modo ${job.mode === "max" ? "máxima calidad" : "rápido"}${took}`;
  $("#zipBtn").href = `/api/jobs/${job.id}/zip`;

  const groupsEl = $("#trackGroups");
  groupsEl.innerHTML = "";
  const groups = {};
  for (const g of job.groups) {
    const sec = document.createElement("div");
    sec.className = "group";
    sec.innerHTML = `<h3>${g.label}</h3>`;
    groupsEl.appendChild(sec);
    groups[g.key] = sec;
  }

  player.tracks = [];
  const tpl = $("#trackTpl");
  const audible = job.stems.filter((st) => !st.silent);
  const silent = job.stems.filter((st) => st.silent);
  let ready = 0;
  const note = $("#loadingNote");
  note.textContent = "Cargando pistas…";

  // Pistas casi vacías: plegadas y sin descargar su audio hasta que se abran
  let emptyBox = null;
  if (silent.length) {
    emptyBox = document.createElement("details");
    emptyBox.className = "group empty-group";
    emptyBox.innerHTML = `<summary>Pistas casi vacías (${silent.length}) <span class="muted small">— instrumentos que no suenan en esta canción</span></summary>`;
    groupsEl.appendChild(emptyBox);
    emptyBox.addEventListener("toggle", () => {
      if (!emptyBox.open) return;
      for (const t of emptyBox._tracks || []) if (!t.audio) attachAudio(t);
      requestAnimationFrame(() => drawAll(true));
    });
    emptyBox._tracks = [];
  }

  function attachAudio(t) {
    const audio = new Audio();
    audio.preload = "auto";
    audio.src = t.stem.preview_url;
    t.audio = audio;
    audio.addEventListener("loadedmetadata", () => {
      player.duration = Math.max(player.duration, audio.duration || 0);
      $("#durTime").textContent = fmt(player.duration);
    });
    audio.addEventListener("canplay", () => {
      if (t._ready) return;
      t._ready = true;
      ready++;
      const total = player.tracks.length;
      note.textContent = ready >= total ? "" : `Cargando pistas… ${ready}/${total}`;
    }, { once: true });
    if (player.ctx) {
      t.src = player.ctx.createMediaElementSource(audio);
      t.gain = player.ctx.createGain();
      t.src.connect(t.gain).connect(player.master);
    }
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
    $(".t-name", el).title = stem.label;
    $(".t-hint", el).textContent = stem.hint || "";
    if (stem.silent) $(".silent", el).classList.remove("hidden");
    const dl = $(".dl", el);
    dl.href = stem.wav_url;
    dl.setAttribute("download", stem.filename);

    const t = { stem, el, audio: null, canvas: $(".wave", el), vol: 1, mute: false, solo: false, peaks: null, lastPx: -1 };
    if (stem.silent) {
      emptyBox.appendChild(el);
      emptyBox._tracks.push(t);
    } else {
      (groups[stem.group] || groupsEl).appendChild(el);
      attachAudio(t);
    }

    fetch(stem.peaks_url).then((r) => r.json()).then((p) => { t.peaks = p.peaks; drawWave(t, true); });

    $(".mute", el).onclick = () => { t.mute = !t.mute; ensureCtx(); applyGains(); };
    $(".solo", el).onclick = () => { t.solo = !t.solo; ensureCtx(); applyGains(); };
    $(".vol", el).oninput = (e) => { t.vol = parseFloat(e.target.value); ensureCtx(); applyGains(); };
    $(".play-one", el).onclick = async () => {
      ensureCtx();
      const exclusive = t.solo && player.tracks.filter((x) => x.solo).length === 1;
      if (exclusive && player.playing) {
        // segunda pulsación: vuelve a sonar todo
        t.solo = false;
        applyGains();
        return;
      }
      for (const x of player.tracks) x.solo = x === t;
      applyGains();
      if (!player.playing) await play();
    };
    t.canvas.addEventListener("click", (e) => {
      const r = t.canvas.getBoundingClientRect();
      seek(((e.clientX - r.left) / r.width) * player.duration);
    });
  }
  // Oculta los grupos que se quedaron sin pistas audibles
  for (const g of Object.values(groups)) if (!g.querySelector(".track")) g.classList.add("hidden");
  requestAnimationFrame(() => drawAll(true));
}

$("#deleteBtn").onclick = async () => {
  const id = new URLSearchParams(location.search).get("job");
  if (!id || !confirm("¿Borrar esta canción y todas sus pistas del disco? Descárgalas antes si las necesitas.")) return;
  if (player.playing) pause();
  const r = await fetch(`/api/jobs/${id}`, { method: "DELETE" });
  if (r.ok) location.href = "/";
  else alert("No se pudo borrar.");
};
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

document.addEventListener("keydown", (e) => {
  if ($("#mixerView").classList.contains("hidden")) return;
  if (e.target.tagName === "INPUT" && e.target.type !== "range") return;
  if (e.code === "Space") { e.preventDefault(); player.playing ? pause() : play(); }
});

/* ------------------------------------------------------------------ */
/* Inicio                                                              */
/* ------------------------------------------------------------------ */
const jobId = new URLSearchParams(location.search).get("job");
if (jobId) pollJob(jobId); else show("uploadView");
