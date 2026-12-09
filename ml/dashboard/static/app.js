/* Turn desk. Takes use the Train me layout: manifest.json, part-NNNN.json, part-NNNN.webm. */

const CHUNK_MS = 120000
const state = {
  screen: "record",
  songs: [],
  takes: [],
  runs: [],
  models: [],
  chart: { pages: [], chords: [], key: "C", chartKey: "C" },
  importChart: { pages: [], chords: [] },
  tryChart: { pages: [], chords: [] },
  page: 0,
  importPage: 0,
  tryPage: 0,
  recording: null,
  importing: null,
  selectedTake: null,
  selectedRun: null,
  logOffset: 0,
  compare: new Set(),
  tryResult: null,
  live: null,
  syncBusy: false,
  syncPaused: false,
  lastSyncError: "",
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]))
}

function toast(message, bad) {
  const el = document.getElementById("toast")
  el.textContent = message
  el.className = bad ? "show bad" : "show"
  clearTimeout(toast.timer)
  toast.timer = setTimeout(() => { el.className = "" }, 4500)
}

async function api(path, options) {
  const response = await fetch(path, options)
  const type = response.headers.get("content-type") || ""
  if (type.includes("application/json")) {
    const body = await response.json()
    if (!response.ok) throw new Error(body.error || response.statusText)
    return body
  }
  if (!response.ok) throw new Error(response.statusText)
  return response
}

function clock(ms) {
  const total = Math.max(0, Math.floor(Number(ms || 0) / 1000))
  const minutes = Math.floor(total / 60)
  const seconds = String(total % 60).padStart(2, "0")
  return `${minutes}:${seconds}`
}

function songById(id) {
  return state.songs.find((song) => song.songId === id) || null
}

function fillSongs(select, extra) {
  const current = select.value
  const options = [`<option value="">${esc(extra || "Choose a song")}</option>`]
  for (const song of state.songs) {
    const label = song.title ? `${song.title} · ${song.songId}` : song.songId
    options.push(`<option value="${esc(song.songId)}">${esc(label)}</option>`)
  }
  select.innerHTML = options.join("")
  if ([...select.options].some((option) => option.value === current)) select.value = current
}

function isChordLine(line) {
  const tokens = String(line || "").trim().split(/\s+/).filter(Boolean)
  if (!tokens.length) return false
  const chord = /^[A-G](#|b|♯|♭)?(m|maj7|maj|min|m7|sus2|sus4|sus|dim|aug|add)?\d*(\/[A-G](#|b)?)?$/i
  const hits = tokens.filter((token) => chord.test(token.replace(/[|()]/g, ""))).length
  return hits > 0 && hits >= tokens.length / 2
}

function renderChart(root, chart, pageIndex, armed) {
  const pages = chart.pages || []
  root.classList.toggle("armed", Boolean(armed))
  if (!pages.length) {
    root.innerHTML = `<p class="empty">Save a song with a chord sheet, then the pages show up here.</p>`
    return
  }
  const page = pages[Math.max(0, Math.min(pageIndex, pages.length - 1))] || pages[0]
  const lines = (page.lines || []).map((line) => {
    const kind = isChordLine(line) ? "chords" : "lyric"
    return `<p class="line ${kind}"></p>`
  }).join("")
  root.innerHTML = `
    <p class="page-no">Page ${page.page + 1} / ${pages.length}${chart.key ? ` · ${esc(chart.key)}` : ""}</p>
    ${page.section ? `<p class="section"></p>` : ""}
    ${lines}`
  const nodes = root.querySelectorAll(".line")
  ;(page.lines || []).forEach((line, index) => { nodes[index].textContent = line })
  const section = root.querySelector(".section")
  if (section) section.textContent = page.section
}

function currentSong(selectId) {
  return songById(document.getElementById(selectId).value)
}

async function refreshChart() {
  const song = currentSong("song-select")
  const key = document.getElementById("song-key").value.trim()
  if (!song) {
    state.chart = { pages: [], chords: [], key: key || "C" }
    renderChart(document.getElementById("chart-record"), state.chart, 0, state.recording)
    return
  }
  const preview = await api("/api/charts/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chordSheet: song.chordSheet || "",
      chartKey: song.chordSheet ? song.chartKey : song.key,
      key: key || song.key,
      chords: song.chords || [],
      pages: song.pages || [],
    }),
  })
  state.chart = preview
  if (state.page >= preview.pages.length) state.page = 0
  renderChart(document.getElementById("chart-record"), state.chart, state.page, state.recording)
}

function typingTarget(event) {
  const target = event.target
  if (!target) return false
  const tag = target.tagName
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable
}

function show(screen) {
  state.screen = screen
  for (const name of ["record", "import", "library", "train", "try"]) {
    document.getElementById(`screen-${name}`).hidden = name !== screen
  }
  for (const button of document.querySelectorAll(".rail button")) {
    button.setAttribute("aria-current", button.dataset.screen === screen ? "page" : "false")
  }
  if (screen === "library") {
    loadTakes().catch((error) => toast(error.message, true))
    autoSync()
  }
  if (screen === "train" || screen === "try") {
    loadModels().catch((error) => toast(error.message, true))
    loadRuns().catch((error) => toast(error.message, true))
  }
  if (screen === "try") {
    fillTryTakes()
    if (!(state.tryChart.pages || []).length && state.songs.length) {
      const song = state.songs[0]
      state.tryChart = { pages: song.pages || [], chords: song.chords || [], key: song.key, songId: song.songId }
      state.tryPage = 0
      renderChart(document.getElementById("chart-try"), state.tryChart, 0, false)
    }
  }
}

async function loadSongs() {
  const payload = await api("/api/songs")
  state.songs = payload.songs || []
  fillSongs(document.getElementById("song-select"))
  fillSongs(document.getElementById("import-song"))
  fillSongs(document.getElementById("library-song"), "All songs")
  const holdout = document.getElementById("holdout")
  fillSongs(holdout, "Automatic holdout")
  const checks = state.songs.map((song) =>
    `<label class="check"><input type="checkbox" value="${esc(song.songId)}"> ${esc(song.title || song.songId)}</label>`
  ).join("")
  document.getElementById("export-songs").innerHTML = checks
}

async function loadConfig() {
  const payload = await api("/api/config")
  const device = document.getElementById("device")
  device.innerHTML = (payload.devices || ["cpu"]).map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join("")
  const defaults = payload.defaults || {}
  if (defaults.device) device.value = defaults.device
  document.getElementById("epochs").value = defaults.epochs || 30
  document.getElementById("batch").value = defaults.batch_size || 16
  document.getElementById("lr").value = defaults.lr || 0.001
}

