"use strict";

const form = document.querySelector("#sign-in");
const token = document.querySelector("#token");
const library = document.querySelector("#library");
const camera = document.querySelector("#camera");
const recording = document.querySelector("#recording");
const previous = document.querySelector("#previous");
const next = document.querySelector("#next");
const video = document.querySelector("#video");
const details = document.querySelector("#details");
const status = document.querySelector("#status");
let cursors = [null];
let nextCursor = null;
let entries = [];
let loadVersion = 0;

async function request(path, options) {
  const response = await fetch(path, { credentials: "same-origin", ...options });
  if (!response.ok) {
    const messages = {
      401: "Enter the local development token.",
      403: "Access to this request was denied.",
      503: "The recording service is busy or unavailable. Try again.",
    };
    throw new Error(messages[response.status] || "The recording request failed.");
  }
  return response.json();
}

function selectRecording() {
  video.removeAttribute("src");
  const item = recording.value ? entries[Number(recording.value)] : null;
  details.textContent = "";
  if (!item) {
    video.load();
    return;
  }
  const id = item.identity;
  const duration = item.duration_us == null ? "Duration unknown" : `${(item.duration_us / 1e6).toFixed(2)} s`;
  const capture = item.capture.confidence === "unknown"
    ? "Capture UTC unknown"
    : `Capture UTC ${item.capture.confidence.replaceAll("_", " ")}`;
  const published = item.published_utc_us == null
    ? "Publication UTC unknown"
    : `Published ${new Date(item.published_utc_us / 1000).toISOString()}`;
  details.textContent = `${duration} · ${capture} · ${published}`;
  video.src = "/api/media/" + [id.camera_id, id.session_id, id.segment_seq].map(encodeURIComponent).join("/");
  video.load();
}

async function loadRecordings() {
  const version = ++loadVersion;
  entries = [];
  recording.replaceChildren(new Option("Select a recording", ""));
  recording.disabled = true;
  previous.disabled = next.disabled = true;
  nextCursor = null;
  selectRecording();
  if (!camera.value) return;
  status.textContent = "Loading recordings…";
  try {
    const query = new URLSearchParams({ limit: "20" });
    if (cursors.at(-1) !== null) query.set("cursor", cursors.at(-1));
    const data = await request(`/api/cameras/${encodeURIComponent(camera.value)}/recordings?${query}`);
    if (version !== loadVersion) return;
    entries = data.items;
    let playable = 0;
    for (const [index, item] of entries.entries()) {
      const option = new Option(`${item.identity.session_id} / ${item.identity.segment_seq}`, String(index));
      if (item.validation !== "valid") {
        option.disabled = true;
        option.textContent += ` (${item.validation})`;
      } else {
        playable += 1;
      }
      recording.add(option);
    }
    nextCursor = data.next_cursor;
    previous.disabled = cursors.length === 1;
    next.disabled = nextCursor === null;
    recording.disabled = playable === 0;
    status.textContent = playable ? "Select a recording to play." : "No playable recordings on this page.";
  } catch (error) {
    if (version !== loadVersion) return;
    previous.disabled = cursors.length === 1;
    status.textContent = error.message;
  }
}

async function openLibrary() {
  const data = await request("/api/cameras");
  form.hidden = true;
  library.hidden = false;
  camera.replaceChildren(...data.cameras.map((id) => new Option(id, id)));
  cursors = [null];
  await loadRecordings();
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const secret = token.value;
  token.value = "";
  try {
    await request("/api/session", { method: "POST", headers: { Authorization: `Bearer ${secret}` } });
    await openLibrary();
  } catch (error) {
    status.textContent = error.message;
  }
});
camera.addEventListener("change", () => {
  cursors = [null];
  loadRecordings();
});
recording.addEventListener("change", selectRecording);
previous.addEventListener("click", () => {
  if (cursors.length > 1) cursors.pop();
  loadRecordings();
});
next.addEventListener("click", () => {
  if (nextCursor !== null) cursors.push(nextCursor);
  loadRecordings();
});
video.addEventListener("loadedmetadata", () => { status.textContent = "Recording ready."; });
video.addEventListener("error", () => {
  if (video.hasAttribute("src")) status.textContent = "The recording could not be played. Reselect it to retry.";
});
openLibrary().catch(() => { status.textContent = "Sign in to browse recordings."; });
