"use strict";

const origin = window.experimentOrigin;
const feedNames = ["camera-1", "camera-2"];
const maxAttempts = 16;

function marker(context, video) {
  context.drawImage(video, 24, 24, 16, 16, 0, 0, 1, 1);
  const [red, green, blue] = context.getImageData(0, 0, 1, 1).data;
  if (red > 150 && green > 150 && blue < 120) return "yellow";
  if (red > 150 && green < 120 && blue < 120) return "red";
  if (green > 150 && red < 120 && blue < 120) return "green";
  if (blue > 150 && green < 120 && red < 120) return "blue";
  return "unknown";
}

function waitForIce(peer, signal) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => done(new Error("ICE timeout")), 1200);
    const aborted = () => done(new Error("connection canceled"));
    const changed = () => {
      if (peer.iceGatheringState === "complete") done();
    };
    function done(error) {
      clearTimeout(timer);
      peer.removeEventListener("icegatheringstatechange", changed);
      signal.removeEventListener("abort", aborted);
      if (error) reject(error);
      else resolve();
    }
    peer.addEventListener("icegatheringstatechange", changed);
    signal.addEventListener("abort", aborted, { once: true });
  });
}

function openFeed(name) {
  const section = document.getElementById(name);
  const video = section.querySelector("video");
  const indicator = section.querySelector("p");
  const pixel = document.createElement("canvas");
  pixel.width = pixel.height = 1;
  const context = pixel.getContext("2d", { willReadFrequently: true });
  const state = { first: null, last: null, frames: 0, presented: 0, width: 0, height: 0, maxGap: 0,
    marker: null, transitions: [], markerFrames: {}, retries: 0 };
  let attempt = null;
  let tries = 0;
  let retryTimer;
  let stopped = false;

  function note(event, now = performance.now()) {
    if (state.transitions.length === 96) state.transitions.shift();
    state.transitions.push({ event, at: now });
  }

  function status(message) {
    if (indicator.textContent === message) return;
    indicator.textContent = message;
    note(message);
  }

  function deleteSession(location) {
    if (location) return fetch(location, { method: "DELETE", signal: AbortSignal.timeout(1000) }).catch(() => {});
    return Promise.resolve();
  }

  function closeAttempt() {
    if (!attempt) return Promise.resolve();
    const current = attempt;
    attempt = null;
    current.abort.abort();
    clearTimeout(current.timeout);
    if (current.callback != null) video.cancelVideoFrameCallback(current.callback);
    current.peer.close();
    video.srcObject = null;
    return deleteSession(current.location);
  }

  function retry(current) {
    if (stopped || attempt !== current) return;
    closeAttempt();
    if (tries >= maxAttempts) return status("Unavailable");
    status("Reconnecting");
    state.retries += 1;
    retryTimer = setTimeout(start, Math.min(tries * 180, 900));
  }

  function arm(current, ms) {
    clearTimeout(current.timeout);
    current.timeout = setTimeout(() => retry(current), ms);
  }

  async function start() {
    if (stopped) return;
    tries += 1;
    const peer = new RTCPeerConnection({ iceServers: [] });
    const current = { peer, abort: new AbortController(), callback: null, location: null,
      presented: null, markerAt: -Infinity };
    attempt = current;
    arm(current, 4000);
    function frame(now, metadata) {
      if (attempt !== current) return;
      // Read the marker at the first frame of every peer and periodically
      // thereafter. Avoid a GPU-to-CPU readback on every 1080p frame.
      const color = now - current.markerAt >= 1000 ? marker(context, video) : state.marker;
      if (now - current.markerAt >= 1000) current.markerAt = now;
      if (state.first === null) state.first = now;
      if (state.last !== null) state.maxGap = Math.max(state.maxGap, now - state.last);
      if (color !== state.marker) note(color, now);
      state.marker = color;
      state.markerFrames[color] = (state.markerFrames[color] || 0) + 1;
      state.last = now;
      state.width = video.videoWidth;
      state.height = video.videoHeight;
      state.frames += 1;
      state.presented += current.presented === null ? 1 : metadata.presentedFrames - current.presented;
      current.presented = metadata.presentedFrames;
      tries = 0;
      status("Live");
      arm(current, 1500);
      current.callback = video.requestVideoFrameCallback(frame);
    }
    peer.ontrack = ({ track }) => {
      if (attempt !== current || track.kind !== "video") return;
      video.srcObject = new MediaStream([track]);
      current.callback = video.requestVideoFrameCallback(frame);
      video.play().catch(() => retry(current));
    };
    peer.onconnectionstatechange = () => {
      if (["failed", "disconnected"].includes(peer.connectionState)) retry(current);
    };
    try {
      peer.addTransceiver("video", { direction: "recvonly" });
      await peer.setLocalDescription(await peer.createOffer());
      await waitForIce(peer, current.abort.signal);
      const endpoint = `${origin}/${name}/whep`;
      // The relay accepts an active TCP peer. Do not advertise Chromium's
      // auxiliary UDP candidates or any client interface outside loopback.
      const offer = peer.localDescription.sdp.split(/\r?\n/).filter((line) => {
        if (!line.startsWith("a=candidate:")) return true;
        const fields = line.split(" ");
        return fields[2].toLowerCase() === "tcp" && fields[4] === "127.0.0.1";
      }).join("\r\n");
      const response = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/sdp" },
        body: offer, signal: current.abort.signal });
      if (response.status !== 201) throw new Error("WHEP request failed");
      const location = response.headers.get("Location");
      if (!location) throw new Error("missing WHEP session location");
      const resource = new URL(location, endpoint);
      if (resource.origin !== origin || !resource.pathname.startsWith(`/${name}/whep/`)) {
        throw new Error("unexpected WHEP resource");
      }
      current.location = resource.href;
      if (attempt !== current) return deleteSession(current.location);
      const sdp = await response.text();
      const candidates = sdp.split(/\r?\n/).filter((line) => line.startsWith("a=candidate:"));
      if (!candidates.length || candidates.some((line) => {
        const fields = line.split(" ");
        return fields[2].toLowerCase() !== "tcp" || fields[4] !== "127.0.0.1";
      })) {
        throw new Error("non-loopback peer candidate");
      }
      await peer.setRemoteDescription({ type: "answer", sdp });
    } catch {
      retry(current);
    }
  }

  start();
  return {
    state,
    stop() {
      stopped = true;
      clearTimeout(retryTimer);
      status("Closed");
      return closeAttempt();
    },
  };
}

const feeds = Object.fromEntries(feedNames.map((name) => [name, openFeed(name)]));
window.liveTrial = {
  sample() {
    return { timeOrigin: performance.timeOrigin, now: performance.now(),
      feeds: Object.fromEntries(feedNames.map((name) => [name, feeds[name].state])) };
  },
  stop() {
    return Promise.all(feedNames.map((name) => feeds[name].stop()));
  },
};
window.addEventListener("pagehide", () => window.liveTrial.stop());
