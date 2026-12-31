// Real Chromium observations of the disposable, authenticated event sequence.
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
let id = 0;
ws.addEventListener("message", event => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    const {resolve, reject} = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(new Error("CDP operation failed"));
    else resolve(message.result);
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
  await send("Page.navigate", {url: config.origin + "/event-sequence"});
  await until(() => page("Boolean(document.querySelector('#play'))"), "player document");
  assert.equal(await page(`fetch('/api/session',{method:'POST',headers:{Authorization:'Bearer '+${JSON.stringify(config.token)}}}).then(r=>r.status)`), 200);
  await page(`(() => {
    const canvas = document.createElement('canvas');
    canvas.width = 320;
    canvas.height = 28;
    const context = canvas.getContext('2d', {willReadFrequently:true});
    window.samples = [];
    window.keys = [];
    const originalCallback = HTMLVideoElement.prototype.requestVideoFrameCallback;
    HTMLVideoElement.prototype.requestVideoFrameCallback = function (callback) {
      return originalCallback.call(this, (now, meta) => {
        if (${config.late} && this.dataset.key === window.keys[0] && !window.releaseOldFrame) {
          window.releaseOldFrame = () => callback(now, meta);
        }
        callback(now, meta);
      });
    };
    const originalFetch = window.fetch;
    window.fetch = async (...args) => {
      const response = await originalFetch(...args);
      if (${config.late} && window.keys.length === 1 && args[0].endsWith('/status/' + window.keys[0])) {
        return new Promise(resolve => { window.releaseOld = () => resolve(new Response('', {status:403})); });
      }
      return response;
    };
    new MutationObserver(() => {
      const video = document.querySelector('video');
      if (!video || window.keys.includes(video.dataset.key)) return;
      window.keys.push(video.dataset.key);
      function sample(now, meta) {
        if (!video.isConnected || window.samples.length >= 400) return;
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

        const start = Number(video.dataset.startUs);
        window.samples.push({valid, run:run.toString(16).padStart(32,'0'), camera:words[6]>>20,
          generation:(words[6]>>16)&15, ordinal:words[6]&65535, time:meta.mediaTime,
          clip:Number(video.dataset.clipPositionUs), now, start, end:Number(video.dataset.endUs),
          frames:meta.presentedFrames, startup:now-Number(video.dataset.assignedAt),
          fromRequest:now-Number(video.dataset.started)});
        video.requestVideoFrameCallback(sample);
      }
      video.requestVideoFrameCallback(sample);
    }).observe(document.querySelector('#player'), {childList:true});
    document.querySelector('#play').click();
    return true;
  })()`);
  await until(() => page("window.samples.length > 0"), "unit A first presented frame", 19000);
  if (config.deniedNext) console.log("REVOKE");
  const stopCondition = config.deniedNext
    ? "document.querySelector('#coverage').textContent === 'Event footage unavailable.'"
    : "document.querySelector('#coverage').textContent.startsWith('Playback stopped')";
  await until(() => page("window.keys.length === 2 || " + stopCondition),
              "next unit or explicit stop", 24000);
  if (config.gap || config.deniedNext) {
    const result = await page(`({keys:window.keys.length, video:Boolean(document.querySelector('video')),
      requested:Number(document.querySelector('#coverage').dataset.requestedUs),
      verified:Number(document.querySelector('#coverage').dataset.verifiedUs)})`);
    assert.equal(result.keys, 1);
    assert.equal(result.video, false);
    assert.equal(result.requested, config.deniedNext ? null : config.requested);
    assert.equal(result.verified, config.deniedNext ? null : config.verified);
    console.log(JSON.stringify(result));
  } else {
    if (config.late) {
      assert.equal(await page("Boolean(window.releaseOld)"), true);
      await page("window.releaseOld()");
      assert.equal(await page(`(() => {
        const current = document.querySelector('video');
        const position = current.dataset.clipPositionUs;
        window.releaseOldFrame();
        return document.querySelector('video') === current && current.dataset.clipPositionUs === position;
      })()`), true);
    }
    const stale = await page(`fetch('/api/event-sequence/media/'+window.keys[0],
      {headers:{Range:'bytes=999999999-'}}).then(async r=>[r.status,r.headers.get('Content-Range'),await r.json()])`);
    assert.deepEqual(stale, [403, null, {error:"access_denied"}]);
    await until(() => page("document.querySelector('#coverage').textContent === 'Selected footage finished.'"),
                "unit B completed", 12500);
    const samples = await page("window.samples");
    const seen = [[], []];
    for (const sample of samples) {
      const i = sample.start === config.units[0].start ? 0 : 1;
      const unit = config.units[i];
      assert.ok(sample.valid && sample.run === config.run && sample.camera === config.camera
                && sample.generation === config.generation, JSON.stringify(sample));
      assert.ok(sample.ordinal >= unit.first && sample.ordinal <= unit.last);
      assert.equal(sample.start, unit.start);
      assert.equal(sample.end, unit.end);
      assert.equal(Math.round(sample.time*1e6), (sample.ordinal-unit.first)*50000);
      assert.equal(sample.clip, unit.start + Math.round(sample.time*1e6));
      if (seen[i].length) assert.ok(sample.ordinal > seen[i].at(-1).ordinal);
      seen[i].push(sample);
    }
    for (let i = 0; i < 2; ++i) {
      assert.equal(seen[i][0]?.ordinal, config.units[i].first);
      assert.equal(seen[i].at(-1)?.ordinal, config.units[i].last);
    }
    console.log("REVOKE");
    await until(() => page("!document.querySelector('video') && document.querySelector('#coverage').textContent === 'Event footage unavailable.'"),
                "current video cleared on grant loss", 6000);
    console.log(JSON.stringify({first:seen.map(x=>x[0]), last:seen.map(x=>x.at(-1)),
      observed:seen.map(x=>x.length), interruption_ms:seen[1][0].now-seen[0].at(-1).now,
      stale_denied:true, cleared:true}));
  }
} finally {
  if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({id: ++id, method: "Browser.close"}));
  ws.close();
}
