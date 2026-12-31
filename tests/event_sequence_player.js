"use strict";

const player = document.querySelector("#player");
const coverage = document.querySelector("#coverage");
const play = document.querySelector("#play");
let generation = 0;
let activeVideo;

function clear() {
  if (activeVideo) {
    activeVideo.pause();
    activeVideo.removeAttribute("src");
    activeVideo.load();
    activeVideo.remove();
    activeVideo = undefined;
  }
}

function unavailable(generationAtRequest) {
  if (generationAtRequest !== generation) return;
  generation++;
  clear();
  coverage.textContent = "Event footage unavailable.";
}

function monitor(key, assigned) {
  setTimeout(async () => {
    if (assigned !== generation) return;
    try {
      const response = await fetch("/api/event-sequence/status/" + key, {cache: "no-store"});
      if (!response.ok) return unavailable(assigned);
      if (assigned === generation) monitor(key, assigned);
    } catch {
      unavailable(assigned);
    }
  }, 250);
}

async function advance(key) {
  const assigned = ++generation;
  clear();
  coverage.textContent = "Checking event footage…";
  const started = performance.now();
  try {
    const response = await fetch("/api/event-sequence/advance/" + key, {method: "POST"});
    if (!response.ok) return unavailable(assigned);
    const state = await response.json();
    if (assigned !== generation) return;
    if (state.state === "gap") {
      const explanation = state.gaps.some(gap => gap.reason === "unverified_session_boundary")
        ? "Continuity across recordings is unverified."
        : "Additional footage is unavailable or continuity is unverified.";
      coverage.textContent = "Playback stopped. " + explanation +
        ` Verified footage covers ${state.verified_us / 1_000_000} of ${state.requested_us / 1_000_000} requested seconds.`;
      coverage.dataset.requestedUs = state.requested_us;
      coverage.dataset.verifiedUs = state.verified_us;
      return;
    }
    if (state.state !== "ready") return unavailable(assigned);
    const video = document.createElement("video");
    video.controls = video.muted = video.playsInline = true;
    video.preload = "auto";
    player.append(video);
    activeVideo = video;
    coverage.textContent = "";
    video.addEventListener("error", () => unavailable(assigned), {once: true});
    video.addEventListener("ended", () => {
      if (assigned !== generation) return;
      if (key === "start") void advance(state.key);
      else coverage.textContent = "Selected footage finished.";
    }, {once: true});
    let awaitingFirstFrame = true;
    function position(_, frame) {
      if (assigned !== generation || activeVideo !== video) return;
      const localUs = Math.round(frame.mediaTime * 1_000_000);
      video.dataset.clipPositionUs = state.start_us + localUs;
      video.requestVideoFrameCallback(position);
      if (awaitingFirstFrame) {
        if (localUs !== 0) return unavailable(assigned);
        awaitingFirstFrame = false;
        // Keep each unit paused until Chromium has presented its verified origin.
        void video.play().catch(() => unavailable(assigned));
      }
    }
    video.requestVideoFrameCallback(position);
    video.dataset.key = state.key;
    video.dataset.startUs = state.start_us;
    video.dataset.endUs = state.end_us;
    video.dataset.started = started;
    video.dataset.assignedAt = performance.now();
    // Source assignment happens after the element is configured and observable.
    video.src = "/api/event-sequence/media/" + state.key;
    monitor(state.key, assigned);
  } catch {
    unavailable(assigned);
  }
}

play.addEventListener("click", () => {
  play.disabled = true;
  void advance("start");
}, {once: true});
