// Drives an installed Chromium against the disposable loopback test server.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";

const { origin, route, token, camera, emptyCamera, firstSession, secondSession } = JSON.parse(readFileSync(0, "utf8"));
const tabs = await (await fetch(`http://127.0.0.1:${process.argv[2]}/json/list`)).json();
const page = tabs.find((tab) => tab.type === "page");
const ws = new WebSocket(page.webSocketDebuggerUrl);
const pending = new Map();
const responses = [];
const requests = [];
let nextId = 1;
await new Promise((resolve, reject) => {
  ws.addEventListener("open", resolve, { once: true });
  ws.addEventListener("error", () => reject(new Error("DevTools connection failed")), { once: true });
});
ws.addEventListener("message", (event) => {
  const msg = JSON.parse(event.data);
  if (msg.id) {
    const result = pending.get(msg.id);
    if (!result) return;
    pending.delete(msg.id);
    if (msg.error) result.reject(new Error("DevTools command failed"));
    else result.resolve(msg.result);
  }
  if (msg.method === "Network.responseReceived" && msg.params.response.url === origin + route) {
    responses.push(msg.params.response.status);
  }
  if (msg.method === "Network.requestWillBeSent" && msg.params.request.url === origin + route) {
    requests.push(msg.params.request.headers);
  }
  if (msg.method === "Fetch.requestPaused") {
    void send("Fetch.fulfillRequest", { requestId: msg.params.requestId, responseCode: 503,
      responseHeaders: [{ name: "Content-Length", value: "0" }], body: "" });
  }
});

async function send(method, params = {}) {
  const id = nextId++;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const result = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (result.exceptionDetails) throw new Error("Page operation failed");
  return result.result.value;
}

async function until(test, label) {
  const end = Date.now() + 7000;
  while (!(await test())) {
    assert.ok(Date.now() < end, label);
    await delay(50);
  }
}

function choose(id, value) {
  return evaluate(`
    (() => {
      const select = document.getElementById(${JSON.stringify(id)});
      select.value = ${JSON.stringify(value)};
      if (select.value !== ${JSON.stringify(value)}) throw new Error("fixture option missing");
      select.dispatchEvent(new Event("change"));
    })()
  `);
}

function shows(selector, text) {
  return evaluate(`document.querySelector(${JSON.stringify(selector)}).textContent.includes(${JSON.stringify(text)})`);
}

function holdResponse(pattern) {
  return evaluate(`
    window.lateReady = false;
    window.lateReleased = false;
    window.originalFetch = window.fetch;
    window.fetch = async (...args) => {
      const result = await window.originalFetch(...args);
      if (!window.lateReady && String(args[0]).includes(${JSON.stringify(pattern)})) {
        const detached = new Response(await result.text(), {status: result.status});
        await new Promise((release) => { window.releaseLate = release; window.lateReady = true; });
        window.lateReleased = true;
        return detached;
      }
      return result;
    };
    true
  `);
}

async function releaseResponse() {
  await evaluate("window.releaseLate(); true");
  await until(() => evaluate("window.lateReleased"), "older response was released");
  await delay(150);
  await evaluate("window.fetch = window.originalFetch; true");
}

async function signIn() {
  await evaluate(`
    document.querySelector('#token').value = ${JSON.stringify(token)};
    document.querySelector('#sign-in').requestSubmit();
    true
  `);
  await until(() => evaluate("!document.querySelector('#library').hidden"), "library opened");
  await until(() => shows("#session", firstSession), "sessions were discoverable after sign-in");
}