function restoreS3() {
  const bucket = localStorage.getItem("turn-bucket")
  const profile = localStorage.getItem("turn-profile")
  const region = localStorage.getItem("turn-region")
  if (bucket !== null) document.getElementById("bucket").value = bucket
  if (profile !== null) document.getElementById("profile").value = profile
  document.getElementById("region").value = region || "us-east-1"
}

function rememberS3() {
  localStorage.setItem("turn-bucket", document.getElementById("bucket").value.trim())
  localStorage.setItem("turn-profile", document.getElementById("profile").value.trim())
  localStorage.setItem("turn-region", document.getElementById("region").value.trim())
}

function s3Body() {
  rememberS3()
  return {
    bucket: document.getElementById("bucket").value.trim(),
    profile: document.getElementById("profile").value.trim(),
    region: document.getElementById("region").value.trim() || "us-east-1",
  }
}

restoreS3()
for (const id of ["bucket", "profile", "region"]) {
  const field = document.getElementById(id)
  field.addEventListener("input", () => {
    state.syncPaused = false
    state.lastSyncError = ""
    rememberS3()
  })
  field.addEventListener("change", rememberS3)
}

document.getElementById("toggle-new").addEventListener("click", () => {
  const form = document.getElementById("new-song")
  form.hidden = !form.hidden
})

document.getElementById("save-song").addEventListener("click", async () => {
  try {
    const song = await api("/api/songs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        songId: document.getElementById("new-id").value.trim(),
        title: document.getElementById("new-title").value.trim(),
        chartKey: document.getElementById("new-chart-key").value.trim() || "C",
        key: document.getElementById("new-key").value.trim() || "C",
        capo: Number(document.getElementById("new-capo").value || 0),
        chordSheet: document.getElementById("new-sheet").value,
      }),
    })
    await loadSongs()
    document.getElementById("song-select").value = song.song.songId
    document.getElementById("new-song").hidden = true
    applySong("song-select")
    toast("Saved the song.")
  } catch (error) {
    toast(error.message, true)
  }
})

function applySong(selectId) {
  const song = currentSong(selectId)
  if (selectId === "song-select") {
    document.getElementById("song-key").value = song ? (song.key || "C") : ""
    document.getElementById("song-capo").value = song && song.capo != null ? song.capo : 0
    state.page = 0
    refreshChart().catch((error) => toast(error.message, true))
  }
  if (selectId === "import-song") {
    state.importPage = 0
    state.importChart = song ? { pages: song.pages || [], chords: song.chords || [], key: song.key } : { pages: [] }
    renderChart(document.getElementById("chart-import"), state.importChart, 0, false)
  }
}

document.getElementById("song-select").addEventListener("change", () => applySong("song-select"))
document.getElementById("import-song").addEventListener("change", () => applySong("import-song"))
document.getElementById("song-key").addEventListener("change", () => {
  refreshChart().catch((error) => toast(error.message, true))
})

function turn(which, delta, source) {
  const chart = which === "import" ? state.importChart : state.chart
  const key = which === "import" ? "importPage" : "page"
  const before = state[key]
  const next = before + delta
  if (next < 0 || next >= (chart.pages || []).length) return false
  state[key] = next
  const root = document.getElementById(which === "import" ? "chart-import" : "chart-record")
  renderChart(root, chart, next, which === "record" && state.recording)
  const active = which === "import" ? state.importing : state.recording
  if (active) {
    active.events.push({
      t: active.stamp(),
      type: "manual-correction",
      direction: delta > 0 ? "next" : "prev",
      source,
      pageBefore: before,
      pageAfter: next,
      page: next,
      receivedAt: Date.now(),
      sentAt: Date.now(),
    })
  }
  return true
}

function markShould(which) {
  const active = which === "import" ? state.importing : state.recording
  if (!active) return
  const page = which === "import" ? state.importPage : state.page
  active.events.push({
    t: active.stamp(),
    type: "should-turn",
    page,
    receivedAt: Date.now(),
    sentAt: Date.now(),
  })
}

document.getElementById("btn-prev").addEventListener("click", () => turn("record", -1, "button"))
document.getElementById("btn-next").addEventListener("click", () => turn("record", 1, "button"))
document.getElementById("btn-should").addEventListener("click", () => markShould("record"))
document.getElementById("btn-import-prev").addEventListener("click", () => turn("import", -1, "button"))
document.getElementById("btn-import-next").addEventListener("click", () => turn("import", 1, "button"))
document.getElementById("btn-import-should").addEventListener("click", () => markShould("import"))

window.addEventListener("keydown", (event) => {
  if (typingTarget(event)) return
  const screen = state.screen
  if (screen !== "record" && screen !== "import" && screen !== "try") return
  if (event.code === "ArrowRight") {
    event.preventDefault()
    if (screen === "try") stepTry(1)
    else turn(screen, 1, "key")
  } else if (event.code === "ArrowLeft") {
    event.preventDefault()
    if (screen === "try") stepTry(-1)
    else turn(screen, -1, "key")
  } else if (event.code === "Space") {
    event.preventDefault()
    if (screen !== "try") markShould(screen)
  }
})

function extFromMime(mime) {
  const text = String(mime || "")
  if (text.includes("webm")) return "webm"
  if (text.includes("mp4") || text.includes("m4a") || text.includes("aac")) return "m4a"
  if (text.includes("ogg")) return "ogg"
  if (text.includes("wav")) return "wav"
  return "webm"
}

function chooseMime() {
  if (typeof MediaRecorder === "undefined") return ""
  if (MediaRecorder.isTypeSupported("audio/webm;codecs=opus")) return "audio/webm;codecs=opus"
  if (MediaRecorder.isTypeSupported("audio/webm")) return "audio/webm"
  return ""
}

async function uploadPart(take, blob, ending) {
  const ext = extFromMime(blob && blob.type)
  const song = take.song
  if (blob && blob.size) {
    const response = await fetch(
      `/api/takes/${encodeURIComponent(song.songId)}/${encodeURIComponent(take.sessionId)}/parts/${take.part}/audio?ext=${ext}`,
      { method: "PUT", headers: { "Content-Type": "application/octet-stream" }, body: blob },
    )
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.error || "The part did not save.")
    }
  } else if (!take.events.length) {
    return
  }
  await api("/api/takes/chunk", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      songId: song.songId,
      sessionId: take.sessionId,
      recordedAt: take.recordedAt,
      title: song.title || "",
      chartKey: song.chartKey || song.key || "C",
      key: song.soundingKey,
      capo: song.capo,
      part: take.part,
      start: take.chunkStart,
      end: take.stamp(),
      events: take.events,
      finished: ending,
      source: "mic",
      audioExt: blob && blob.size ? ext : "",
      userAgent: navigator.userAgent,
    }),
  })
}

