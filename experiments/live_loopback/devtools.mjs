// Local-only bridge for the opt-in browser experiment.
import { createInterface } from "node:readline";

const list = await (await fetch(`http://127.0.0.1:${process.argv[2]}/json/list`)).json();
const page = list.find((tab) => tab.type === "page");
const endpoint = new URL(page.webSocketDebuggerUrl);
if (endpoint.hostname !== "127.0.0.1") throw new Error("non-local DevTools endpoint");
const socket = new WebSocket(endpoint);
const pending = new Map();
let sequence = 0;
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", reject, { once: true });
});
socket.addEventListener("message", ({ data }) => {
  const message = JSON.parse(data);
  const reply = pending.get(message.id);
  if (reply) reply(message);
  pending.delete(message.id);
});
const input = createInterface({ input: process.stdin });
console.log(JSON.stringify({ ready: true }));
try {
  for await (const line of input) {
    const { method, params } = JSON.parse(line);
    const id = ++sequence;
    const output = await new Promise((resolve) => {
      pending.set(id, resolve);
      socket.send(JSON.stringify({ id, method, params }));
    });
    console.log(JSON.stringify(output));
  }
} finally {
  socket.close();
}
