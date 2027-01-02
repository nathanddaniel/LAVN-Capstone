import { Dialog } from "@base-ui/react/dialog";
import {
  Activity, ArrowLeft, ArrowUpRight, Bell, Camera, ChevronRight, CircleDot, Clock3,
  DoorOpen, HardDrive, LayoutGrid, LogOut, Maximize2, Radio, Settings, Shield, Video, X,
} from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useLocation, useNavigate } from "react-router";
import "@fontsource-variable/space-grotesk/wght.css";
import {
  isAuthError, readInbox, readInventory, readView, request, RequestError, startPolling, withView,
  MAX_INBOX_ITEMS, type CameraLabel, type Inventory, type Notice, type PollState,
} from "./api";
import { CameraPlayer } from "./player";
import "./styles.css";

const routes = [
  { path: "live", title: "Live", icon: LayoutGrid },
  { path: "events", title: "Events", icon: Activity },
  { path: "playback", title: "Playback", icon: Clock3 },
  { path: "cameras", title: "Cameras", icon: Camera },
  { path: "settings", title: "Settings", icon: Settings },
];

const unauthenticated = "Sign in using a fixture access key.";
const unavailable = "Local server unavailable.";

function Brand() {
  return <div className="brand"><span className="brand-mark"><Shield size={25} /></span>
    <div><strong>LAVN</strong><small>Home Surveillance</small></div>
  </div>;
}

function SignIn({ checking, message, signIn }: {
  checking: boolean; message: string; signIn: (token: string) => void;
}) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const field = event.currentTarget.elements.namedItem("access-key") as HTMLInputElement;
    const token = field.value.trim();
    field.value = "";
    signIn(token);
  }
  return <main className="sign-in glass">
    <Brand />
    <h1>Sign in</h1>
    <p role="status">{message}</p>
    <form onSubmit={submit}>
      <label htmlFor="access-key">Fixture access key</label>
      <input id="access-key" name="access-key" type="password" autoComplete="off" maxLength={128}
        required spellCheck={false} />
      <button type="submit" className="primary" disabled={checking}>{checking ? "Checking…" : "Sign in"}</button>
    </form>
  </main>;
}

function SessionGate() {
  const [view, setView] = useState<string>();
  const [checking, setChecking] = useState(true);
  const [message, setMessage] = useState("Checking local session…");
  const active = useRef<AbortController | undefined>(undefined);
  const channel = useRef<BroadcastChannel | undefined>(undefined);
  const navigate = useNavigate();

  const invalidate = useCallback(() => {
    active.current?.abort();
    active.current = undefined;
    setView(undefined);
    setChecking(false);
    setMessage("Session expired or access was removed. Sign in again.");
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    active.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 1200);
    let mounted = true;
    request<{ view: string }>("/api/session", controller.signal).then(session => {
      if (mounted && active.current === controller && !controller.signal.aborted) setView(readView(session));
    }).catch(error => {
      if (mounted && active.current === controller) setMessage(isAuthError(error) ? unauthenticated : unavailable);
    }).finally(() => {
      clearTimeout(timer);
      if (mounted && active.current === controller) setChecking(false);
    });
    channel.current = new BroadcastChannel("lavn-session");
    channel.current.onmessage = invalidate;
    function pagehide() {
      active.current?.abort();
      document.getElementById("root")?.setAttribute("hidden", "");
    }
    function pageshow(event: PageTransitionEvent) {
      if (event.persisted) location.reload();
    }
    window.addEventListener("pagehide", pagehide);
    window.addEventListener("pageshow", pageshow);
    return () => {
      mounted = false;
      controller.abort();
      clearTimeout(timer);
      channel.current?.close();
      window.removeEventListener("pagehide", pagehide);
      window.removeEventListener("pageshow", pageshow);
    };
  }, [invalidate]);

  async function changeSession(token?: string) {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    const deadline = window.setTimeout(() => controller.abort(), 1500);
    const signingIn = token !== undefined;
    setView(undefined);
    setChecking(true);
    setMessage(signingIn ? "Checking local session…" : "Signing out…");
    try {
      const result = await request<{ view: string }>(signingIn ? "/api/session" : "/api/session/logout",
        controller.signal, { method: "POST", headers: token ? { Authorization: "Bearer " + token } : {} });
      if (active.current !== controller || controller.signal.aborted) return;
      channel.current?.postMessage("changed");
      if (signingIn) {
        setView(readView(result));
        navigate("/live", { replace: true });
      } else setMessage(unauthenticated);
    } catch (error) {
      if (active.current === controller) setMessage(isAuthError(error) ? "The fixture access key was denied."
        : signingIn ? unavailable : "Local server unavailable. Sign-out could not be confirmed.");
    } finally {
      clearTimeout(deadline);
      if (active.current === controller) setChecking(false);
    }
  }

  return view
    ? <Workspace key={view} view={view} invalidate={invalidate} signOut={() => void changeSession()} />
    : <SignIn message={message} checking={checking} signIn={token => void changeSession(token)} />;
}

