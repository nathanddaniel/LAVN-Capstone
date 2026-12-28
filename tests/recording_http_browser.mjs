// Drives an installed Chromium against the disposable loopback test server.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";

const { origin, route, token } = JSON.parse(readFileSync(0, "utf8"));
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

try {
  await send("Network.enable");
  await send("Network.setCacheDisabled", { cacheDisabled: true });
  await send("Page.navigate", { url: origin + "/" });
  await until(() => evaluate("Boolean(document.querySelector('#video'))"), "playback page loaded");
  await evaluate(`document.querySelector('#video').src = ${JSON.stringify(route)}; true`);
  await until(() => responses.includes(401), "unauthorized native media request returned 401");
  await evaluate(`
    document.querySelector('#video').removeAttribute('src');
    document.querySelector('#video').load();
    document.querySelector('#token').value = ${JSON.stringify(token)};
    document.querySelector('#sign-in').requestSubmit();
    true
  `);
  await until(() => evaluate("!document.querySelector('#library').hidden && !document.querySelector('#recording').disabled"),
              "recordings were discoverable after sign-in");
  await evaluate(`
    const select = document.querySelector('#recording');
    select.value = "0";
    select.dispatchEvent(new Event("change"));
    true
  `);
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
} finally {
  ws.send(JSON.stringify({ id: nextId++, method: "Browser.close" }));
  ws.close();
}
