"use strict";

const panel = document.querySelector("#notifications");
const statusLine = document.querySelector("#status");
const path = "/api/notification/inbox";
const pollMs = 600;
const failureMs = 800;
let generation = 0;
let timer;
let request;
let stopped = false;

function clear(message, temporarilyUnavailable = false) {
  panel.hidden = true;
  if (temporarilyUnavailable) {
    // Keep only anonymous, empty rows so recovering a snapshot does not create another set of items.
    for (const child of panel.children) {
      delete child.dataset.notification;
      child.textContent = "";
    }
  } else {
    panel.replaceChildren();
  }
  statusLine.textContent = message;
}

function schedule(delay) {
  if (!stopped && !request) {
    clearTimeout(timer);
    timer = setTimeout(refresh, delay);
  }
}

function invalidate(message, pause = false) {
  generation++;
  stopped = pause;
  clearTimeout(timer);
  request?.abort();
  clear(message);
  schedule(0);
}

async function inbox(signal, view) {
  const headers = view ? {"X-Notification-View": view} : {};
  const response = await fetch(path, {headers, signal, cache: "no-store"});
  if (response.status === 401 || response.status === 403) return null;
  const size = Number(response.headers.get("Content-Length"));
  if (!response.ok || !Number.isInteger(size) || size <= 0 || size > 8192) throw Error("Inbox unavailable");
  return response.json();
}

function present(items) {
  if (!Array.isArray(items) || items.length > 8 || items.some(item =>
    !item || typeof item.key !== "string" || !/^[0-9a-f]{32}:confirmed$/.test(item.key) ||
    typeof item.camera !== "string" || item.camera.length < 1 || item.camera.length > 64
  )) throw Error("Invalid inbox");
  const wanted = new Map(items.map(item => [item.key, item.camera]));
  if (wanted.size !== items.length) throw Error("Invalid inbox");
  const existing = new Map();
  const empty = [];
  for (const child of panel.children) {
    if (child.dataset.notification) existing.set(child.dataset.notification, child);
    else empty.push(child);
  }
  for (const [key, child] of existing) {
    if (!wanted.has(key)) child.remove();
  }
  for (const [key, camera] of wanted) {
    const text = `Event confirmed · ${camera}`;
    let child = existing.get(key);
    if (!child) {
      child = empty.shift() || document.createElement("li");
      child.dataset.notification = key;
      child.textContent = text;
      if (!child.isConnected) panel.append(child);
    } else if (child.textContent !== text) {
      child.textContent = text;
    }
  }
  for (const child of empty) child.remove();
  panel.hidden = !wanted.size;
  statusLine.textContent = wanted.size ? "" : "No notifications";
}

async function refresh() {
  const epoch = generation;
  const current = new AbortController();
  request = current;
  let delay = pollMs;
  const deadline = setTimeout(() => current.abort(), 1000);
  try {
    const staged = await inbox(current.signal);
    if (epoch !== generation || current.signal.aborted) return;
    if (!staged) {
      clear("Notification access unavailable");
      delay = failureMs;
      return;
    }
    if (typeof staged.view !== "string" || !/^[A-Za-z0-9_-]{22}$/.test(staged.view)) {
      throw Error("Invalid notification view");
    }
    // Only a fresh result for the same session can replace the visible snapshot.
    const authorized = await inbox(current.signal, staged.view);
    if (epoch !== generation || current.signal.aborted) return;
    if (!authorized) {
      clear("Notification access unavailable");
      delay = failureMs;
    } else if (authorized.view === staged.view) {
      present(authorized.items);
    } else {
      throw Error("Notification session changed");
    }
  } catch {
    if (epoch === generation) {
      clear("Notifications temporarily unavailable", true);
      delay = failureMs;
    }
  } finally {
    if (epoch === generation && current.signal.aborted) {
      clear("Notifications temporarily unavailable", true);
      delay = failureMs;
    }
    clearTimeout(deadline);
    request = undefined;
    schedule(epoch === generation ? delay : 0);
  }
}

addEventListener("notification-session-change", () => invalidate("Checking notifications"));
addEventListener("pagehide", () => invalidate("Checking notifications", true));
addEventListener("pageshow", event => {
  if (event.persisted) invalidate("Checking notifications");
});
schedule(0);