function pollError(error: unknown): PollState<never> {
  return { kind: error instanceof RequestError && error.status === 403 ? "denied" : "unavailable" };
}

const pendingInbox: PollState<Notice[]> = { kind: "pending" };

function useWorkspace(view: string, pathname: string, live: boolean, notifications: boolean, invalidate: () => void) {
  const [online, setOnline] = useState<boolean | null>(null);
  const [inventory, setInventory] = useState<PollState<Inventory>>({ kind: "pending" });
  const [inbox, setInbox] = useState<{ pathname: string; state: PollState<Notice[]> }>();
  useLayoutEffect(() => {
    let active = true;
    if (!live) setInventory({ kind: "pending" });
    setInbox(current => notifications && current?.pathname === pathname ? current : undefined);
    const publishInbox = (state: PollState<Notice[]>) => setInbox({ pathname, state });
    const stop = startPolling(async signal => {
      try {
        const result = await request<{ view: string }>("/api/session", signal, withView(view));
        if (!active) return false;
        signal.throwIfAborted();
        if (readView(result) !== view) throw new RequestError(401);
        setOnline(true);
      } catch (error) {
        if (!active) return false;
        if (isAuthError(error)) invalidate();
        else {
          setOnline(false);
          setInventory({ kind: "unavailable" });
          publishInbox({ kind: "unavailable" });
        }
        return false;
      }
      let ok = true;
      if (live) {
        try {
          const result = await readInventory(signal, view);
          if (!active) return false;
          signal.throwIfAborted();
          setInventory({ kind: "ready", value: result });
        } catch (error) {
          if (!active) return false;
          if (isAuthError(error)) {
            invalidate();
            return false;
          }
          setInventory(pollError(error));
          ok = false;
        }
      }
      if (notifications) {
        try {
          const result = await readInbox(signal, view);
          if (!active) return false;
          signal.throwIfAborted();
          publishInbox({ kind: "ready", value: result.items });
        } catch (error) {
          if (!active) return false;
          if (isAuthError(error)) invalidate();
          else publishInbox(pollError(error));
          ok = false;
        }
      }
      return ok;
    });
    function close() {
      active = false;
      stop();
    }
    window.addEventListener("pagehide", close);
    return () => {
      window.removeEventListener("pagehide", close);
      close();
    };
  }, [view, pathname, live, notifications, invalidate]);
  return { online, inventory, inbox: notifications && inbox?.pathname === pathname ? inbox.state : pendingInbox };
}

type Presentation = {
  snapshot: PollState<Notice[]>;
  slots: { id: number; key: string }[];
  nextSlot: number;
  known: string[];
  fresh: Set<string>;
  initialized: boolean;
};

function updatePresentation(snapshot: PollState<Notice[]>, previous?: Presentation): Presentation {
  const fresh = new Set<string>();
  if (snapshot.kind === "unavailable" && previous) return { ...previous, snapshot, fresh };
  if (snapshot.kind !== "ready") return { snapshot, slots: [], nextSlot: 0, known: [], fresh, initialized: false };

  const priorSlots = new Map(previous?.slots.map(slot => [slot.key, slot.id]));
  let nextSlot = previous?.nextSlot ?? 0;
  const keys = snapshot.value.map(item => item.key);
  const slots = keys.map(key => ({ key, id: priorSlots.get(key) ?? nextSlot++ }));
  if (previous?.initialized) {
    for (const key of keys) if (!previous.known.includes(key)) fresh.add(key);
  }
  const known = [...new Set([...keys, ...(previous?.known ?? [])])].slice(0, MAX_INBOX_ITEMS);
  return { snapshot, slots, nextSlot, known, fresh, initialized: true };
}

