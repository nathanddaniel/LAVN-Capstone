"use strict";

const form = document.querySelector("#sign-in");
const token = document.querySelector("#token");
const library = document.querySelector("#library");
const camera = document.querySelector("#camera");
const session = document.querySelector("#session");
const recording = document.querySelector("#recording");
const video = document.querySelector("#video");
const details = document.querySelector("#details");
const status = document.querySelector("#status");
const retry = document.querySelector("#retry");

const sessions = {
  select: session,
  previous: document.querySelector("#session-previous"),
  next: document.querySelector("#session-next"),
  label: "session",
};
const recordings = {
  select: recording,
  previous: document.querySelector("#previous"),
  next: document.querySelector("#next"),
  label: "recording",
};
let revision = 0;
let controller = null;
let retryAction = null;
let selectedMedia = null;

function setStatus(message, action = null) {
  status.textContent = message;
  retryAction = action;
  retry.hidden = action === null;
}

function resetOptions(page) {
  page.items = [];
  page.nextCursor = null;
  page.select.replaceChildren(new Option(`Select a ${page.label}`, ""));
  page.select.disabled = page.previous.disabled = page.next.disabled = true;
}

function resetPage(page) {
  page.cursors = [null];
  resetOptions(page);
}

function clearPlayback() {
  selectedMedia = null;
  video.pause();
  video.removeAttribute("src");
  video.load();
  video.hidden = true;
  details.replaceChildren();
}

function cancelPending() {
  controller?.abort();
  controller = null;
  return ++revision;
}

function requireLogin() {
  cancelPending();
  resetPage(sessions);
  resetPage(recordings);
  camera.replaceChildren();
  clearPlayback();
  library.hidden = true;
  form.hidden = false;
  setStatus("Sign in with the local development token.");
}

