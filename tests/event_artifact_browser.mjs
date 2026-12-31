// Real Chromium observations of the disposable, authenticated event artifact.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setTimeout as delay } from "node:timers/promises";

const config = JSON.parse(readFileSync(0, "utf8"));
const tabs = await (await fetch(`http://127.0.0.1:${process.argv[2]}/json/list`)).json();
const ws = new WebSocket(tabs.find(tab => tab.type === "page").webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  ws.addEventListener("open", resolve, {once: true});
  ws.addEventListener("error", reject, {once: true});
});
const pending = new Map();
const mediaResponses = [];
let id = 0;
ws.addEventListener("message", event => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    const {resolve, reject} = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(new Error("CDP operation failed"));
    else resolve(message.result);
  }
  if (message.method === "Network.responseReceived"
      && message.params.response.url === config.origin + "/api/event-artifact/media") {
    mediaResponses.push(message.params.response.status);
  }
});

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    pending.set(++id, {resolve, reject});
    ws.send(JSON.stringify({id, method, params}));
  });
}

async function page(expression) {
  const result = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
  if (result.exceptionDetails) throw new Error("browser page operation failed");
  return result.result.value;
}

async function until(test, label, ms = 4000) {
  const deadline = performance.now() + ms;
  for (;;) {
    const value = await test();
    if (value) return value;
    assert.ok(performance.now() < deadline, label);
    await delay(20);
  }
}

try {
  await send("Network.enable");
  await send("Network.setCacheDisabled", {cacheDisabled: true});
  await send("Page.navigate", {url: config.origin + "/event-artifact"});
  await until(() => page("document.querySelector('#coverage')?.textContent === 'Event footage unavailable.'"),
              "page did not settle with protected state empty");
  assert.equal(await page("typeof document.querySelector('video').requestVideoFrameCallback"), "function");
  // Observe pixels from the callback's presented video frame, not a separately decoded file.
  await page(`
    (() => {
      const video = document.querySelector('video');
      const canvas = document.createElement('canvas');
      canvas.width = 320; canvas.height = 28;
      const context = canvas.getContext('2d', {willReadFrequently: true});
      window.samples = [];
      let generation = 'load';
      window.setPhase = phase => { generation = phase; };
      function sample(now, meta) {
        if (window.samples.length >= 240) return;
        context.drawImage(video, 0, 0, video.videoWidth, video.videoHeight * 28 / 180, 0, 0, 320, 28);
        const data = context.getImageData(0, 0, 320, 28).data;
        const words = [];
        let valid = true;
        for (let band=0; band<7; band++) {
          let word = 0;
          for (let bit=0; bit<24; bit++) {
            const offset = 4 * ((band*4+2)*320 + (bit*2+4)*5 + 2);
            const a = data[offset], b = data[offset+20];
            valid &&= Math.min(a,b) <= 75 && Math.max(a,b) >= 180;
            if (a>b) word |= 1<<bit;
          }
          words.push(word);
        }
        const run = words.slice(0,6).reduce((n,v,i)=> n + (BigInt(v) << BigInt(24*i)), 0n);
        window.samples.push({valid, run:run.toString(16).padStart(32,'0'), camera:words[6]>>20,
          generation:(words[6]>>16)&15, ordinal:words[6]&65535, time:meta.mediaTime,
          phase:generation, frames:meta.presentedFrames, startup:now-Number(video.dataset.assignedAt)});
        video.requestVideoFrameCallback(sample);
      }
      video.requestVideoFrameCallback(sample);
      return true;
    })()
  `);
  const login = await page(`fetch('/api/session',{method:'POST',headers:{Authorization:'Bearer '+${JSON.stringify(config.token)}}}).then(r=>r.status)`);
  assert.equal(login, 200);
  const first = await until(() => page("window.samples.find(row=>row.ordinal===" + config.first + ")"), "first marker at origin");
  assert.equal(first.time, 0);
  assert.ok(first.startup > 0);
  const gapText = await page("document.querySelector('#coverage').textContent");
  assert.equal(gapText.includes("Unresolved gaps:"), config.partial);
  assert.ok(mediaResponses.includes(206) || mediaResponses.includes(200));
  await page("setPhase('play'); document.querySelector('video').play().then(()=>true)");
  await until(() => page("document.querySelector('video').currentTime > 0.10"), "initial playback");
  const paused = await page("document.querySelector('video').pause(); document.querySelector('video').currentTime");
  await delay(130);
  assert.ok(Math.abs(await page("document.querySelector('video').currentTime") - paused) < 0.025);
  const seekIndex = Math.floor(config.count / 2);
  await page(`setPhase('seek'); document.querySelector('video').currentTime = ${seekIndex * config.step}; true`);
  const sought = await until(() => page(`window.samples.find(x=>x.phase==='seek'&&x.ordinal===${config.first + seekIndex})`),
                             "expected interior seek frame was not presented");
  assert.ok(Math.abs(sought.time - seekIndex * config.step) <= 0.000001);
  await page("setPhase('resume'); document.querySelector('video').play().then(()=>true)");
  await until(() => page("document.querySelector('video').ended"), "browser did not complete playback", 10000);
  const duration = await page("document.querySelector('video').duration");
  assert.ok(Math.abs(duration - config.count * config.step) <= 0.000001);
  const samples = await page("window.samples");
  for (const row of samples) {
    assert.ok(row.valid, "presented marker contrast was invalid");
    assert.equal(row.run, config.run);
    assert.equal(row.camera, config.camera);
    assert.equal(row.generation, config.generation);
    assert.ok(row.ordinal >= config.first && row.ordinal < config.first + config.count);
    assert.ok(Math.abs(row.time - (row.ordinal - config.first) * config.step) <= 0.000001);
  }
  assert.equal(samples.at(-1).ordinal, config.first + config.count - 1, "last included marker");
  const resume = samples.filter(row => row.phase === "resume");
  assert.ok(resume.length > 1);
  assert.ok(resume.slice(1).every((row, i) => row.ordinal >= resume[i].ordinal));
  const observed = new Set(samples.map(row => row.ordinal)).size;
  const callbackSkips = samples.slice(1).reduce((sum, row, index) =>
    sum + Math.max(0, row.frames - samples[index].frames - 1), 0);
  // Signal the trusted host to change the policy. No browser route can change it.
  console.log("REVOKE");
  await until(() => page("!document.querySelector('video').hasAttribute('src') && document.querySelector('#coverage').textContent === 'Event footage unavailable.'"),
              "revocation did not clear protected playback state", config.revocation_wait_ms);
  const denied = await page("fetch('/api/event-artifact/media',{headers:{Range:'bytes=0-7'}}).then(async r=>[r.status,r.headers.get('Content-Range'),await r.text()])");
  assert.deepEqual(denied, config.invalidated_session
    ? [401, null, '{"error":"authentication_required"}'] : [403, null, '{"error":"access_denied"}']);
  console.log(JSON.stringify({startup_ms:first.startup, duration_s:duration, first:first.ordinal, seek:sought.ordinal,
    last:samples.at(-1).ordinal, observed, count:config.count, unobserved:config.count-observed,
    callbacks:samples.length, callback_skips:callbackSkips, media_statuses:mediaResponses,
    partial:config.partial, state_cleared:true}));
} finally {
  if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({id: ++id, method:"Browser.close"}));
  ws.close();
}