function stopRecorder(recorder, blobs) {
  return new Promise((resolve) => {
    const finish = () => resolve(new Blob(blobs, { type: (recorder && recorder.mimeType) || "audio/webm" }))
    if (!recorder || recorder.state === "inactive") {
      finish()
      return
    }
    recorder.ondataavailable = (event) => { if (event.data && event.data.size) blobs.push(event.data) }
    recorder.onstop = () => finish()
    try { recorder.stop() } catch { finish() }
  })
}

function Recorder(stream, song) {
  this.stream = stream
  this.song = song
  this.sessionId = crypto.randomUUID()
  this.recordedAt = new Date().toISOString()
  this.part = 1
  this.chunkStart = 0
  this.started = performance.now()
  this.events = []
  this.blobs = []
  this.media = null
  this.timer = null
  this.chain = Promise.resolve()
  this.stamp = () => Math.round(performance.now() - this.started)
}

Recorder.prototype.startPiece = function () {
  const mime = chooseMime()
  const recorder = mime ? new MediaRecorder(this.stream, { mimeType: mime }) : new MediaRecorder(this.stream)
  this.blobs = []
  recorder.ondataavailable = (event) => { if (event.data && event.data.size) this.blobs.push(event.data) }
  recorder.start(1000)
  this.media = recorder
  clearTimeout(this.timer)
  this.timer = setTimeout(() => { this.flush(false) }, CHUNK_MS)
}

Recorder.prototype.flush = function (ending) {
  const run = async () => {
    const recorder = this.media
    const blobs = this.blobs
    const events = this.events
    const part = this.part
    const chunkStart = this.chunkStart
    const end = this.stamp()
    this.media = null
    this.blobs = []
    this.events = []
    clearTimeout(this.timer)
    if (!ending) {
      this.part += 1
      this.chunkStart = end
      this.startPiece()
    }
    const blob = await stopRecorder(recorder, blobs)
    if (ending) this.stream.getTracks().forEach((track) => track.stop())
    const snapshot = {
      song: this.song,
      sessionId: this.sessionId,
      recordedAt: this.recordedAt,
      part,
      chunkStart,
      events,
      stamp: () => end,
    }
    try {
      await uploadPart(snapshot, blob, ending)
      document.getElementById("part-label").textContent = ending ? "Saved" : `Part ${this.part}`
    } catch (error) {
      toast(error.message, true)
      throw error
    }
  }
  const next = this.chain.then(run, run)
  this.chain = next.then(() => {}, () => {})
  return next
}

document.getElementById("btn-record").addEventListener("click", async () => {
  const button = document.getElementById("btn-record")
  if (state.recording) {
    button.disabled = true
    try {
      await state.recording.flush(true)
      state.recording = null
      button.setAttribute("aria-pressed", "false")
      button.textContent = "Record"
      document.getElementById("elapsed").textContent = "0:00"
      renderChart(document.getElementById("chart-record"), state.chart, state.page, false)
      toast("Take saved into the local dataset.")
    } catch (error) {
      toast(error.message, true)
    } finally {
      button.disabled = false
    }
    return
  }
  const song = currentSong("song-select")
  if (!song) {
    toast("Choose a song first.", true)
    return
  }
  if (!(state.chart.pages || []).length) {
    toast("This song has no chart pages yet.", true)
    return
  }
  let stream
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true })
  } catch {
    toast("The mic is blocked.", true)
    return
  }
  const take = new Recorder(stream, {
    songId: song.songId,
    title: song.title || "",
    chartKey: song.chartKey || song.key || "C",
    key: song.key || "C",
    soundingKey: document.getElementById("song-key").value.trim() || song.key || "C",
    capo: Number(document.getElementById("song-capo").value || 0),
  })
  state.recording = take
  take.startPiece()
  button.setAttribute("aria-pressed", "true")
  button.textContent = "Stop"
  document.getElementById("part-label").textContent = "Part 1"
  renderChart(document.getElementById("chart-record"), state.chart, state.page, true)
  meter(stream)
})

function meter(stream) {
  const AudioCtx = window.AudioContext || window.webkitAudioContext
  if (!AudioCtx) return
  const context = new AudioCtx()
  const source = context.createMediaStreamSource(stream)
  const analyser = context.createAnalyser()
  analyser.fftSize = 256
  source.connect(analyser)
  const data = new Uint8Array(analyser.fftSize)
  const bar = document.getElementById("meter")
  const tick = () => {
    if (!state.recording) {
      bar.style.width = "0"
      context.close()
      return
    }
    analyser.getByteTimeDomainData(data)
    let peak = 0
    for (const value of data) peak = Math.max(peak, Math.abs(value - 128))
    bar.style.width = `${Math.min(100, peak / 128 * 100)}%`
    requestAnimationFrame(tick)
  }
  tick()
}

setInterval(() => {
  if (!state.recording) return
  document.getElementById("elapsed").textContent = clock(state.recording.stamp())
}, 250)

document.getElementById("import-file").addEventListener("change", () => {
  const file = document.getElementById("import-file").files[0]
  const audio = document.getElementById("import-audio")
  if (state.importing && state.importing.url) URL.revokeObjectURL(state.importing.url)
  if (!file) {
    state.importing = null
    audio.removeAttribute("src")
    return
  }
  const url = URL.createObjectURL(file)
  audio.src = url
  state.importPage = 0
  state.importing = {
    file,
    url,
    events: [],
    stamp: () => Math.round((audio.currentTime || 0) * 1000),
  }
  renderChart(document.getElementById("chart-import"), state.importChart, 0, true)
})

document.getElementById("import-audio").addEventListener("timeupdate", () => {
  const audio = document.getElementById("import-audio")
  document.getElementById("import-clock").textContent = clock(audio.currentTime * 1000)
})

document.getElementById("btn-import-save").addEventListener("click", async () => {
  const song = currentSong("import-song")
  const importing = state.importing
  if (!song || !importing) {
    toast("Choose a song and an audio file.", true)
    return
  }
  const audio = document.getElementById("import-audio")
  const duration = Number.isFinite(audio.duration) ? Math.round(audio.duration * 1000) : 0
  const end = Math.max(duration, ...importing.events.map((event) => event.t), 0)
  const ext = (importing.file.name.split(".").pop() || "wav").toLowerCase()
  const sessionId = crypto.randomUUID()
  const recordedAt = new Date().toISOString()
  try {
    const response = await fetch(
      `/api/takes/${encodeURIComponent(song.songId)}/${encodeURIComponent(sessionId)}/parts/1/audio?ext=${encodeURIComponent(ext)}`,
      { method: "PUT", headers: { "Content-Type": "application/octet-stream" }, body: importing.file },
    )
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.error || "The audio did not save.")
    }
    await api("/api/takes/chunk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        songId: song.songId,
        sessionId,
        recordedAt,
        title: song.title || "",
        key: song.key || "C",
        chartKey: song.chartKey || song.key || "C",
        capo: song.capo || 0,
        part: 1,
        start: 0,
        end,
        events: importing.events,
        finished: true,
        source: "import",
        audioExt: ext,
        userAgent: navigator.userAgent,
      }),
    })
    toast("Imported take saved.")
    importing.events = []
  } catch (error) {
    toast(error.message, true)
  }
})

