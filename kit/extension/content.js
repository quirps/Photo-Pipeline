(() => {
  if (!document.querySelector('meta[name="pipeline"]')) return;

  const PANEL_ID = "pipeline-overlay";

function buildPanel() {
  const panel = document.createElement("aside");
  panel.id = PANEL_ID;
  panel.innerHTML = `
    <header>
      <span class="pipeline-dot" data-state="pending"></span>
      <strong>Pipeline</strong>
      <button type="button" data-close aria-label="Close panel">Close</button>
    </header>
    <dl>
      <dt>Server</dt><dd data-server>checking</dd>
      <dt>Frames</dt><dd data-count>-</dd>
      <dt>Retakes</dt><dd data-retakes>-</dd>
    </dl>
    <p class="pipeline-hint" data-hint hidden>Server offline. Start it, then this panel will recover.</p>
    <a href="/" target="_top">Open batch page</a>
  `;
  panel.querySelector("[data-close]").addEventListener("click", () => panel.remove());
  document.body.appendChild(panel);
  return panel;
}

async function refresh() {
  const panel = document.getElementById(PANEL_ID);
  if (!panel) return;
  const dot = panel.querySelector(".pipeline-dot");
  const hint = panel.querySelector("[data-hint]");
  try {
    const [healthRes, photosRes] = await Promise.all([
      fetch("/health", { cache: "no-store" }),
      fetch("/api/photos", { cache: "no-store" })
    ]);
    if (!healthRes.ok) throw new Error("health request returned " + healthRes.status);
    const health = await healthRes.json();
    const photos = photosRes.ok ? await photosRes.json() : { items: [] };
    dot.dataset.state = "ok";
    panel.querySelector("[data-server]").textContent = "online";
    panel.querySelector("[data-count]").textContent = String(health.count);
    panel.querySelector("[data-retakes]").textContent = String(
      photos.items.filter((item) => item.verdict === "retake").length
    );
    hint.hidden = true;
  } catch {
    dot.dataset.state = "down";
    panel.querySelector("[data-server]").textContent = "offline";
    panel.querySelector("[data-count]").textContent = "-";
    panel.querySelector("[data-retakes]").textContent = "-";
    hint.hidden = false;
  }
}

chrome.runtime.onMessage.addListener((message) => {
  if (!message || message.type !== "toggle-overlay") return;
  const panel = document.getElementById(PANEL_ID);
  if (panel) {
    panel.remove();
  } else {
    buildPanel();
    refresh();
  }
});

if (!document.getElementById(PANEL_ID)) buildPanel();
refresh();
setInterval(() => {
  if (!document.hidden) refresh();
}, 5000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
})();
