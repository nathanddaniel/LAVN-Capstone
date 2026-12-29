"use strict";

const signIn = document.querySelector("#live-sign-in");
const credential = document.querySelector("#live-token");
const liveStatus = document.querySelector("#live-status");
const feedList = document.querySelector("#feeds");
const page = new AbortController();

function stopViewing(status) {
  window.liveTrial?.stop();
  feedList.replaceChildren();
  signIn.hidden = status !== 401;
  liveStatus.textContent = status === 401 ? "Sign in to view your live cameras."
    : status === 403 ? "Live access was denied." : "Live viewing is unavailable.";
}

async function showFeeds() {
  const response = await fetch("/api/live", { signal: page.signal, credentials: "same-origin" });
  if (!response.ok) return stopViewing(response.status);
  const { cameras } = await response.json();
  if (page.signal.aborted) return;
  window.liveTrial?.stop();
  liveStatus.textContent = cameras.length ? "" : "No live cameras are authorized.";
  signIn.hidden = true;
  feedList.replaceChildren(...cameras.map((name) => {
    const section = document.createElement("section");
    section.id = name;
    const title = document.createElement("h2");
    title.textContent = name;
    const label = document.createElement("p");
    label.setAttribute("role", "status");
    label.textContent = "Connecting";
    const video = document.createElement("video");
    video.muted = video.autoplay = video.playsInline = true;
    video.setAttribute("aria-label", name);
    section.append(title, label, video);
    return section;
  }));
  startLiveTrial(cameras, (name) => `/api/live/${name}/index.m3u8`, stopViewing);
}

signIn.addEventListener("submit", async (event) => {
  event.preventDefault();
  const token = credential.value;
  credential.value = "";
  const button = signIn.querySelector("button");
  button.disabled = true;
  try {
    const response = await fetch("/api/session", {
      method: "POST", headers: { Authorization: `Bearer ${token}` },
      credentials: "same-origin", signal: page.signal,
    });
    if (response.ok) await showFeeds();
    else stopViewing(response.status);
  } catch {
    if (!page.signal.aborted) stopViewing(503);
  } finally {
    button.disabled = false;
  }
});
window.addEventListener("pagehide", () => page.abort());
window.addEventListener("pageshow", (event) => {
  if (event.persisted) window.location.reload();
});
showFeeds().catch(() => { if (!page.signal.aborted) stopViewing(503); });