async function loadTakes() {
  const songId = document.getElementById("library-song").value
  const payload = await api(songId ? `/api/takes?songId=${encodeURIComponent(songId)}` : "/api/takes")
  state.takes = payload.takes || []
  const rows = state.takes.map((take) => `
    <tr data-id="${esc(take.id)}" class="${state.selectedTake && state.selectedTake.id === take.id ? "picked" : ""}">
      <td>${esc(take.title || take.sessionId)}<br><span class="meta">${esc(take.sessionId)}</span></td>
      <td>${esc(clock(take.durationMs))}</td>
      <td>${esc(take.taps)}</td>
      <td>${esc(take.key || "")}</td>
      <td>${take.capo == null ? "" : esc(take.capo)}</td>
      <td>${esc(take.source || "")}${take.excluded ? " · out" : ""}</td>
      <td>${esc((take.tags || []).join(", "))}</td>
      <td><button type="button" class="texty delete-take" data-id="${esc(take.id)}">Delete</button></td>
    </tr>`)
  document.getElementById("take-rows").innerHTML = rows.join("") || `<tr><td colspan="8">No takes yet.</td></tr>`
  const hidden = Number(payload.hidden || 0)
  document.getElementById("hidden-note").textContent = hidden
    ? `${hidden} short or tapless take${hidden === 1 ? "" : "s"} hidden`
    : ""
  for (const row of document.querySelectorAll("#take-rows tr[data-id]")) {
    row.addEventListener("click", (event) => {
      if (event.target.closest(".delete-take")) return
      openTake(row.dataset.id)
    })
  }
  for (const button of document.querySelectorAll(".delete-take")) {
    button.addEventListener("click", () => deleteTake(button.dataset.id))
  }
}

async function deleteTake(id) {
  const subject = state.takes.find((item) => item.id === id) || (state.selectedTake && state.selectedTake.id === id ? state.selectedTake : null)
  if (!subject) return
  const name = subject.title || subject.songId
  const ok = window.confirm(`Delete ${name} (${subject.sessionId})? The S3 recording moves to follow-recordings-trash/ and this Mac drops its copy.`)
  if (!ok) return
  try {
    await api(`/api/takes/${encodeURIComponent(subject.songId)}/${encodeURIComponent(subject.sessionId)}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...s3Body(), confirm: true }),
    })
    if (state.selectedTake && state.selectedTake.id === subject.id) {
      state.selectedTake = null
      document.getElementById("detail-body").hidden = true
      document.getElementById("detail-empty").hidden = false
    }
    toast("Moved to S3 trash and removed from this Mac.")
    await loadSongs()
    await loadTakes()
  } catch (error) {
    toast(error.message, true)
  }
}

document.getElementById("library-song").addEventListener("change", () => {
  loadTakes().catch((error) => toast(error.message, true))
})

async function openTake(id) {
  const brief = state.takes.find((take) => take.id === id)
  if (!brief) return
  const payload = await api(`/api/takes/${encodeURIComponent(brief.songId)}/${encodeURIComponent(brief.sessionId)}`)
  state.selectedTake = payload.take
  document.getElementById("detail-empty").hidden = true
  document.getElementById("detail-body").hidden = false
  document.getElementById("detail-title").textContent = `${payload.take.title || payload.take.songId} · ${payload.take.key || ""} capo ${payload.take.capo ?? 0}`
  document.getElementById("tag-input").value = (payload.take.tags || []).join(", ")
  document.getElementById("exclude-check").checked = Boolean(payload.take.excluded)
  document.getElementById("preview-knobs").textContent = ""
  document.getElementById("preview-audio").hidden = true
  await loadTakes()
  const audio = document.getElementById("detail-audio")
  try {
    const response = await fetch(`/api/takes/${encodeURIComponent(brief.songId)}/${encodeURIComponent(brief.sessionId)}/mix.wav`)
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.error || "Could not mix this take.")
    }
    const blob = await response.blob()
    if (audio.dataset.url) URL.revokeObjectURL(audio.dataset.url)
    audio.dataset.url = URL.createObjectURL(blob)
    audio.src = audio.dataset.url
  } catch (error) {
    const part = (payload.take.audio || [])[0]
    if (part) {
      audio.src = `/api/takes/${encodeURIComponent(brief.songId)}/${encodeURIComponent(brief.sessionId)}/audio/${encodeURIComponent(part.name)}`
    }
    toast(error.message, true)
  }
  drawTimeline()
  audio.ontimeupdate = drawTimeline
  audio.onloadedmetadata = drawTimeline
}

function drawTimeline() {
  const take = state.selectedTake
  const host = document.getElementById("timeline")
  const audio = document.getElementById("detail-audio")
  if (!take) return
  const duration = (audio.duration && Number.isFinite(audio.duration) ? audio.duration * 1000 : take.durationMs) || 1
  const marks = (take.tapTimesMs || []).map((time) =>
    `<i class="mark" style="left:${Math.min(100, time / duration * 100)}%"></i>`
  ).join("")
  const head = audio.currentTime ? audio.currentTime * 1000 / duration * 100 : 0
  host.innerHTML = `${marks}<i class="playhead" style="left:${Math.min(100, head)}%"></i>`
}

document.getElementById("timeline").addEventListener("click", (event) => {
  const audio = document.getElementById("detail-audio")
  const rect = event.currentTarget.getBoundingClientRect()
  if (!audio.duration) return
  audio.currentTime = Math.max(0, (event.clientX - rect.left) / rect.width) * audio.duration
})

document.getElementById("btn-delete").addEventListener("click", () => {
  if (state.selectedTake) deleteTake(state.selectedTake.id)
})

document.getElementById("btn-notes").addEventListener("click", async () => {
  const take = state.selectedTake
  if (!take) return
  const tags = document.getElementById("tag-input").value.split(",").map((tag) => tag.trim()).filter(Boolean)
  try {
    await api(`/api/takes/${encodeURIComponent(take.songId)}/${encodeURIComponent(take.sessionId)}/notes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tags, excluded: document.getElementById("exclude-check").checked }),
    })
    toast(document.getElementById("exclude-check").checked ? "Excluded from the dataset." : "Notes saved.")
    await loadTakes()
  } catch (error) {
    toast(error.message, true)
  }
})

