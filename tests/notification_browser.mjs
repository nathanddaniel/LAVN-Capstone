// Interactive CDP observer for disposable notification pages.
import { createInterface } from "node:readline";
import { writeFile } from "node:fs/promises";

const port = process.argv[2];
const version = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
const socket = new WebSocket(version.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, {once: true});
  socket.addEventListener("error", reject, {once: true});
});

const pending = new Map();
const pages = new Map();
let next = 0;
socket.addEventListener("message", event => {
  const message = JSON.parse(event.data);
  if (!pending.has(message.id)) return;
  const {resolve, reject} = pending.get(message.id);
  pending.delete(message.id);
  if (message.error) reject(Error("DevTools command failed"));
  else resolve(message.result);
});

function send(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    pending.set(++next, {resolve, reject});
    socket.send(JSON.stringify({id: next, method, params, sessionId}));
  });
}

async function evaluate(page, expression) {
  const value = await send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true}, page.sessionId);
  if (value.exceptionDetails) throw Error("Browser expression failed");
  return value.result.value;
}

async function cookie(page, input) {
  await send("Network.setCookie", {
    name: input.cookieName, value: input.cookie, url: page.origin + "/api/notification/",
    path: "/api/notification/", httpOnly: true, sameSite: "Strict"
  }, page.sessionId);
}

const observation = `(async () => {
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const status = document.querySelector("#status")?.textContent;
  return {status, items: Array.from(document.querySelectorAll("[data-notification]"), child => {
    const rect = child.getBoundingClientRect();
    const style = getComputedStyle(child);
    return {key: child.dataset.notification, text: child.textContent,
      visible: document.visibilityState === "visible" && style.visibility === "visible" &&
        Number(style.opacity) > 0 && rect.width > 0 && rect.height > 0 &&
        rect.right > 0 && rect.left < innerWidth && rect.bottom > 0 && rect.top < innerHeight};
  })};
})()`;

console.log(JSON.stringify({ready: true}));
try {
  for await (const line of createInterface({input: process.stdin})) {
    const input = JSON.parse(line);
    try {
      let response;
      if (input.operation === "open") {
        if (pages.size >= 4 || pages.has(input.page)) throw Error("invalid page");
        const {browserContextId} = await send("Target.createBrowserContext", {disposeOnDetach: true});
        const {targetId} = await send("Target.createTarget", {url: "about:blank", browserContextId});
        const {sessionId} = await send("Target.attachToTarget", {targetId, flatten: true});
        const page = {sessionId, origin: input.origin};
        pages.set(input.page, page);
        if (input.cookie) await cookie(page, input);
        await send("Page.navigate", {url: input.origin + (input.path ?? "/notifications")}, sessionId);
        response = true;
      } else if (input.operation === "session") {
        const page = pages.get(input.page);
        await cookie(page, input);
        response = await evaluate(page, 'dispatchEvent(new Event("notification-session-change")); true');
      } else if (input.operation === "eval") {
        response = await evaluate(pages.get(input.page), input.expression);
      } else if (input.operation === "inspect") {
        response = Object.fromEntries(await Promise.all(input.pages.map(async name =>
          [name, await evaluate(pages.get(name), observation)])));
      } else if (input.operation === "viewport") {
        const {sessionId} = pages.get(input.page);
        await send("Emulation.setDeviceMetricsOverride", {
          width: input.width, height: input.height, deviceScaleFactor: 1, mobile: false,
        }, sessionId);
        await send("Emulation.setEmulatedMedia", {features: input.features ?? []}, sessionId);
        response = true;
      } else if (input.operation === "screenshot") {
        const {sessionId} = pages.get(input.page);
        const {data} = await send("Page.captureScreenshot", {format: "png", fromSurface: true}, sessionId);
        await writeFile(input.path, Buffer.from(data, "base64"));
        response = true;
      } else {
        throw Error("invalid command");
      }
      console.log(JSON.stringify({value: response}));
    } catch (error) {
      console.log(JSON.stringify({error: error.message === "DevTools command failed" ? error.message : "Browser check failed"}));
    }
  }
} finally {
  if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({id: ++next, method: "Browser.close"}));
  socket.close();
}