function NotificationList({ state }: { state: PollState<Notice[]> }) {
  const [saved, setSaved] = useState(() => updatePresentation(state));
  const presentation = saved.snapshot === state ? saved : updatePresentation(state, saved);
  if (presentation !== saved) setSaved(presentation);
  const items = new Map(state.kind === "ready" ? state.value.map(item => [item.key, item]) : []);
  const message = state.kind === "pending" ? "Checking notifications…" : state.kind === "denied"
    ? "Notification access denied." : state.kind === "unavailable"
      ? "Notifications temporarily unavailable." : "No authorized notifications.";
  return <>
    <ul className="notice-list" hidden={!items.size}>
      {presentation.slots.map(({ id, key }) => {
        const item = items.get(key);
        // A temporarily unavailable row retains only its anonymous presentation slot.
        if (!item) return <li key={id} hidden />;
        return <li key={id} data-notification={key} data-camera={item.camera}
          data-notification-presentation={presentation.fresh.has(key) ? "new" : "existing"}>
          <span className="notification-icon"><Bell size={15} /></span>
          <div><strong>Event confirmed</strong><small>{item.label}</small></div>
        </li>;
      })}
    </ul>
    {!items.size && <p className="quiet-state" role="status">{message}</p>}
  </>;
}

function Workspace({ view, invalidate, signOut }: { view: string; invalidate: () => void; signOut: () => void }) {
  const { pathname } = useLocation();
  const [panelOpen, setPanelOpen] = useState(false);
  const live = pathname === "/live";
  const current = routes.find(route => pathname === "/" + route.path);
  const { online, inventory, inbox } = useWorkspace(view, pathname, live, live || panelOpen, invalidate);
  return <div className="application">
    <a className="skip-link" href="#workspace">Skip to workspace</a>
    <aside className="rail glass">
      <Brand />
      <nav aria-label="Primary navigation">
        {routes.map(({ icon: Icon, path, title }) => <NavLink key={path} to={"/" + path}>
          <Icon size={19} aria-hidden="true" /><span>{title}</span>
        </NavLink>)}
      </nav>
      <button className="sign-out" onClick={signOut}><LogOut size={18} aria-hidden="true" /><span>Sign out</span></button>
    </aside>
    <main className="workspace glass" id="workspace" tabIndex={-1}>
      <header className="workspace-header">
        <div><p className="workspace-label">LAVN WORKSPACE</p><h1>{live ? "Live View" : current?.title ?? "Live View"}</h1></div>
        <div className="workspace-actions">
          <span className="server-state" role="status"><CircleDot size={13} aria-hidden="true" />
            {online === true ? "Local session active" : online === false ? "Server unavailable" : "Checking server"}
          </span>
          <Dialog.Root open={panelOpen} onOpenChange={setPanelOpen}>
            <Dialog.Trigger className="icon-button" aria-label="Notifications"><Bell size={20} /></Dialog.Trigger>
            <Dialog.Portal>
              <Dialog.Backdrop className="overlay-backdrop" />
              <Dialog.Popup className="notification-dialog glass">
                <div className="dialog-header"><Dialog.Title>Notifications</Dialog.Title>
                  <Dialog.Close className="icon-button" aria-label="Close notifications"><X size={19} /></Dialog.Close>
                </div>
                <Dialog.Description className="muted">Recent receipts for this session</Dialog.Description>
                <NotificationList key={pathname} state={inbox} />
              </Dialog.Popup>
            </Dialog.Portal>
          </Dialog.Root>
        </div>
      </header>
      <Routes>
        <Route path="/live" element={<LiveWorkspace view={view} inventory={inventory} inbox={inbox} invalidate={invalidate} />} />
        <Route path="/events" element={<RouteFoundation title="Event history is unavailable" detail="Use Notifications to view your recent authorized receipts." />} />
        <Route path="/playback" element={<RouteFoundation title="Playback workspace is unavailable" detail="The recording catalog and historical media are available through the local adapter for authorized fixture sessions." />} />
        <Route path="/cameras" element={<RouteFoundation title="Camera management is unavailable" detail="View the cameras available to your session in Live." />} />
        <Route path="/settings" element={<RouteFoundation title="Settings are unavailable in this prototype" />} />
        <Route path="*" element={<Navigate replace to="/live" />} />
      </Routes>
    </main>
  </div>;
}

function RouteFoundation({ title, detail }: { title: string; detail?: string }) {
  return <section className="route-state smoked"><h2>{title}</h2>{detail && <p>{detail}</p>}
    <Link to="/live" className="text-link">Return to Live <ChevronRight size={15} /></Link>
  </section>;
}