document.getElementById("btn-augment").addEventListener("click", async () => {
  const take = state.selectedTake
  if (!take) return
  try {
    const preview = await api(`/api/takes/${encodeURIComponent(take.songId)}/${encodeURIComponent(take.sessionId)}/preview`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seed: Math.floor(Math.random() * 100000) }),
    })
    const knobs = preview.knobs || {}
    document.getElementById("preview-knobs").textContent =
      `tempo ${knobs.tempo} · pitch ${knobs.semitones} st · gain ${knobs.gainDb} dB · ${knobs.noise} noise at ${knobs.snrDb} dB SNR`
    const bytes = Uint8Array.from(atob(preview.wavBase64), (ch) => ch.charCodeAt(0))
    const audio = document.getElementById("preview-audio")
    if (audio.dataset.url) URL.revokeObjectURL(audio.dataset.url)
    audio.dataset.url = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }))
    audio.src = audio.dataset.url
    audio.hidden = false
    audio.play().catch(() => {})
  } catch (error) {
    toast(error.message, true)
  }
})

document.getElementById("btn-upload").addEventListener("click", async () => {
  const take = state.selectedTake
  if (!take) {
    toast("Select a take first.", true)
    return
  }
  try {
    const result = await api("/api/s3/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...s3Body(), songId: take.songId, sessionId: take.sessionId }),
    })
    toast(`Uploaded ${result.keys.length} files to ${result.prefix}`)
  } catch (error) {
    toast(error.message, true)
  }
})

document.getElementById("btn-export").addEventListener("click", async () => {
  const songIds = [...document.querySelectorAll("#export-songs input:checked")].map((box) => box.value)
  if (!songIds.length) {
    toast("Check at least one song.", true)
    return
  }
  try {
    await api("/api/s3/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...s3Body(), songIds, mode: document.getElementById("export-mode").value }),
    })
    toast("Export started. The log is on the Train screen.")
    show("train")
  } catch (error) {
    toast(error.message, true)
  }
})

function lastLogLine(text) {
  const lines = String(text || "").split("\n").map((line) => line.trim()).filter(Boolean)
  return lines.length ? lines[lines.length - 1] : ""
}

document.getElementById("btn-refresh").addEventListener("click", async () => {
  const button = document.getElementById("btn-refresh")
  button.disabled = true
  state.syncPaused = false
  state.lastSyncError = ""
  try {
    const payload = await api("/api/s3/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...s3Body(), mode: document.getElementById("export-mode").value }),
    })
    state.refreshId = payload.run.id
    state.refreshOffset = 0
    state.refreshText = ""
    document.getElementById("s3-status").textContent = "Listing follow-recordings/…"
    toast("Refresh started.")
  } catch (error) {
    button.disabled = false
    toast(error.message, true)
  }
})

function setSyncStatus(text) {
  const el = document.getElementById("sync-status")
  if (el) el.textContent = text
}

async function waitRun(runId) {
  let offset = 0
  let text = ""
  const started = Date.now()
  for (;;) {
    const payload = await api(`/api/runs/${encodeURIComponent(runId)}/log?offset=${offset}`)
    text += payload.text || ""
    offset = payload.offset
    if (payload.status && payload.status !== "running") {
      return { status: payload.status, text, error: payload.error }
    }
    if (Date.now() - started > 60 * 60 * 1000) return { status: "failed", text, error: "Sync timed out." }
    await new Promise((resolve) => setTimeout(resolve, 1000))
  }
}

async function autoSync() {
  if (state.screen !== "library") return
  if (!document.getElementById("bucket").value.trim()) return
  if (state.syncBusy || state.syncPaused) return
  state.syncBusy = true
  setSyncStatus("Syncing…")
  try {
    const payload = await api("/api/s3/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...s3Body(), mode: document.getElementById("export-mode").value }),
    })
    if (payload.busy) {
      setSyncStatus("Sync waiting on another job")
      return
    }
    const result = await waitRun(payload.run.id)
    const line = lastLogLine(result.text) || result.error || ""
    if (result.status === "done") {
      state.lastSyncError = ""
      const when = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
      setSyncStatus(`Last synced ${when}`)
      await loadSongs()
      if (state.screen === "library") await loadTakes()
    } else {
      setSyncStatus(line || "Sync failed.")
      if (line && line !== state.lastSyncError) {
        state.lastSyncError = line
        toast(line, true)
      }
      if (/AccessDenied|ListBucket/i.test(line)) state.syncPaused = true
    }
  } catch (error) {
    if (/already running/i.test(error.message)) {
      setSyncStatus("Sync waiting on another job")
      return
    }
    setSyncStatus(error.message)
    if (error.message !== state.lastSyncError) {
      state.lastSyncError = error.message
      toast(error.message, true)
    }
    if (/AccessDenied|ListBucket/i.test(error.message)) state.syncPaused = true
  } finally {
    state.syncBusy = false
  }
}

async function pollRefresh() {
  if (!state.refreshId) return
  const runId = state.refreshId
  try {
    const payload = await api(`/api/runs/${encodeURIComponent(runId)}/log?offset=${state.refreshOffset || 0}`)
    if (runId !== state.refreshId) return
    if (payload.text) {
      state.refreshText = `${state.refreshText || ""}${payload.text}`
      const line = lastLogLine(state.refreshText)
      if (line) document.getElementById("s3-status").textContent = line
    }
    state.refreshOffset = payload.offset
    const pill = document.getElementById("job-pill")
    if (payload.status === "running") {
      pill.textContent = "Refreshing S3"
      pill.className = "pill live"
      return
    }
    state.refreshId = null
    document.getElementById("btn-refresh").disabled = false
    const line = lastLogLine(state.refreshText)
    if (payload.status === "done") {
      await loadSongs()
      if (state.screen === "library") await loadTakes()
      document.getElementById("s3-status").textContent = line || "Refresh finished."
      toast(line || "Library updated.")
    } else {
      document.getElementById("s3-status").textContent = line || payload.error || "Refresh failed."
      toast(line || payload.error || "Refresh failed.", true)
    }
    pill.textContent = "Idle"
    pill.className = "pill"
  } catch (error) {
    document.getElementById("btn-refresh").disabled = false
    toast(error.message, true)
  }
}

document.getElementById("btn-rebuild").addEventListener("click", async () => {
  try {
    const result = await api("/api/dataset/rebuild", { method: "POST" })
    toast(`Dataset has ${result.takes} takes.`)
  } catch (error) {
    toast(error.message, true)
  }
})

