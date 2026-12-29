"use strict";

performance.setResourceTimingBufferSize(4096);
let players = 0;

function marker(context, video) {
  context.drawImage(video, 24, 24, 16, 16, 0, 0, 1, 1);
  const [r, g, b] = context.getImageData(0, 0, 1, 1).data;
  if (r > 150 && g > 150 && b < 120) return "yellow";
  if (r > 150 && g < 120 && b < 120) return "red";
  if (g > 150 && r < 120 && b < 120) return "green";
  if (b > 150 && g < 120 && r < 120) return "blue";
  return "unknown";
}

function channel(name, source, onDenied) {
  const section = document.getElementById(name);
  const video = section.querySelector("video");
  const label = section.querySelector("p");
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 1;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  const state = { first: null, last: null, frames: 0, presented: 0, width: 0, height: 0,
    marker: null, transitions: [], retries: 0 };
  let attempt = null;
  let retryTimer;
  let tries = 0;
  let stopped = false;

  function note(event, at = performance.now()) {
    if (state.transitions.length === 96) state.transitions.shift();
    state.transitions.push({ event, at });
  }

  function status(value) {
    if (label.textContent === value) return;
    label.textContent = value;
    note(value);
  }

  function release() {
    if (!attempt) return;
    const current = attempt;
    attempt = null;
    clearTimeout(current.watchdog);
    if (current.callback !== null) video.cancelVideoFrameCallback(current.callback);
    current.player.destroy();
    players -= 1;
    video.removeAttribute("src");
    video.load();
  }

  function retry(current) {
    if (stopped || current !== attempt) return;
    release();
    if (tries >= 16) return status("Unavailable");
    status("Reconnecting");
    state.retries += 1;
    retryTimer = setTimeout(start, Math.min(150 * tries, 1200));
  }

  function arm(current, ms) {
    clearTimeout(current.watchdog);
    current.watchdog = setTimeout(() => retry(current), ms);
  }

  function start() {
    if (stopped) return;
    tries += 1;
    const player = new Hls({
      lowLatencyMode: true, liveSyncDuration: 1.5, liveMaxLatencyDuration: 4,
      maxLiveSyncPlaybackRate: 1.05, maxBufferLength: 3, backBufferLength: 0,
      ...(onDenied ? { enableWorker: false } : {}),
    });
    const current = { player, callback: null, presented: null, markerAt: -Infinity };
    players += 1;
    attempt = current;
    player.on(Hls.Events.ERROR, (_, error) => {
      if (attempt !== current) return;
      if (onDenied && [401, 403].includes(error.response?.code)) {
        onDenied(error.response.code);
      } else if (error.fatal) retry(current);
    });
    function frame(now, metadata) {
      if (attempt !== current) return;
      if (now - current.markerAt >= 1000) {
        const color = marker(context, video);
        if (state.marker !== color) note(color, now);
        state.marker = color;
        current.markerAt = now;
      }
      if (state.first === null) state.first = now;
      state.last = now;
      state.frames += 1;
      state.presented += current.presented === null ? 1 : metadata.presentedFrames - current.presented;
      current.presented = metadata.presentedFrames;
      state.width = video.videoWidth;
      state.height = video.videoHeight;
      tries = 0;
      status("Live");
      arm(current, 2000);
      current.callback = video.requestVideoFrameCallback(frame);
    }
    current.callback = video.requestVideoFrameCallback(frame);
    player.loadSource(source(name));
    player.attachMedia(video);
    arm(current, 7000);
  }

  if (typeof Hls === "undefined" || !Hls.isSupported()) status("HLS playback unavailable");
  else start();
  return { state, stop() {
    stopped = true;
    clearTimeout(retryTimer);
    release();
    status("Closed");
  } };
}

function startLiveTrial(names, source, onDenied) {
  const feeds = Object.fromEntries(names.map((name) => [name, channel(name, source, onDenied)]));
  window.liveTrial = {
    sample() {
      return { timeOrigin: performance.timeOrigin, now: performance.now(),
        feeds: Object.fromEntries(names.map((name) => [name, feeds[name].state])) };
    },
    runtime() {
      return { version: window.Hls?.version ?? null, supported: window.Hls?.isSupported() ?? false, players,
        native: document.querySelector("video")?.canPlayType("application/vnd.apple.mpegurl") ?? "" };
    },
    async stop() {
      for (const feed of Object.values(feeds)) feed.stop();
    },
  };
}

if (window.experimentOrigin) {
  startLiveTrial(["camera-1", "camera-2"], (name) => `${window.experimentOrigin}/${name}/index.m3u8`);
}
window.addEventListener("pagehide", () => window.liveTrial?.stop());