try {
  await send("Network.enable");
  await send("Network.setCacheDisabled", { cacheDisabled: true });
  await send("Page.navigate", { url: origin + "/" });
  await until(() => evaluate("Boolean(document.querySelector('#video'))"), "playback page loaded");
  // Let the page finish its initial unauthenticated discovery and player
  // reset before starting our independent unauthorized media request.
  await until(() => shows("#status", "Sign in with the local development token."), "initial sign-in state settled");
  await evaluate(`document.querySelector('#video').src = ${JSON.stringify(route)}; true`);
  await until(() => responses.includes(401), "unauthorized native media request returned 401");
  await evaluate(`
    document.querySelector('#video').removeAttribute('src');
    document.querySelector('#video').load();
    true
  `);
  await signIn();
  await evaluate("document.querySelector('#session-next').click()");
  await until(() => evaluate("document.querySelector('#session').options.length === 2"), "next session page loaded");
  assert.equal(await shows("#session", firstSession), false);
  await evaluate("document.querySelector('#session-previous').click()");
  await until(() => shows("#session", firstSession), "first session page restored");
  await choose("session", "0");
  await until(() => shows("#recording", "Segment 0 · 10 s"), "segments were discoverable after selecting a session");
  await choose("recording", "0");
  assert.ok(await shows("#details", "Session-relative interval"));
  assert.ok(await shows("#details", "4 s to 14 s"));
  assert.ok(await shows("#details", "Capture UTC confidence"));
  await until(() => evaluate("document.querySelector('#video').readyState >= 2"), "H.264 media loaded");
  await evaluate("document.querySelector('#video').play().then(() => true)");
  await until(() => evaluate("document.querySelector('#video').currentTime > 0.25"), "playback advanced");
  const pausedAt = await evaluate("document.querySelector('#video').pause(); document.querySelector('#video').currentTime");
  await delay(250);
  assert.equal(await evaluate("document.querySelector('#video').paused"), true);
  assert.ok(Math.abs(await evaluate("document.querySelector('#video').currentTime") - pausedAt) < 0.05);
  await evaluate("document.querySelector('#video').currentTime = 7; true");
  await until(() => evaluate("!document.querySelector('#video').seeking && document.querySelector('#video').currentTime >= 6.9"),
              "native seek moved the playhead");
  await evaluate("document.querySelector('#video').play().then(() => true)");
  await until(() => evaluate("document.querySelector('#video').currentTime > 7.25"), "playback advanced after seeking");
  const pausedAfterSeek = await evaluate("document.querySelector('#video').pause(); document.querySelector('#video').currentTime");
  const ranges = requests.filter((headers) => Object.keys(headers).some((key) => key.toLowerCase() === "range")).length;
  assert.ok(responses.includes(206), "native media request received HTTP 206");
  console.log(`Chromium H.264 playback paused at ${pausedAt.toFixed(2)} s and resumed past ${pausedAfterSeek.toFixed(2)} s; `
              + `HTTP media statuses ${responses.join(", ")}; ${ranges} range requests observed`);

  await evaluate("document.querySelector('#next').click()");
  await until(() => shows("#recording", "Segment 20 ·"), "next segment page loaded");
  assert.equal(await evaluate("document.querySelector('#video').hasAttribute('src')"), false);
  assert.ok(await shows("#session", firstSession));
  await evaluate("document.querySelector('#previous').click()");
  await until(() => shows("#recording", "Segment 0 ·"), "first segment page restored");

  await holdResponse(`/sessions/${firstSession}/segments?`);
  await choose("session", "0");
  await until(() => evaluate("window.lateReady"), "old segment response was held");
  await choose("session", "1");
  await until(() => shows("#recording", "(unverified)"), "second session loaded");
  await releaseResponse();
  assert.ok(await shows("#recording", "(unverified)"));
  assert.equal(await evaluate("document.querySelector('#recording').options.length"), 2);

  await choose("recording", "0");
  assert.ok(await shows("#status", "unavailable for playback"));
  assert.ok(await shows("#details", secondSession));
  assert.equal(await evaluate("document.querySelector('#video').hasAttribute('src')"), false);
  await choose("camera", emptyCamera);
  await until(() => shows("#status", "No sessions"), "empty camera state shown");
  assert.equal(await evaluate("document.querySelector('#details').textContent"), "");

  // Delay a real, authenticated first-camera response after obtaining its body.
  await holdResponse(`/api/cameras/${camera}/sessions?`);
  await choose("camera", camera);
  await until(() => evaluate("window.lateReady"), "first camera reply was held");
  await choose("camera", emptyCamera);
  await until(() => shows("#status", "No sessions"), "new selection won the race");
  await releaseResponse();
  assert.equal(await shows("#session", firstSession), false);
  assert.ok(await shows("#status", "No sessions"));

  await choose("camera", camera);
  await until(() => shows("#session", firstSession), "first camera sessions restored");
  await choose("session", "0");
  await until(() => shows("#recording", "Segment 0 ·"), "first session segments restored");
  await send("Fetch.enable", { patterns: [{ urlPattern: origin + route }] });
  await choose("recording", "0");
  await until(() => shows("#status", "Playback is temporarily unavailable"), "media 503 was visible");
  assert.equal(await evaluate("document.querySelector('#retry').hidden"), false);
  await send("Fetch.disable");
  await evaluate("document.querySelector('#retry').click()");
  await until(() => evaluate("document.querySelector('#video').readyState >= 2"), "retry loaded media");

  await send("Network.clearBrowserCookies");
  await choose("recording", "1");
  await until(() => evaluate("!document.querySelector('#sign-in').hidden && document.querySelector('#library').hidden"),
              "media 401 required reauthentication");
  assert.equal(await evaluate("document.querySelector('#camera').options.length"), 0);
  assert.equal(await evaluate("document.querySelector('#details').textContent"), "");
  assert.equal(await evaluate("document.querySelector('#video').hasAttribute('src')"), false);
  await signIn();
  console.log("Chromium verified session and segment selection, page boundaries, empty and unavailable states, "
              + "late response rejection, media 503 retry, and media 401 reauthentication.");
} finally {
  ws.send(JSON.stringify({ id: nextId++, method: "Browser.close" }));
  ws.close();
}