function jobOptions(kind) {
  return {
    kind,
    device: document.getElementById("device").value,
    epochs: Number(document.getElementById("epochs").value || 0),
    batchSize: Number(document.getElementById("batch").value || 0),
    lr: Number(document.getElementById("lr").value || 0),
    holdoutSong: document.getElementById("holdout").value,
    synthetic: document.getElementById("synthetic").checked,
    exportOnnx: document.getElementById("export-onnx").checked,
    scoreAll: document.getElementById("score-all").checked,
    checkpoint: document.getElementById("checkpoint").value,
  }
}

async function startJob(kind) {
  try {
    const payload = await api("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(jobOptions(kind)),
    })
    state.selectedRun = payload.run.id
    state.logOffset = 0
    logGeneration += 1
    document.getElementById("run-log").textContent = ""
    toast("Job started.")
    await loadRuns()
  } catch (error) {
    toast(error.message, true)
  }
}

document.getElementById("btn-train").addEventListener("click", () => startJob("train"))
document.getElementById("btn-eval").addEventListener("click", () => startJob("evaluate"))
document.getElementById("btn-onnx").addEventListener("click", () => startJob("export_onnx"))
document.getElementById("btn-stop").addEventListener("click", async () => {
  const running = state.runs.find((run) => run.status === "running")
  if (!running) return
  try {
    await api(`/api/runs/${encodeURIComponent(running.id)}/stop`, { method: "POST" })
    toast("Stopping.")
  } catch (error) {
    toast(error.message, true)
  }
})

function drawLoss(epochs) {
  const canvas = document.getElementById("loss-chart")
  const ctx = canvas.getContext("2d")
  const width = canvas.width
  const height = canvas.height
  ctx.clearRect(0, 0, width, height)
  ctx.fillStyle = "#100e0c"
  ctx.fillRect(0, 0, width, height)
  if (!epochs || !epochs.length) {
    ctx.fillStyle = "#b4a48e"
    ctx.font = "16px sans-serif"
    ctx.fillText("Loss shows up once the first epoch finishes.", 16, 32)
    return
  }
  const losses = epochs.map((epoch) => epoch.loss)
  const max = Math.max(...losses)
  const min = Math.min(...losses)
  const span = max - min || 1
  ctx.strokeStyle = "#e0b36a"
  ctx.lineWidth = 2
  ctx.beginPath()
  losses.forEach((loss, index) => {
    const x = losses.length === 1 ? width / 2 : (index / (losses.length - 1)) * (width - 24) + 12
    const y = height - 16 - ((loss - min) / span) * (height - 36)
    if (index === 0) ctx.moveTo(x, y)
    else ctx.lineTo(x, y)
  })
  ctx.stroke()
  ctx.fillStyle = "#f4ecdf"
  ctx.font = "14px sans-serif"
  ctx.fillText(`loss ${losses[losses.length - 1].toFixed(4)}`, 12, 20)
}

function scoreLine(card) {
  if (!card) return ""
  const lead = card.median_lead_sec == null ? "n/a" : Number(card.median_lead_sec).toFixed(3)
  const score = card.mean_score == null ? "n/a" : Number(card.mean_score).toFixed(3)
  return `matched ${card.matched ?? "?"} / ${card.expected ?? "?"} · missed ${card.missed ?? "?"} · false ${card.false_turns ?? "?"} · lead ${lead}s · score ${score}`
}

function renderRuns() {
  const host = document.getElementById("run-list")
  if (!state.runs.length) {
    host.innerHTML = `<p class="hint">No jobs yet.</p>`
    return
  }
  host.innerHTML = state.runs.map((run) => {
    const epochs = (run.metrics && run.metrics.epochs) || []
    const last = epochs.length ? `epoch ${epochs[epochs.length - 1].epoch}/${epochs[epochs.length - 1].epochs} loss ${epochs[epochs.length - 1].loss.toFixed(4)}` : ""
    return `<div class="run ${state.selectedRun === run.id ? "selected" : ""}" data-id="${esc(run.id)}">
      <input type="checkbox" data-compare="${esc(run.id)}" ${state.compare.has(run.id) ? "checked" : ""}>
      <span><strong>${esc(run.kind)}</strong> ${esc(run.status)}<br><span class="meta">${esc(run.started || "")} ${esc(last)}</span><br><span class="meta">${esc(scoreLine(run.scorecard))}</span></span>
      <span class="meta">${esc(run.id)}</span>
    </div>`
  }).join("")
  for (const row of host.querySelectorAll(".run")) {
    row.addEventListener("click", (event) => {
      if (event.target.matches("input")) return
      state.selectedRun = row.dataset.id
      state.logOffset = 0
      logGeneration += 1
      document.getElementById("run-log").textContent = ""
      renderRuns()
      pollLog()
    })
  }
  for (const box of host.querySelectorAll("input[data-compare]")) {
    box.addEventListener("change", () => {
      if (box.checked) state.compare.add(box.dataset.compare)
      else state.compare.delete(box.dataset.compare)
      renderCompare()
    })
  }
  const running = state.runs.find((run) => run.status === "running")
  document.getElementById("btn-stop").hidden = !running
  const pill = document.getElementById("job-pill")
  if (running) {
    const epochs = (running.metrics && running.metrics.epochs) || []
    const last = epochs.length ? ` · epoch ${epochs[epochs.length - 1].epoch}/${epochs[epochs.length - 1].epochs}` : ""
    pill.textContent = `${running.kind}${last}`
    pill.className = "pill live"
  } else {
    pill.textContent = "Idle"
    pill.className = "pill"
  }
}

function renderCompare() {
  const ids = [...state.compare]
  const host = document.getElementById("compare")
  const chosen = state.runs.filter((run) => ids.includes(run.id))
  if (chosen.length < 2) {
    host.hidden = true
    return
  }
  host.hidden = false
  const fields = [
    ["status", (run) => run.status],
    ["device", (run) => (run.options || {}).device || ""],
    ["epochs", (run) => (run.options || {}).epochs || ""],
    ["holdout", (run) => (run.options || {}).holdoutSong || ""],
    ["matched", (run) => run.scorecard ? `${run.scorecard.matched} / ${run.scorecard.expected}` : ""],
    ["missed", (run) => run.scorecard ? run.scorecard.missed : ""],
    ["false turns", (run) => run.scorecard ? run.scorecard.false_turns : ""],
    ["median lead", (run) => run.scorecard && run.scorecard.median_lead_sec != null ? Number(run.scorecard.median_lead_sec).toFixed(3) : ""],
    ["mean score", (run) => run.scorecard && run.scorecard.mean_score != null ? Number(run.scorecard.mean_score).toFixed(3) : ""],
  ]
  const head = chosen.map((run) => `<th>${esc(run.kind)} ${esc(run.id.slice(-6))}</th>`).join("")
  const body = fields.map(([label, read]) =>
    `<tr><th>${esc(label)}</th>${chosen.map((run) => `<td>${esc(read(run))}</td>`).join("")}</tr>`
  ).join("")
  host.innerHTML = `<table class="compare"><thead><tr><th></th>${head}</tr></thead><tbody>${body}</tbody></table>`
}