function LiveWorkspace({ view, inventory, inbox, invalidate }: {
  view: string; inventory: PollState<Inventory>; inbox: PollState<Notice[]>; invalidate: () => void;
}) {
  const [zone, setZone] = useState("All zones");
  const [selected, setSelected] = useState<string>();
  const section = useRef<HTMLElement>(null);
  const backToGrid = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<string | undefined>(undefined);
  const current = inventory.kind === "ready" ? inventory.value : undefined;
  const cameras = current?.cameras ?? [];
  const zones = ["All zones", ...new Set(current ? current.cameras.map(id => current.labels[id].zone) : [])];
  const filter = zones.includes(zone) ? zone : "All zones";
  const focused = selected && cameras.includes(selected) ? selected : undefined;
  useEffect(() => {
    if (inventory.kind === "ready" && selected && !inventory.value.cameras.includes(selected)) setSelected(undefined);
  }, [inventory, selected]);
  useEffect(() => {
    if (focused) backToGrid.current?.focus();
    else if (returnFocus.current) {
      const id = CSS.escape(returnFocus.current);
      section.current?.querySelector<HTMLButtonElement>('[data-camera-card="' + id + '"] button')?.focus();
      returnFocus.current = undefined;
    }
  }, [focused]);
  const shown = current ? (focused ? [focused] : cameras.filter(id =>
    filter === "All zones" || current.labels[id].zone === filter)) : [];
  return <>
    <div className="live-layout">
      <section ref={section} className="camera-section" aria-label="Live cameras">
        <div className="filters">
          {focused ? <button ref={backToGrid} className="pill" onClick={() => {
            returnFocus.current = focused;
            setSelected(undefined);
          }}><ArrowLeft size={15} /> Back to grid</button>
            : <div className="zone-filters" role="group" aria-label="Filter by zone">
              {zones.map(value => <button key={value} className="pill" aria-pressed={filter === value}
                onClick={() => setZone(value)}>{value}</button>)}
            </div>}
        </div>
        {current && shown.length > 0 ? <div className={"camera-grid" + (focused ? " camera-focused" : "")}>
          {shown.map(id => <CameraCard key={id} id={id} view={view} focus={focused ? undefined : () => setSelected(id)}
            presentation={current.labels[id]} playback={current.playback.includes(id)}
            invalidate={invalidate} />)}
        </div> : <div className="route-state smoked" role="status">
          <Video size={24} />
          <h2>{inventory.kind === "pending" ? "Loading cameras…" : inventory.kind === "denied"
            ? "Camera access denied" : inventory.kind === "unavailable" ? "Live cameras unavailable"
              : inventory.value.emptySystem ? "No cameras configured" : "No cameras available to this session"}</h2>
        </div>}
      </section>
      <aside className="recent smoked" aria-label="Recent activity">
        <div className="section-heading"><span className="heading-icon"><Activity size={18} /></span>
          <div><h2>Recent Activity</h2><p>Authorized notifications</p></div>
        </div>
        <NotificationList state={inbox} />
      </aside>
    </div>
    <section className="overview" aria-label="System overview">
      <OverviewCard icon={Activity} title="Activity Today" value="Daily totals unavailable" />
      <OverviewCard icon={Shield} title="System Health" value="Health telemetry unavailable" />
      <OverviewCard icon={HardDrive} title="Storage" value="Storage metrics unavailable" />
    </section>
  </>;
}

function CameraCard({ id, view, focus, invalidate, playback, presentation }: {
  id: string; view: string; focus?: () => void; invalidate: () => void; playback: boolean; presentation: CameraLabel;
}) {
  const { label, zone } = presentation;
  return <article className="camera-card smoked" data-camera-card={id}>
    <div className="card-heading">
      <div className="camera-name"><span className="heading-icon"><DoorOpen size={18} /></span>
        <div><h2>{label}</h2><p>{zone}</p></div>
      </div>
      {focus && <button className="icon-button" onClick={focus} aria-label={"Focus " + label}><Maximize2 size={17} /></button>}
    </div>
    <CameraPlayer camera={id} label={label} view={view} onAuthenticationLost={invalidate} />
    <div className="card-footer"><span><Radio size={14} /> Recording status unavailable</span>
      {playback && <Link to="/playback" className="text-link"
        aria-label={"Playback workspace for " + label}>Playback <ArrowUpRight size={13} /></Link>}
    </div>
  </article>;
}

function OverviewCard({ icon: Icon, title, value }: { icon: typeof ArrowUpRight; title: string; value: string }) {
  return <article className="overview-card smoked">
    <span className="heading-icon"><Icon size={17} /></span>
    <div><h2>{title}</h2><p>{value}</p></div>
  </article>;
}

createRoot(document.getElementById("root")!).render(<BrowserRouter><SessionGate /></BrowserRouter>);
