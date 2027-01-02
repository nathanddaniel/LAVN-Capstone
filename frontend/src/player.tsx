import { useEffect, useRef, useState } from "react";
import { Aperture, CameraOff, LoaderCircle } from "lucide-react";
import { readLiveGeneration, RequestError, startPolling } from "./api";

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
  new (config: Record<string, boolean | number | ((xhr: XMLHttpRequest, url: string) => void)>): HlsPlayer;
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
  lastFrame?: VideoFrameCallbackMetadata;
  waitVersion: number;
  needsProof: boolean;
};

export function CameraPlayer({ camera, label, view, onAuthenticationLost }: {
  camera: string; label: string; view: string; onAuthenticationLost: () => void;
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
    let generation: string | undefined;
    let failures = 0;
    let retryAfter = 0;
    let blockedRuntime = false;
    let denied = false;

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

    function conceal(state: State) {
      setMetrics(undefined);
      setState(state);
    }

    function start(Hls: HlsRuntime, admittedGeneration: string) {
      if (!video) return;
      if (!Hls.isSupported() || !video.requestVideoFrameCallback) {
        blockedRuntime = true;
        setState("Playback unavailable");
        return;
      }

      const player = new Hls({
        lowLatencyMode: true, liveSyncDuration: 1.5, liveMaxLatencyDuration: 4,
        maxLiveSyncPlaybackRate: 1.05, maxBufferLength: 3, backBufferLength: 0, enableWorker: false,
        xhrSetup(xhr, url) {
          xhr.open("GET", url, true);
          xhr.setRequestHeader("X-Application-View", view);
        },
      });
      const current: Attempt = { player, waitVersion: 0, needsProof: false };
      attempt = current;

      function retry() {
        if (stopped || attempt !== current) return;
        release();
        failures++;
        retryAfter = performance.now() + Math.min(150 * failures, 1200);
        conceal(failures >= 10 ? "Offline" : "Reconnecting");
      }

      function arm(milliseconds: number) {
        window.clearTimeout(current.watchdog);
        current.watchdog = window.setTimeout(retry, milliseconds);
      }

      const media = video;
      function frame(now: number, data: VideoFrameCallbackMetadata) {
        if (stopped || attempt !== current) return;
        if (!current.needsProof) {
          const previous = current.lastFrame;
          current.lastFrame = data;
          if (previous && data.mediaTime > previous.mediaTime && data.presentedFrames > previous.presentedFrames) {
            failures = 0;
            const sample = current.sample;
            if (!sample || now - sample.now >= 1000) {
              const fps = sample ? (data.presentedFrames - sample.frames) * 1000 / (now - sample.now) : null;
              setMetrics({ width: media.videoWidth, height: media.videoHeight, fps });
              current.sample = { now, frames: data.presentedFrames };
            }
            setState("Live");
            arm(2000);
          }
        }
        current.callback = media.requestVideoFrameCallback(frame);
      }

      player.on(Hls.Events.ERROR, (_, error) => {
        if (attempt !== current) return;
        const code = error.response?.code ?? error.networkDetails?.status;
        if (code === 401 || code === 403) {
          denied = true;
          release();
          conceal("Access denied");
          if (code === 401) onAuthenticationLost();
        } else if (code === 409 || error.fatal) retry();
      });
      current.callback = video.requestVideoFrameCallback(frame);
      player.loadSource("/api/live/" + encodeURIComponent(camera) + "/index.m3u8?generation=" + admittedGeneration);
      player.attachMedia(video);
      arm(7000);
    }

    function waiting() {
      if (!attempt?.lastFrame) return;
      attempt.waitVersion++;
      attempt.needsProof = true;
      attempt.lastFrame = undefined;
      attempt.sample = undefined;
      conceal("Buffering");
    }

    conceal("Loading");
    const stopPolling = startPolling(async signal => {
      if (stopped || denied || blockedRuntime) return false;
      const pending = attempt;
      const waitVersion = pending?.waitVersion;
      let current: string;
      try {
        current = await readLiveGeneration(camera, signal, view);
        signal.throwIfAborted();
      } catch (error) {
        if (stopped || denied) return false;
        const status = error instanceof RequestError ? error.status : undefined;
        release();
        generation = undefined;
        denied = status === 401 || status === 403;
        conceal(denied ? "Access denied" : "Reconnecting");
        if (status === 401) onAuthenticationLost();
        return false;
      }
      if (stopped || denied) return false;
      if (current !== generation) {
        if (attempt) {
          release();
          conceal("Reconnecting");
        }
        generation = current;
        failures = 0;
        retryAfter = 0;
      }
      // A reply to a read started before a buffering transition cannot clear it.
      if (pending && pending === attempt && waitVersion === pending.waitVersion) {
        pending.needsProof = false;
      }
      if (!attempt && failures < 10 && performance.now() >= retryAfter) {
        let hls: HlsRuntime;
        try {
          hls = await loadRuntime();
        } catch {
          if (!stopped && !denied) {
            blockedRuntime = true;
            conceal("Playback unavailable");
          }
          return false;
        }
        if (stopped || signal.aborted || denied) return false;
        start(hls, current);
      }
      return true;
    });
    function stop() {
      stopped = true;
      stopPolling();
      release();
    }
    video.addEventListener("waiting", waiting);
    window.addEventListener("pagehide", stop);
    return () => {
      stop();
      video.removeEventListener("waiting", waiting);
      window.removeEventListener("pagehide", stop);
    };
  }, [camera, view, restart, onAuthenticationLost]);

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
