// Static disposable fixture. Protected state arrives only from the authenticated endpoint.
const video = document.querySelector("video");
const coverage = document.querySelector("#coverage");
let assigned = false;
let polling = false;

function clearPlayer() {
  if (assigned) {
    video.pause();
    video.removeAttribute("src");
    video.load();
    assigned = false;
  }
  delete video.dataset.assignedAt;
  coverage.textContent = "Event footage unavailable.";
}

async function refresh() {
  if (polling) return;
  polling = true;
  try {
    const response = await fetch("/api/event-artifact", {cache: "no-store", signal: AbortSignal.timeout(1000)});
    if (!response.ok) {
      clearPlayer();
      return;
    }
    const artifact = await response.json();
    coverage.textContent = artifact.gaps.length
      ? "This is one verified span. Unresolved gaps: " + artifact.gaps.join(", ")
      : "This is one verified span.";
    if (!assigned) {
      video.dataset.assignedAt = String(performance.now());
      video.src = "/api/event-artifact/media";
      assigned = true;
    }
  } catch {
    clearPlayer();
  } finally {
    polling = false;
  }
}

video.addEventListener("error", clearPlayer);
window.stopEventArtifact = () => {
  clearInterval(timer);
  clearPlayer();
};
const timer = setInterval(refresh, 150);
void refresh();
