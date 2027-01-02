export const POLL_MS = 600;
export const MAX_INBOX_ITEMS = 8;
const FAILURE_MS = 800;

export type Notice = { key: string; camera: string; label: string };
export type Snapshot = { view: string; items: Notice[] };
export type CameraLabel = { label: string; zone: string };
export type Inventory = {
  cameras: string[]; playback: string[]; labels: Record<string, CameraLabel>; emptySystem: boolean;
};
export type PollState<T> = { kind: "pending" } | { kind: "denied" } | { kind: "unavailable" }
  | { kind: "ready"; value: T };

export class RequestError extends Error {
  constructor(readonly status: number) { super("Local application request failed"); }
}

export async function request<T>(path: string, signal: AbortSignal, options: RequestInit = {}): Promise<T> {
  const response = await fetch(path, { ...options, signal, cache: "no-store", mode: "same-origin" });
  if (!response.ok) throw new RequestError(response.status);
  const size = Number(response.headers.get("Content-Length"));
  if (!Number.isInteger(size) || size <= 0 || size > 8192) throw new RequestError(503);
  return response.json() as Promise<T>;
}

export const withView = (view: string) => ({ headers: { "X-Application-View": view } });
export const isAuthError = (error: unknown) => error instanceof RequestError && error.status === 401;

export function readView(value: { view: string }) {
  if (!/^[A-Za-z0-9_-]{22}$/.test(value.view)) throw new RequestError(503);
  return value.view;
}

export async function readInbox(signal: AbortSignal, view: string): Promise<Snapshot> {
  const path = "/api/notification/inbox";
  const staged = await request<Snapshot>(path, signal, withView(view));
  signal.throwIfAborted();
  if (readView(staged) !== view) throw new RequestError(401);
  const current = await request<Snapshot>(path, signal, withView(view));
  if (readView(current) !== view) throw new RequestError(401);
  if (!Array.isArray(current.items) || current.items.length > MAX_INBOX_ITEMS ||
    current.items.some(item => !item || !/^[0-9a-f]{32}:confirmed$/.test(item.key) ||
      typeof item.camera !== "string" || item.camera.length < 1 || item.camera.length > 64 ||
      typeof item.label !== "string" || item.label.length < 1 || item.label.length > 64)) {
    throw new RequestError(503);
  }
  return { ...current, items: [...new Map(current.items.map(item => [item.key, item])).values()] };
}

export async function readInventory(signal: AbortSignal, view: string): Promise<Inventory> {
  const current = await request<Inventory>("/api/live/cameras", signal, withView(view));
  if (!Array.isArray(current.cameras) || current.cameras.some(camera => !/^[A-Za-z0-9_-]{1,128}$/.test(camera)) ||
      !Array.isArray(current.playback) || current.playback.some(camera => !current.cameras.includes(camera)) ||
      !current.labels || current.cameras.some(camera => !Object.hasOwn(current.labels, camera) ||
        typeof current.labels[camera]?.label !== "string" || typeof current.labels[camera]?.zone !== "string") ||
      typeof current.emptySystem !== "boolean") throw new RequestError(503);
  return current;
}

export async function readLiveGeneration(camera: string, signal: AbortSignal, view: string) {
  const value = await request<{ generation: unknown }>(
    "/api/live/" + encodeURIComponent(camera) + "/generation", signal, withView(view));
  if (typeof value.generation !== "string" || !/^[0-9a-f]{32}$/.test(value.generation)) {
    throw new RequestError(503);
  }
  return value.generation;
}

export function startPolling(run: (signal: AbortSignal) => Promise<boolean>) {
  let stopped = false;
  let next: number | undefined;
  let active: AbortController | undefined;
  async function tick() {
    if (stopped) return;
    const controller = new AbortController();
    active = controller;
    const deadline = window.setTimeout(() => controller.abort(), 1000);
    let ok = false;
    try {
      ok = await run(controller.signal);
    } finally {
      window.clearTimeout(deadline);
      active = undefined;
      if (!stopped) next = window.setTimeout(tick, ok ? POLL_MS : FAILURE_MS);
    }
  }
  void tick();
  return () => {
    stopped = true;
    window.clearTimeout(next);
    active?.abort();
  };
}