async function loadRuns() {
  const payload = await api("/api/runs")
  state.runs = payload.runs || []
  if (!state.selectedRun && state.runs.length) state.selectedRun = state.runs[0].id
  renderRuns()
  renderCompare()
  const selected = state.runs.find((run) => run.id === state.selectedRun)
  if (selected) drawLoss((selected.metrics && selected.metrics.epochs) || [])
}

let logGeneration = 0

async function pollLog() {
  if (!state.selectedRun) return
  const generation = logGeneration
  const runId = state.selectedRun
  try {
    const payload = await api(`/api/runs/${encodeURIComponent(runId)}/log?offset=${state.logOffset}`)
    if (generation !== logGeneration || runId !== state.selectedRun) return
    if (payload.text) {
      const log = document.getElementById("run-log")
      log.textContent += payload.text
      log.scrollTop = log.scrollHeight
    }
    state.logOffset = payload.offset
    drawLoss((payload.metrics && payload.metrics.epochs) || [])
    await loadRuns()
  } catch (error) {
    if (state.screen === "train") toast(error.message, true)
  }
}

async function loadModels() {
  const payload = await api("/api/models")
  state.models = payload.models || []
  const options = [`<option value="">Choose a checkpoint or ONNX file</option>`]
  for (const model of state.models) {
    options.push(`<option value="${esc(model.path)}">${esc(model.path)}</option>`)
  }
  const html = options.join("")
  const checkpoint = document.getElementById("checkpoint")
  const previous = checkpoint.value
  checkpoint.innerHTML = html
  document.getElementById("try-model").innerHTML = html
  if ([...checkpoint.options].some((option) => option.value === previous)) checkpoint.value = previous
}

function fillTryTakes() {
  const select = document.getElementById("try-take")
  const current = select.value
  api("/api/takes").then((payload) => {
    state.takes = payload.takes || []
    const options = [`<option value="">Choose a take</option>`]
    for (const take of state.takes) {
      options.push(`<option value="${esc(take.id)}">${esc(take.title || take.songId)} · ${esc(clock(take.durationMs))} · ${esc(take.taps)} taps</option>`)
    }
    select.innerHTML = options.join("")
    if ([...select.options].some((option) => option.value === current)) select.value = current
  }).catch((error) => toast(error.message, true))
}

function pageAt(events, time) {
  let page = 0
  const first = (events || []).find((event) => event.type !== "should-turn")
  if (first && first.pageBefore != null) page = first.pageBefore
  else if (first && first.type === "auto-turn" && first.page != null) page = Math.max(0, first.page - 1)
  for (const event of events || []) {
    if (event.t > time) break
    if (event.type === "should-turn") continue
    if (event.pageAfter != null) page = event.pageAfter
    else if (event.page != null) page = event.page
  }
  return page
}

function showProb(value) {
  const number = Math.max(0, Math.min(1, Number(value) || 0))
  document.getElementById("try-prob").textContent = number.toFixed(2)
  document.getElementById("try-fill").style.width = `${number * 100}%`
}

function drawTrace(probs, index) {
  const canvas = document.getElementById("try-trace")
  const ctx = canvas.getContext("2d")
  ctx.clearRect(0, 0, canvas.width, canvas.height)
  ctx.fillStyle = "#100e0c"
  ctx.fillRect(0, 0, canvas.width, canvas.height)
  if (!probs || !probs.length) return
  ctx.beginPath()
  probs.forEach((prob, i) => {
    const x = (i / Math.max(1, probs.length - 1)) * canvas.width
    const y = canvas.height - 4 - prob * (canvas.height - 8)
    if (i === 0) ctx.moveTo(x, y)
    else ctx.lineTo(x, y)
  })
  ctx.strokeStyle = "#e0b36a"
  ctx.stroke()
  if (index >= 0) {
    const x = (index / Math.max(1, probs.length - 1)) * canvas.width
    ctx.strokeStyle = "#d4533e"
    ctx.beginPath()
    ctx.moveTo(x, 0)
    ctx.lineTo(x, canvas.height)
    ctx.stroke()
  }
}

document.getElementById("btn-try").addEventListener("click", async () => {
  const model = document.getElementById("try-model").value
  const takeId = document.getElementById("try-take").value
  const take = state.takes.find((item) => item.id === takeId)
  if (!model || !take) {
    toast("Choose a model and a take.", true)
    return
  }
  try {
    const [traced, detail] = await Promise.all([
      api("/api/try", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model, songId: take.songId, sessionId: take.sessionId, device: "cpu" }),
      }),
      api(`/api/takes/${encodeURIComponent(take.songId)}/${encodeURIComponent(take.sessionId)}`),
    ])
    state.tryResult = { traced, take: detail.take }
    state.tryChart = { pages: detail.take.pages || [], chords: detail.take.chords || [], key: detail.take.key }
    state.tryPage = pageAt(detail.take.events, 0)
    renderChart(document.getElementById("chart-try"), state.tryChart, state.tryPage, false)
    const audio = document.getElementById("try-audio")
    const response = await fetch(`/api/takes/${encodeURIComponent(take.songId)}/${encodeURIComponent(take.sessionId)}/mix.wav`)
    if (!response.ok) {
      const body = await response.json().catch(() => ({}))
      throw new Error(body.error || "Could not play this take.")
    }
    const blob = await response.blob()
    if (audio.dataset.url) URL.revokeObjectURL(audio.dataset.url)
    audio.dataset.url = URL.createObjectURL(blob)
    audio.src = audio.dataset.url
    drawTrace(traced.probs, 0)
    showProb(0)
    toast(`Model would turn ${traced.predictedMs.length} time${traced.predictedMs.length === 1 ? "" : "s"}.`)
  } catch (error) {
    toast(error.message, true)
  }
})

function followReplay() {
  const result = state.tryResult
  const audio = document.getElementById("try-audio")
  if (!result || audio.paused || state.live) return
  const time = audio.currentTime * 1000
  const hop = result.traced.hopMs || 100
  const index = Math.max(0, Math.min(result.traced.probs.length - 1, Math.floor(time / hop)))
  showProb(result.traced.probs[index] || 0)
  drawTrace(result.traced.probs, index)
  const recorded = pageAt(result.take.events, time)
  let modelPage = pageAt(result.take.events, 0)
  if (document.getElementById("model-turns").checked) {
    const passed = (result.traced.predictedMs || []).filter((mark) => mark <= time).length
    modelPage = Math.min((state.tryChart.pages || []).length - 1, modelPage + passed)
  } else {
    modelPage = recorded
  }
  if (modelPage !== state.tryPage) {
    state.tryPage = modelPage
    renderChart(document.getElementById("chart-try"), state.tryChart, modelPage, false)
  }
  document.getElementById("try-pages").textContent = `Model page ${modelPage + 1} · recorded page ${recorded + 1}`
  requestAnimationFrame(followReplay)
}

