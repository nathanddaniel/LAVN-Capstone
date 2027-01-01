import { useEffect, useRef, useState } from "react";
import { Aperture, CameraOff, LoaderCircle } from "lucide-react";

type State = "Loading" | "Buffering" | "Live" | "Reconnecting" | "Offline" | "Access denied" | "Playback unavailable";
type Metrics = { width: number; height: number; fps: number | null };
type PlayerError = { fatal?: boolean; response?: { code?: number }; networkDetails?: { status?: number } };
type HlsPlayer = {
  loadSource: (url: string) => void;
  attachMedia: (video: HTMLVideoElement) => void;
  on: (event: string, handler: (event: string, error: PlayerError) => void) => void;
  destroy: () => void;
};
type HlsRuntime = {
  new (config: Record<string, boolean | number>): HlsPlayer;
  isSupported: () => boolean;
  Events: { ERROR: string };
};

declare global { interface Window { Hls?: HlsRuntime } }

let runtime: Promise<HlsRuntime> | undefined;
function loadRuntime() {
  runtime ??= new Promise<HlsRuntime>((resolve, reject) => {
    if (window.Hls) return resolve(window.Hls);
    const script = document.createElement("script");
    script.src = "/live-runtime.js";
    script.onload = () => window.Hls ? resolve(window.Hls) : reject(new Error("HLS runtime unavailable"));
    script.onerror = () => reject(new Error("HLS runtime unavailable"));
    document.head.append(script);
  }).catch(error => {
    runtime = undefined;
    throw error;
  });
  return runtime;
}

type Attempt = {
  player: HlsPlayer;
  callback?: number;
  watchdog?: number;
  sample?: { now: number; frames: number };
  hasFrame: boolean;
};

export function CameraPlayer({ camera, label, onAuthenticationLost }: {
  camera: string; label: string; onAuthenticationLost: () => void;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [state, setState] = useState<State>("Loading");
  const [metrics, setMetrics] = useState<Metrics>();
  const [restart, setRestart] = useState(0);
  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    let stopped = false;
    let attempt: Attempt | undefined;
    let retryTimer: number | undefined;
    let failures = 0;

    function release() {
      const current = attempt;
      if (!current || !video) return;
      attempt = undefined;
      window.clearTimeout(current.watchdog);
      if (current.callback !== undefined) video.cancelVideoFrameCallback(current.callback);
      video.pause();
      current.player.destroy();
      video.srcObject = null;
      video.removeAttribute("src");
      video.replaceChildren(); // HLS.js may install a <source> element when using Managed Media Source.
      video.load();
    }

    function stop() {
      stopped = true;
      window.clearTimeout(retryTimer);
      release();
    }

    async function start() {
      if (stopped || !video) return;
      let Hls: HlsRuntime;
      try {
        Hls = await loadRuntime();
      } catch {
        if (!stopped) setState("Playback unavailable");
        return;
      }
      if (stopped) return;
      if (!Hls.isSupported() || !video.requestVideoFrameCallback) {
        setState("Playback unavailable");
        return;
      }

      const player = new Hls({
        lowLatencyMode: true, liveSyncDuration: 1.5, liveMaxLatencyDuration: 4,
        maxLiveSyncPlaybackRate: 1.05, maxBufferLength: 3, backBufferLength: 0, enableWorker: false,
      });
      const current: Attempt = { player, hasFrame: false };
      attempt = current;

      function retry() {
        if (stopped || attempt !== current) return;
        release();
        setMetrics(undefined);
        failures++;
        if (failures >= 10) {
          setState("Offline");
          return;
        }
        setState("Reconnecting");
        retryTimer = window.setTimeout(start, Math.min(150 * failures, 1200));
      }

      function arm(milliseconds: number) {
        window.clearTimeout(current.watchdog);
        current.watchdog = window.setTimeout(retry, milliseconds);
      }

      const media = video;
      function frame(now: number, data: VideoFrameCallbackMetadata) {
        if (stopped || attempt !== current) return;
        failures = 0;
        const sample = current.sample;
        if (!sample || now - sample.now >= 1000) {
          const fps = sample ? (data.presentedFrames - sample.frames) * 1000 / (now - sample.now) : null;
          setMetrics({ width: media.videoWidth, height: media.videoHeight, fps });
          current.sample = { now, frames: data.presentedFrames };
        }
        current.hasFrame = true;
        setState("Live");
        arm(2000);
        current.callback = media.requestVideoFrameCallback(frame);
      }

      player.on(Hls.Events.ERROR, (_, error) => {
        if (attempt !== current) return;
        const code = error.response?.code ?? error.networkDetails?.status;
        if (code === 401 || code === 403) {
          release();
          setMetrics(undefined);
          setState("Access denied");
          if (code === 401) onAuthenticationLost();
        } else if (error.fatal) retry();
      });
      current.callback = video.requestVideoFrameCallback(frame);
      player.loadSource("/api/live/" + encodeURIComponent(camera) + "/index.m3u8");
      player.attachMedia(video);
      arm(7000);
    }

    function waiting() {
      if (!attempt?.hasFrame) return;
      attempt.sample = undefined;
      setMetrics(undefined);
      setState("Buffering");
    }

    setState("Loading");
    setMetrics(undefined);
    video.addEventListener("waiting", waiting);
    window.addEventListener("pagehide", stop);
    void start();
    return () => {
      stop();
      video.removeEventListener("waiting", waiting);
      window.removeEventListener("pagehide", stop);
    };
  }, [camera, restart, onAuthenticationLost]);

  const transient = state === "Loading" || state === "Buffering" || state === "Reconnecting";
  return <>
    <div className="video-frame" data-state={state}>
      <video ref={videoRef} aria-label={label + " live video"} muted autoPlay playsInline />
      {state === "Live" ? <span className="live-chip"><span /> Live</span> :
        <div className="video-status" role="status">
          {transient ? <LoaderCircle size={19} /> : <CameraOff size={19} />}
          <span>{state}</span>
          {(state === "Offline" || state === "Playback unavailable" || state === "Access denied") &&
            <button type="button" className="pill" onClick={() => setRestart(value => value + 1)}>Retry</button>}
        </div>}
    </div>
    <div className="video-details">
      <Aperture size={13} aria-hidden="true" />
      <span>{state === "Live" && metrics?.width && metrics.height
        ? metrics.width + " × " + metrics.height : "Resolution unavailable"}</span>
      {state === "Live" && metrics?.fps != null && <span>{metrics.fps.toFixed(1)} fps observed</span>}
    </div>
  </>;
}