async function request(path, options) {
  const response = await fetch(path, { credentials: "same-origin", ...options });
  if (!response.ok) {
    const error = new Error("Request failed");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function requestFailed(error, action) {
  if (error.status === 401) {
    requireLogin();
  } else if (error.status === 403) {
    setStatus("Access to this request was denied.");
  } else if (error.status === 400) {
    setStatus("This page request is invalid. Restart browsing from the first page.", action);
  } else {
    setStatus(error.status === 503 ? "The recording service is temporarily unavailable." : "The request failed.", action);
  }
}

function formatDuration(us) {
  if (us === null) return "Unknown";
  const totalMs = Math.round(us / 1000);
  const hours = Math.floor(totalMs / 3600000);
  const minutes = Math.floor(totalMs / 60000) % 60;
  const seconds = (totalMs % 60000 / 1000).toFixed(3).replace(/\.?0+$/, "");
  return `${hours ? `${hours} h ` : ""}${hours || minutes ? `${minutes} min ` : ""}${seconds} s`;
}

function describe(item) {
  const interval = item.session_media;
  const date = new Date(item.published_utc_us / 1000);
  const published = item.published_utc_us === null ? "Unknown"
    : Number.isNaN(date.valueOf()) ? "Outside browser date range" : date.toISOString();
  const fields = [
    ["Session ID", item.identity.session_id],
    ["Segment sequence", item.identity.segment_seq],
    ["Duration", formatDuration(item.duration_us)],
    ["Session-relative interval", interval
      ? `${formatDuration(interval.start_us)} to ${formatDuration(interval.end_us)}`
      : "Unknown"],
    ["Validation", item.validation],
    ["Capture UTC confidence", item.capture.confidence.replaceAll("_", " ")],
    ["Publication UTC", published],
  ];
  for (const [label, value] of fields) {
    const term = document.createElement("dt");
    const description = document.createElement("dd");
    term.textContent = label;
    description.textContent = value;
    details.append(term, description);
  }
}

function selectRecording() {
  cancelPending();
  clearPlayback();
  const item = recording.value ? recordings.items[Number(recording.value)] : null;
  if (!item) {
    setStatus("Select a recording.");
    return;
  }
  describe(item);
  if (item.validation !== "valid") {
    setStatus(`This recording is unavailable for playback (${item.validation}).`);
    return;
  }
  const id = item.identity;
  const path = "/api/media/" + [id.camera_id, id.session_id, id.segment_seq].map(encodeURIComponent).join("/");
  selectedMedia = path;
  video.hidden = false;
  setStatus("Loading recording…");
  video.src = path;
  video.load();
}

async function loadPage(page, path, optionLabel, onRetry) {
  const version = cancelPending();
  resetOptions(page);
  controller = new AbortController();
  setStatus(`Loading ${page.label}s…`);
  try {
    const query = new URLSearchParams({ limit: "20" });
    if (page.cursors.at(-1) !== null) query.set("cursor", page.cursors.at(-1));
    const data = await request(`${path}?${query}`, { signal: controller.signal });
    if (version !== revision) return;
    page.items = data.items;
    for (const [index, item] of page.items.entries()) {
      page.select.add(new Option(optionLabel(item), String(index)));
    }
    page.nextCursor = data.next_cursor;
    page.previous.disabled = page.cursors.length === 1;
    page.next.disabled = page.nextCursor === null;
    page.select.disabled = page.items.length === 0;
    setStatus(page.items.length ? `Select a ${page.label}.` : `No ${page.label}s on this page.`);
  } catch (error) {
    if (version !== revision) return;
    page.previous.disabled = page.cursors.length === 1;
    requestFailed(error, error.status === 400 ? () => {
      page.cursors = [null];
      onRetry();
    } : onRetry);
  }
}

function browseSessions() {
  resetPage(recordings);
  clearPlayback();
  const path = `/api/cameras/${encodeURIComponent(camera.value)}/sessions`;
  return loadPage(sessions, path, (item) => item.session_id, browseSessions);
}

function browseRecordings() {
  clearPlayback();
  const selected = session.value ? sessions.items[Number(session.value)] : null;
  if (!selected) {
    cancelPending();
    resetPage(recordings);
    setStatus("Select a session.");
    return;
  }
  const path = `/api/cameras/${encodeURIComponent(selected.camera_id)}/sessions/${encodeURIComponent(selected.session_id)}/segments`;
  return loadPage(recordings, path, (item) => {
    const suffix = item.validation === "valid" ? "" : ` (${item.validation})`;
    return `Segment ${item.identity.segment_seq} · ${formatDuration(item.duration_us)}${suffix}`;
  }, browseRecordings);
}

function wirePager(page, browse) {
  page.previous.addEventListener("click", () => {
    if (page.cursors.length <= 1) return;
    page.cursors.pop();
    browse();
  });
  page.next.addEventListener("click", () => {
    if (page.nextCursor === null) return;
    page.cursors.push(page.nextCursor);
    browse();
  });
}

async function openLibrary() {
  const version = cancelPending();
  setStatus("Loading approved cameras…");
  try {
    const data = await request("/api/cameras");
    if (version !== revision) return;
    form.hidden = true;
    library.hidden = false;
    camera.replaceChildren(...data.cameras.map((id) => new Option(id, id)));
    resetPage(sessions);
    await browseSessions();
  } catch (error) {
    if (version === revision) requestFailed(error, openLibrary);
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const secret = token.value;
  token.value = "";
  const version = cancelPending();
  setStatus("Signing in…");
  try {
    await request("/api/session", { method: "POST", headers: { Authorization: `Bearer ${secret}` } });
    if (version === revision) await openLibrary();
  } catch (error) {
    if (version === revision) requestFailed(error, null);
  }
});

camera.addEventListener("change", () => {
  resetPage(sessions);
  browseSessions();
});
session.addEventListener("change", () => {
  resetPage(recordings);
  browseRecordings();
});
recording.addEventListener("change", selectRecording);
wirePager(sessions, browseSessions);
wirePager(recordings, browseRecordings);
retry.addEventListener("click", () => retryAction?.());

video.addEventListener("loadedmetadata", () => {
  if (selectedMedia && video.currentSrc === new URL(selectedMedia, location.href).href) {
    setStatus("Recording ready.");
  }
});
video.addEventListener("error", async () => {
  const path = selectedMedia;
  const version = revision;
  if (path === null || !video.error) return;
  // A native media error does not expose the HTTP status. HEAD uses the same
  // authorization and file checks without fetching another body.
  let mediaStatus;
  try {
    const result = await fetch(path, { method: "HEAD", credentials: "same-origin" });
    mediaStatus = result.status;
  } catch {
    // A network failure still offers a retry of only the current selection.
  }
  if (version !== revision || path !== selectedMedia) return;
  video.hidden = true;
  if (mediaStatus === 401) {
    requireLogin();
  } else if ([403, 404, 409].includes(mediaStatus)) {
    setStatus(mediaStatus === 403 ? "Access to this recording was denied." : "This recording is no longer available.");
  } else {
    setStatus(mediaStatus === 503 ? "Playback is temporarily unavailable." : "The recording could not be played.",
              selectRecording);
  }
});

openLibrary();