document.getElementById("try-audio").addEventListener("play", () => requestAnimationFrame(followReplay))

function stepTry(delta) {
  const pages = state.tryChart.pages || []
  const next = state.tryPage + delta
  if (next < 0 || next >= pages.length) return
  state.tryPage = next
  renderChart(document.getElementById("chart-try"), state.tryChart, next, Boolean(state.live))
  if (state.live) state.live.page = next
}

function downsample(input, inRate, outRate) {
  if (inRate === outRate) return input
  const ratio = inRate / outRate
  const length = Math.floor(input.length / ratio)
  const out = new Float32Array(length)
  for (let i = 0; i < length; i += 1) {
    const pos = i * ratio
    const index = Math.floor(pos)
    const frac = pos - index
    const a = input[index] || 0
    const b = input[index + 1] || a
    out[i] = a + (b - a) * frac
  }
  return out
}

function floatToI16(input) {
  const out = new Int16Array(input.length)
  for (let i = 0; i < input.length; i += 1) {
    const sample = Math.max(-1, Math.min(1, input[i]))
    out[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff
  }
  return out
}

function bytesToB64(bytes) {
  let binary = ""
  const step = 4096
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode(...bytes.subarray(i, i + step))
  }
  return btoa(binary)
}

document.getElementById("btn-live").addEventListener("click", async () => {
  const button = document.getElementById("btn-live")
  if (state.live) {
    state.live.stop = true
    if (state.live.stream) state.live.stream.getTracks().forEach((track) => track.stop())
    if (state.live.context) state.live.context.close()
    state.live = null
    button.setAttribute("aria-pressed", "false")
    button.textContent = "Live mic"
    return
  }
  const model = document.getElementById("try-model").value
  const song = state.tryChart.pages && state.tryChart.pages.length ? null : currentSong("song-select")
  if (!model) {
    toast("Choose a model first.", true)
    return
  }
  const chartSong = song || { chords: state.tryChart.chords, key: state.tryChart.key, pages: state.tryChart.pages, songId: "" }
  if (!(chartSong.pages || []).length && !(state.tryChart.pages || []).length) {
    const selected = currentSong("song-select")
    if (!selected) {
      toast("Open a song on Record, or run a take, so the chart is on screen.", true)
      return
    }
    state.tryChart = { pages: selected.pages || [], chords: selected.chords || [], key: selected.key, songId: selected.songId }
    state.tryPage = 0
    renderChart(document.getElementById("chart-try"), state.tryChart, 0, true)
  }
  let stream
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true })
  } catch {
    toast("The mic is blocked.", true)
    return
  }
  const AudioCtx = window.AudioContext || window.webkitAudioContext
  const context = new AudioCtx()
  const source = context.createMediaStreamSource(stream)
  const processor = context.createScriptProcessor(4096, 1, 1)
  const mute = context.createGain()
  mute.gain.value = 0
  const live = {
    stop: false,
    stream,
    context,
    token: crypto.randomUUID(),
    page: state.tryPage,
    reset: true,
    lastMark: 0,
    pending: [],
    songId: (state.tryChart && state.tryChart.songId) || (currentSong("song-select") || {}).songId || "",
    busy: false,
  }
  state.live = live
  processor.onaudioprocess = (event) => {
    if (!state.live || state.live.stop) return
    const down = downsample(event.inputBuffer.getChannelData(0), context.sampleRate, 16000)
    live.pending.push(floatToI16(down))
  }
  source.connect(processor)
  processor.connect(mute)
  mute.connect(context.destination)
  button.setAttribute("aria-pressed", "true")
  button.textContent = "Stop mic"
  renderChart(document.getElementById("chart-try"), state.tryChart, state.tryPage, true)
  const pump = async () => {
    while (state.live === live && !live.stop) {
      await new Promise((resolve) => setTimeout(resolve, 220))
      if (live.busy || !live.pending.length) continue
      const parts = live.pending.splice(0, live.pending.length)
      const length = parts.reduce((sum, part) => sum + part.length, 0)
      const joined = new Int16Array(length)
      let offset = 0
      for (const part of parts) {
        joined.set(part, offset)
        offset += part.length
      }
      const bytes = new Uint8Array(joined.buffer)
      live.busy = true
      try {
        const result = await api("/api/try/live", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            token: live.token,
            model,
            songId: live.songId,
            page: state.tryPage,
            pcm: bytesToB64(bytes),
            sampleRate: 16000,
            reset: live.reset,
            device: "cpu",
            key: state.tryChart.key || "C",
            chords: state.tryChart.chords || [],
          }),
        })
        live.reset = false
        showProb(result.latest)
        drawTrace(result.probs || [], (result.probs || []).length - 1)
        const marks = result.predictedMs || []
        const newest = marks.length ? marks[marks.length - 1] : 0
        if (document.getElementById("model-turns").checked && newest > live.lastMark) {
          live.lastMark = newest
          stepTry(1)
        }
      } catch (error) {
        toast(error.message, true)
      } finally {
        live.busy = false
      }
    }
  }
  pump()
})

for (const button of document.querySelectorAll(".rail button")) {
  button.addEventListener("click", () => show(button.dataset.screen))
}

setInterval(() => {
  const running = state.runs.some((run) => run.status === "running")
  if (state.refreshId) pollRefresh().catch(() => {})
  if (running || state.screen === "train") {
    pollLog().catch(() => {})
  }
}, 1000)

setInterval(() => { autoSync().catch(() => {}) }, 30000)

loadSongs().then(() => {
  if (state.songs.length) {
    document.getElementById("song-select").value = state.songs[0].songId
    document.getElementById("import-song").value = state.songs[0].songId
    applySong("song-select")
    applySong("import-song")
  } else {
    refreshChart()
  }
  const initial = new URLSearchParams(location.search).get("screen")
  if (["record", "import", "library", "train", "try"].includes(initial)) show(initial)
}).catch((error) => toast(error.message, true))
loadConfig().catch((error) => toast(error.message, true))
loadRuns().catch(() => {})
renderChart(document.getElementById("chart-record"), state.chart, 0, false)
renderChart(document.getElementById("chart-import"), state.importChart, 0, false)
renderChart(document.getElementById("chart-try"), state.tryChart, 0, false)
