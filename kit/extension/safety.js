// Photo Pipeline safety net (additive; does not touch site.js/notify.js).
// Per company card: shows the pipeline processing mode (washed / healed / light),
// a one-click "Original" revert, and a "Reprocess" button. Every action is logged
// back through the same feedback path so the operator can always see + undo.
(() => {
  const VERSION = "0.1.0";
  if (window.__ppSafety === VERSION) return;
  window.__ppSafety = VERSION;

  const MODE_CACHE = new Map(); // barcode -> {mode, frameId}
  const ASKED = new Set();

  function send(payload) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(payload, (r) => {
          if (chrome.runtime.lastError) return resolve({ ok: false, error: chrome.runtime.lastError.message });
          resolve(r || { ok: false });
        });
      } catch (e) { resolve({ ok: false, error: String(e) }); }
    });
  }

  function partOf(card) {
    const b = card.querySelector(".part-number-badge");
    return b ? b.textContent.trim() : "";
  }

  function modeLabel(mode) {
    const m = String(mode || "").toLowerCase();
    if (!m) return { text: "processed", washed: null };
    if (m === "wash" || m === "clean") return { text: m + " (washed)", washed: true };
    if (m === "heal") return { text: "heal (debris-cleaned)", washed: false };
    if (m === "glass") return { text: "glass (heal)", washed: false };
    if (m === "light") return { text: "light (not washed)", washed: false };
    return { text: m, washed: null };
  }

  async function loadMode(barcode) {
    if (MODE_CACHE.has(barcode)) return MODE_CACHE.get(barcode);
    if (ASKED.has(barcode)) return null;
    ASKED.add(barcode);
    const r = await send({ type: "pipeline:card-mode", barcode });
    let mode = "", frameId = "";
    try { mode = (r && r.mode) || ""; frameId = (r && r.frameId) || ""; } catch (_) {}
    const val = { mode, frameId };
    MODE_CACHE.set(barcode, val);
    return val;
  }

  function toast(text, ok) {
    const h = document.createElement("div");
    h.style.cssText = "position:fixed;left:16px;bottom:16px;z-index:2147483647;padding:10px 14px;border-radius:10px;" +
      "font:600 13px/1.4 system-ui;color:#fff;background:" + (ok ? "#15803d" : "#b91c1c") + ";box-shadow:0 10px 30px rgba(0,0,0,.3)";
    h.textContent = text;
    document.documentElement.appendChild(h);
    setTimeout(() => h.remove(), 3500);
  }

  function build(card, barcode) {
    const bar = document.createElement("div");
    bar.className = "pp-safety";
    bar.style.cssText = "display:flex;align-items:center;gap:8px;margin:8px 0 0;padding:7px 9px;border-radius:9px;background:#f3f0e9;border:1px solid #e2dccf;font:600 12px system-ui";
    const mode = document.createElement("span");
    mode.className = "pp-mode";
    mode.style.cssText = "color:#8a5a2b;padding:2px 8px;border-radius:999px;background:#efe9de";
    mode.textContent = "pipeline: …";
    const orig = document.createElement("button");
    orig.type = "button"; orig.textContent = "⟲ Original";
    orig.style.cssText = "cursor:pointer;border:1px solid #cbbf9e;background:#fff;border-radius:7px;padding:4px 10px;font:700 12px system-ui;color:#7a4a1e";
    orig.addEventListener("click", async (e) => {
      e.preventDefault(); e.stopPropagation();
      const info = MODE_CACHE.get(barcode) || {};
      const r = await send({ type: "pipeline:revert-original", barcode, photoIndex: 1, frameId: info.frameId });
      if (r && r.ok) { toast("Reverted " + barcode + " to original", true); setTimeout(() => location.reload(), 600); }
      else toast("Revert failed: " + ((r && r.error) || "unknown"), false);
    });
    const redo = document.createElement("button");
    redo.type = "button"; redo.textContent = "↻ Reprocess";
    redo.style.cssText = "cursor:pointer;border:1px solid #cbbf9e;background:#fff;border-radius:7px;padding:4px 10px;font:700 12px system-ui;color:#7a4a1e";
    redo.addEventListener("click", async (e) => {
      e.preventDefault(); e.stopPropagation();
      const info = MODE_CACHE.get(barcode) || {};
      if (!info.frameId) { toast("No frame id for " + barcode, false); return; }
      const r = await send({ type: "pipeline:restage", barcode, frameId: info.frameId });
      toast((r && r.ok) ? ("Reprocess queued: " + barcode) : ("Reprocess failed: " + ((r && r.error) || "unknown")), !!(r && r.ok));
    });
    bar.appendChild(mode); bar.appendChild(orig); bar.appendChild(redo);
    card.appendChild(bar);
    card.setAttribute("data-pp-safety", "1");
    return { mode };
  }

  async function enhance(card) {
    if (card.getAttribute("data-pp-safety")) return;
    const barcode = partOf(card);
    if (!barcode) return;
    const { mode: modeEl } = build(card, barcode);
    const info = await loadMode(barcode);
    const lab = modeLabel(info && info.mode);
    modeEl.textContent = "pipeline: " + lab.text;
    if (lab.washed === true) { modeEl.style.background = "#fbeae8"; modeEl.style.color = "#b42318"; }
  }

  function scan() { document.querySelectorAll("#itemsContainer .bi-card, .bi-card").forEach((c) => enhance(c)); }

  const grid = document.getElementById("itemsContainer");
  if (grid && "MutationObserver" in window) new MutationObserver(() => scan()).observe(grid, { childList: true, subtree: true });
  setInterval(scan, 1500);
  scan();
})();
