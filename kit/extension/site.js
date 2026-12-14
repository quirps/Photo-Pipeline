(() => {
  const PP_VERSION = "0.4.15";
  console.log("[PP] site.js injected", PP_VERSION, location.href);
  if (window.__ppVersion === PP_VERSION) return;
  window.__ppVersion = PP_VERSION;
  window.__ppSelect = true;
  // Replace UI left by a previously injected version (extension reload).
  document.querySelectorAll("#pp-next-banner, #pp-select-style").forEach((node) => node.remove());
  document.querySelectorAll("div").forEach((node) => {
    if (node.style && node.style.zIndex === "2147483600") node.remove();
  });
  document.documentElement.setAttribute("data-pp-target", "1");
  console.log("[PP] target script loaded:", PP_VERSION, location.href);
  try {
    chrome.runtime.sendMessage({
      type: "pipeline:log",
      stage: "extension",
      event: "site-init",
      fields: { version: PP_VERSION, url: location.href }
    }, () => { if (chrome.runtime.lastError) { /* ignore */ } });
  } catch (_) { /* ignore */ }

  let active = "";
  let lockedUntil = 0;
  let counts = { frames: 0, approved: 0, staged: 0 };
  let online = false;
  let warnedOffline = false;
  const sessionStart = new Date().toISOString();
  // Keyed by barcode|frameId: frameIds restart at 0001 per item, so a bare id
  // would block the first photo of the next scanned item.
  const pushedFrames = new Set();
  let lastPushCheck = 0;
  let autoPushInFlight = false;

  // ---------------------------------------------------------------------
  // Page-level CSS: subtle rotating gold ring on the target card.
  // ---------------------------------------------------------------------
  const PAGE_STYLE_ID = "pp-select-style";
  if (!document.getElementById(PAGE_STYLE_ID)) {
    const style = document.createElement("style");
    style.id = PAGE_STYLE_ID;
    style.textContent = `
      .bi-card.pp-target {
        position: relative !important;
        border-radius: 14px;
        z-index: 4;
        box-shadow: 0 0 0 1px rgba(245,215,110,.30), 0 0 18px rgba(212,175,55,.18) !important;
      }
      .bi-card.pp-target::after {
        content: "";
        position: absolute;
        inset: 0;
        border-radius: inherit;
        padding: 2px;
        background: conic-gradient(
          from var(--pp-gold-angle, 0deg),
          rgba(212,175,55,0) 0deg,
          rgba(245,215,110,.20) 45deg,
          #f5d76e 120deg,
          #fff6c2 150deg,
          #f5d76e 180deg,
          rgba(245,215,110,.20) 255deg,
          rgba(212,175,55,0) 360deg
        );
        -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
        -webkit-mask-composite: xor;
        mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
        mask-composite: exclude;
        animation: pp-gold-rotate 3.2s linear infinite;
        pointer-events: none;
        z-index: 5;
      }
      @property --pp-gold-angle {
        syntax: "<angle>";
        inherits: false;
        initial-value: 0deg;
      }
      @keyframes pp-gold-rotate {
        to { --pp-gold-angle: 360deg; }
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  // Per-photo revert affordances.
  const REVERT_STYLE_ID = "pp-revert-style";
  if (!document.getElementById(REVERT_STYLE_ID)) {
    const revertStyle = document.createElement("style");
    revertStyle.id = REVERT_STYLE_ID;
    revertStyle.textContent = `
      html[data-pp-revert="1"] #itemsContainer .thumbnail-wrapper { cursor: crosshair !important; }
      .thumbnail-wrapper.pp-reverting { outline: 3px solid #f5b94c !important; outline-offset: -3px !important; }
    `;
    (document.head || document.documentElement).appendChild(revertStyle);
  }

  function applyCardFallback(card, on) {
    if (on) {
      if (card.dataset.ppPrevShadow === undefined) {
        card.dataset.ppPrevShadow = card.style.boxShadow || "";
        card.dataset.ppPrevOutline = card.style.outline || "";
        card.dataset.ppPrevOutlineOffset = card.style.outlineOffset || "";
      }
      card.style.outline = "";
      card.style.outlineOffset = "";
      card.style.boxShadow = "0 0 0 1px rgba(245,215,110,.45), 0 0 16px rgba(212,175,55,.22)";
    } else if (card.dataset.ppPrevShadow !== undefined) {
      card.style.outline = card.dataset.ppPrevOutline || "";
      card.style.outlineOffset = card.dataset.ppPrevOutlineOffset || "";
      card.style.boxShadow = card.dataset.ppPrevShadow || "";
      delete card.dataset.ppPrevShadow;
      delete card.dataset.ppPrevOutline;
      delete card.dataset.ppPrevOutlineOffset;
    }
  }

  // ---------------------------------------------------------------------
  // Dock (shadow DOM so the site's CSS cannot touch it).
  // ---------------------------------------------------------------------
  const host = document.createElement("div");
  host.style.cssText = "position:fixed;right:18px;top:18px;z-index:2147483600;display:none;";
  const shadow = host.attachShadow({ mode: "open" });
  shadow.innerHTML = `
    <style>
      :host { all: initial; }
      .dock { font: 13px/1.4 system-ui, -apple-system, Segoe UI, sans-serif; color: #e8eaee; }
      .dock.collapsed > .panel { display: none; }
      .dock:not(.collapsed) > .fab { display: none; }
      .fab {
        position: relative;
        width: 46px; height: 46px; border-radius: 50%;
        border: 1px solid #b58cff; cursor: grab;
        background: linear-gradient(115deg, #4c1d95, #7c3aed, #a855f7, #d946ef);
        color: #f7ecff; font: 700 13px/1 system-ui, sans-serif;
        display: flex; align-items: center; justify-content: center;
        box-shadow: 0 8px 24px rgba(124,58,237,.45);
      }
      .fab:active { cursor: grabbing; }
      .fab-dot {
        position: absolute; top: 2px; right: 2px; width: 10px; height: 10px;
        border-radius: 50%; background: #6b7280; border: 1.5px solid #12151a;
      }
      .fab-dot.ok { background: #34d399; box-shadow: 0 0 6px rgba(52,211,153,.9); }
      .fab-dot.bad { background: #f87171; }
      .panel {
        background: #12151a; border: 1px solid #333b47; border-radius: 12px;
        box-shadow: 0 16px 44px rgba(0,0,0,.5); width: 252px; overflow: hidden;
      }
      .head { display: flex; align-items: center; gap: 8px; padding: 10px 12px; cursor: grab; }
      .head:active { cursor: grabbing; }
      .dot { width: 8px; height: 8px; border-radius: 50%; background: #6b7280; }
      .dot.ok { background: #c4a6ff; box-shadow: 0 0 8px rgba(196,166,255,.8); }
      .dot.bad { background: #f87171; }
      .head strong { flex: 1; font-size: 12.5px; letter-spacing: .02em; }
      .code { font-family: ui-monospace, Consolas, monospace; color: #c4a6ff; font-size: 12px; font-weight: 700; }
      .min {
        margin-left: auto; width: auto; background: none; border: none;
        color: #9aa2ad; font-size: 16px; line-height: 1; cursor: pointer; padding: 0 2px;
      }
      .min:hover { color: #e8eaee; }
      .body { padding: 0 12px 12px; }
      .row { display: flex; justify-content: space-between; gap: 8px; color: #9aa2ad; font-size: 12px; padding: 2px 0; }
      .row b { color: #e8eaee; font-weight: 600; }
      .hint { color: #6b7280; font-size: 11px; margin-top: 6px; }
      .body button {
        width: 100%;
        margin-top: 8px;
        font: inherit;
        font-weight: 600;
        color: #f7ecff;
        background: linear-gradient(115deg, #4c1d95, #7c3aed, #a855f7, #d946ef);
        border: 1px solid #b58cff;
        border-radius: 8px;
        padding: 7px 10px;
        cursor: pointer;
      }
      .body button.ghost {
        color: #e9dcff;
        background: #241b38;
        border: 1px solid #6d4bb0;
        margin-top: 6px;
      }
      .body button:disabled { opacity: .5; cursor: default; }
      .message { margin-top: 8px; color: #9aa2ad; font-size: 11.5px; white-space: pre-wrap; }
      .message.bad { color: #fca5a5; }
      .message.ok { color: #86efac; }
    </style>
    <div class="dock collapsed" id="dock">
      <button class="fab" id="fab" type="button" title="Pipeline fill (drag to move)">
        <span class="fab-dot" id="fabdot"></span>PP
      </button>
      <div class="panel" id="panel">
        <div class="head" id="head">
          <span class="dot" id="dot"></span>
          <strong>Pipeline fill</strong>
          <span class="code" id="code">-</span>
          <button class="min" id="min" type="button" title="Minimize to icon">–</button>
        </div>
        <div class="body">
          <div class="row"><span>Target</span><b id="active">none</b></div>
          <div class="row"><span>Frames</span><b id="frames">0</b></div>
          <div class="row"><span>Approved</span><b id="approved">0</b></div>
          <div class="row"><span>Staged</span><b id="staged">0</b></div>
          <label class="row" title="Fill with the un-edited original instead of the background-removed version"><span>Use original (no BG removal)</span><input type="checkbox" id="original"></label>
          <button id="fill" type="button">Fill this page</button>
          <button id="push" class="ghost" type="button">Publish session</button>
          <button id="revertmode" class="ghost" type="button">Revert mode: off</button>
          <button id="clear" class="ghost" type="button">Clear target</button>
          <button id="sessions" class="ghost" type="button">Sessions</button>
          <button id="staging" class="ghost" type="button">Open staging</button>
          <div class="hint">Click a photo to put its un-washed original back. Shift/Ctrl+click to multi-select (left to the site). Click a card's number/name (not a photo) to target it. v0.4.15</div>
          <div class="message" id="message"></div>
        </div>
      </div>
    </div>
  `;

  const $ = (id) => shadow.getElementById(id);

  // Collapse/expand + remember the choice. A small icon is far less intrusive
  // than the full panel, and it can be dragged anywhere out of the way.
  const DOCK_KEY = "pp-dock-open";
  function setDock(open) {
    $("dock").classList.toggle("collapsed", !open);
    try { localStorage.setItem(DOCK_KEY, open ? "1" : "0"); } catch (_) {}
  }
  let startOpen = false;
  try { startOpen = localStorage.getItem(DOCK_KEY) === "1"; } catch (_) {}
  setDock(startOpen);

  let dragJustEnded = false;
  function makeDraggable(handle) {
    let sx = 0, sy = 0, ox = 0, oy = 0, dragging = false, moved = false;
    handle.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      const rect = host.getBoundingClientRect();
      dragging = true;
      moved = false;
      sx = event.clientX;
      sy = event.clientY;
      ox = rect.left;
      oy = rect.top;
    });
    handle.addEventListener("pointermove", (event) => {
      if (!dragging) return;
      const dx = event.clientX - sx;
      const dy = event.clientY - sy;
      if (!moved && Math.abs(dx) + Math.abs(dy) > 4) {
        // Capture only once a real drag starts, so plain clicks (e.g. the
        // minimize button) are not retargeted away from their own handler.
        moved = true;
        try { handle.setPointerCapture(event.pointerId); } catch (_) {}
        host.style.left = ox + "px";
        host.style.top = oy + "px";
        host.style.right = "auto";
      }
      if (moved) {
        host.style.left = ox + dx + "px";
        host.style.top = oy + dy + "px";
      }
    });
    const finish = (event) => {
      if (!dragging) return;
      dragging = false;
      if (moved) {
        dragJustEnded = true;
        setTimeout(() => { dragJustEnded = false; }, 0);
      }
      try {
        if (handle.hasPointerCapture && handle.hasPointerCapture(event.pointerId)) {
          handle.releasePointerCapture(event.pointerId);
        }
      } catch (_) {}
    };
    handle.addEventListener("pointerup", finish);
    handle.addEventListener("pointercancel", finish);
  }
  makeDraggable($("fab"));
  makeDraggable($("head"));

  $("fab").addEventListener("click", () => { if (!dragJustEnded) setDock(true); });
  $("min").addEventListener("pointerdown", (event) => event.stopPropagation());
  $("min").addEventListener("click", (event) => {
    event.stopPropagation();
    setDock(false);
  });
  $("head").addEventListener("click", (event) => {
    if (dragJustEnded || event.target === $("min")) return;
    setDock(true);
  });

  function originalMode() {
    try { return localStorage.getItem("pp-original") === "1"; } catch (_) { return false; }
  }
  const originalBox = $("original");
  originalBox.checked = originalMode();
  originalBox.addEventListener("change", () => {
    try { localStorage.setItem("pp-original", originalBox.checked ? "1" : "0"); } catch (_) {}
  });

  // Revert-to-original mode: when armed, a plain click on a photo restores that
  // single photo to its un-background-removed original. Alt+click always works.
  const REVERT_KEY = "pp-revert-mode";
  function revertMode() {
    try { return localStorage.getItem(REVERT_KEY) === "1"; } catch (_) { return false; }
  }
  const revertBtn = $("revertmode");
  function paintRevertMode() {
    const on = revertMode();
    if (revertBtn) revertBtn.textContent = "Revert mode: " + (on ? "ON" : "off");
    document.documentElement.setAttribute("data-pp-revert", on ? "1" : "0");
  }
  revertBtn.addEventListener("click", () => {
    try { localStorage.setItem(REVERT_KEY, revertMode() ? "0" : "1"); } catch (_) {}
    paintRevertMode();
    message(revertMode()
      ? "Revert mode ON: click a photo to restore its original. Click again to turn off."
      : "Revert mode off (Alt+click a photo still reverts it).", "");
  });
  paintRevertMode();

  function message(text, tone) {
    $("message").textContent = text || "";
    $("message").className = "message" + (tone ? " " + tone : "");
  }

  function send(payload) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(payload, (response) => {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, error: chrome.runtime.lastError.message });
            return;
          }
          resolve(response || { ok: false, error: "No response." });
        });
      } catch (error) {
        resolve({ ok: false, error: String(error.message || error) });
      }
    });
  }

  // ---------------------------------------------------------------------
  // Card mapping
  // ---------------------------------------------------------------------
  function partOf(card) {
    const badge = card.querySelector(".part-number-badge");
    if (badge && badge.textContent.trim()) return badge.textContent.trim();
    const id = card.getAttribute("data-item-id") || "";
    const dash = id.lastIndexOf("-");
    return dash >= 0 ? id.slice(dash + 1) : id;
  }

  function cards() {
    return Array.from(document.querySelectorAll("#itemsContainer .bi-card"));
  }

  function cardFor(part) {
    if (!part) return null;
    const key = part.toLowerCase();
    return cards().find((card) => partOf(card).toLowerCase() === key) || null;
  }

  function photoIndexOf(wrapper) {
    const card = wrapper && wrapper.closest(".bi-card");
    if (!card) return 0;
    const wrappers = Array.from(card.querySelectorAll(".thumbnail-wrapper")).filter(
      (node) => !node.classList.contains("placeholder-box") && node.querySelector("img")
    );
    return wrappers.indexOf(wrapper) + 1;
  }

  let reverting = false;
  async function revertPhoto(wrapper) {
    if (reverting) return;
    const card = wrapper.closest(".bi-card");
    const part = card ? partOf(card) : "";
    const photoIndex = photoIndexOf(wrapper);
    if (!part || !photoIndex) {
      message("Could not read that photo.", "bad");
      return;
    }
    reverting = true;
    try {
      wrapper.classList.add("pp-reverting");
    } catch (_) {}
    try {
      chrome.runtime.sendMessage({
        type: "pipeline:log",
        stage: "extension",
        event: "revert-attempt",
        fields: {
          barcode: part,
          photoIndex,
          frameId: String(wrapper.getAttribute("data-pp-frame-id") || "")
        }
      }, () => { if (chrome.runtime.lastError) { /* ignore */ } });
    } catch (_) { /* ignore */ }
    message("Restoring photo #" + photoIndex + " of " + part + " to the original…");
    try {
      const response = await send({
        type: "pipeline:revert-original",
        barcode: part,
        photoIndex,
        frameId: String(wrapper.getAttribute("data-pp-frame-id") || "")
      });
      if (!response.ok) {
        message("Revert failed: " + (response.error || "unknown"), "bad");
      } else {
        const extra = Number.isFinite(response.distance) ? " (match " + response.distance + ")" : "";
        message("Restored photo #" + photoIndex + " of " + part + " to the original" + extra + ".", "ok");
      }
    } catch (error) {
      message("Revert failed: " + (error.message || error), "bad");
    } finally {
      try { wrapper.classList.remove("pp-reverting"); } catch (_) {}
      reverting = false;
      refresh();
    }
  }

  function paint() {
    const target = cardFor(active);
    for (const card of cards()) {
      const part = partOf(card);
      const on = Boolean(target) && card === target;
      card.classList.toggle("pp-target", on);
      applyCardFallback(card, on);
      if (!part) continue;
    }
    if (active) {
      $("code").textContent = active + (target ? "" : " (off page)");
      $("active").textContent = active;
    } else {
      $("code").textContent = "-";
      $("active").textContent = "none";
    }
  }

  function renderCounts() {
    $("frames").textContent = String(counts.frames || 0);
    $("approved").textContent = String(counts.approved || 0);
    $("staged").textContent = String(counts.staged || 0);
  }

  function setOnline(value) {
    online = value;
    $("dot").className = "dot " + (value ? "ok" : "bad");
    $("fabdot").className = "fab-dot " + (value ? "ok" : "bad");
    if (!value) {
      message("Cannot reach the local pipeline server.", "bad");
    }
  }

  async function refresh() {
    const response = await send({ type: "pipeline:status" });
    if (!response.ok) {
      setOnline(false);
      if (!warnedOffline) {
        warnedOffline = true;
        console.warn("[PP] server unreachable:", response.error);
      }
      return;
    }
    warnedOffline = false;
    setOnline(true);
    const status = response.status || {};
    if (Date.now() > lockedUntil) {
      active = status.active || "";
    }
    const items = status.items || [];
    const key = active.toLowerCase();
    const item = items.find((entry) => String(entry.barcode || "").toLowerCase() === key) || null;
    counts = {
      frames: item ? item.frames || 0 : 0,
      approved: item ? item.approved || 0 : 0,
      staged: item ? item.staged || 0 : 0
    };
    paint();
    renderCounts();
  }

  async function autoPushStaged(force) {
    // Never run two pushes at once: a double-click can re-enter while the first
    // push is still fetching images, and both would inject the photos twice.
    if (autoPushInFlight) return;
    if (force) {
      // Explicit publish: one full reconcile of EVERY part from current staging.
      autoPushInFlight = true;
      try {
        message("Publishing session…", "");
        const res = await send({ type: "pipeline:push-all-staged" });
        if (!res.ok) {
          message("Publish failed: " + (res.error || "unknown"), "bad");
          return;
        }
        const failed = Array.isArray(res.failed) ? res.failed.length : 0;
        const blocked = Array.isArray(res.blocked) ? res.blocked.length : 0;
        message(
          "Published " + (res.parts || 0) + " part(s), " + (res.photos || 0) + " photo(s) from staging" +
          (failed ? " — " + failed + " part(s) failed" : "") +
          (blocked ? " — " + blocked + " part(s) blocked by evals" : "") + ".",
          failed || blocked ? "bad" : "ok"
        );
        refresh();
      } finally {
        autoPushInFlight = false;
      }
      return;
    }
    if (!active) return;
    if (Date.now() - lastPushCheck < 500) return;
    lastPushCheck = Date.now();
    autoPushInFlight = true;
    const pushBarcode = active;
    try {
      const pushStarted = performance.now();
      const response = await send({
        type: "pipeline:autopush",
        barcode: pushBarcode,
        since: force ? "" : sessionStart,
        pushed: Array.from(pushedFrames),
        original: originalMode()
      });
      if (response.ok) {
        console.log("[PP] autopush roundtrip_ms", Math.round(performance.now() - pushStarted), "pushed", (response.pushed || []).length);
      }
      if (!response.ok) {
        console.warn("[PP] auto-push failed:", response.error);
        if (force) message("Push failed: " + response.error, "bad");
        return;
      }
      if (response.result && response.result.ok === false) {
        console.warn("[PP] auto-push rejected:", response.result.error);
        if (force) message("Push failed: " + (response.result.error || "unknown"), "bad");
        else message("Auto-push did not attach to " + pushBarcode + ".", "bad");
        return;
      }
      for (const id of response.pushed || []) pushedFrames.add(pushBarcode + "|" + id);
      if (response.result && response.result.added) {
        console.log("[PP] auto-pushed", response.result.added, "photo(s) to", pushBarcode, response.result);
        message("Added " + response.result.added + " new photo" + (response.result.added === 1 ? "" : "s") + " to " + pushBarcode + ".", "ok");
      } else if (force) {
        message(response.result && response.result.full ? "Card is full (7/7)." : "No new staged photos.", "");
      }
    } finally {
      autoPushInFlight = false;
    }
  }

  async function select(part) {
    const value = String(part || "").trim();
    if (!value) return;
    console.log("[PP] selecting target:", value);
    active = value;
    lockedUntil = Date.now() + 1500;
    counts = { frames: 0, approved: 0, staged: 0 };
    paint();
    renderCounts();
    const card = cardFor(value);
    if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
    const response = await send({ type: "pipeline:select", barcode: value });
    console.log("[PP] select response:", response);
    if (!response.ok) {
      message("Could not set target: " + (response.error || "unknown"), "bad");
      return;
    }
    if (response.active) active = response.active;
    message("Target set to " + active + ".", "ok");
    refresh();
  }

  // Click any part card (but not its buttons/fields) to target it. Alt+click a
  // photo (or a plain click while Revert mode is armed) restores that photo to
  // its un-washed original instead of targeting the card.
  //
  // Shift/Ctrl/Cmd+click belong to the company page: they drive its own
  // multi-select (e.g. shift-click a photo to extend the selection). Never
  // hijack those, or range/multi selection breaks.
  document.addEventListener(
    "click",
    (event) => {
      const target = event.target;
      if (!(target instanceof Element)) return;
      if (event.shiftKey || event.ctrlKey || event.metaKey) return;
      const wrapper = target.closest(".thumbnail-wrapper");
      const onControl = target.closest(
        ".remove-item-btn, .reset-images-btn, .remove-btn, .preview-btn, .edit-btn, .ai-chip, button, a, input, textarea, select, [contenteditable='true']"
      );
      if (wrapper && !onControl) {
        event.preventDefault();
        event.stopImmediatePropagation();
        event.stopPropagation();
        revertPhoto(wrapper);
        return;
      }
      if (target.closest(".remove-item-btn, .reset-images-btn, .remove-btn, .preview-btn, .edit-btn, .ai-chip, input, textarea, select, [contenteditable='true']")) return;
      const card = target.closest("#itemsContainer .bi-card") || target.closest(".bi-card");
      if (!card) return;
      const part = partOf(card);
      if (part) {
        console.log("[PP] card clicked:", part);
        select(part);
      }
    },
    true
  );

  // Newly scanned cards should become the target automatically. Parts already
  // seen are remembered so a re-render of the same grid does not re-trigger it.
  const knownParts = new Set();
  // Seed with the cards already on the page: otherwise the first mutation
  // treats every existing card as "new" and overrides the operator's target.
  for (const part of currentParts()) knownParts.add(part.toLowerCase());
  let autoSelectTimer = 0;
  function currentParts() {
    const out = [];
    const seen = new Set();
    for (const card of cards()) {
      const part = partOf(card);
      if (!part) continue;
      const key = part.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(part);
    }
    return out;
  }
  function autoSelectNewest() {
    const parts = currentParts();
    const fresh = parts.filter((part) => !knownParts.has(part.toLowerCase()));
    for (const part of parts) knownParts.add(part.toLowerCase());
    if (!fresh.length) return;
    const newest = fresh[fresh.length - 1];
    clearTimeout(autoSelectTimer);
    autoSelectTimer = setTimeout(() => {
      console.log("[PP] new part appeared, targeting:", newest);
      select(newest);
    }, 400);
  }

  // Keep gold state correct when the site re-renders the grid, and target new parts.
  const grid = document.getElementById("itemsContainer");
  if (grid && "MutationObserver" in window) {
    let queued = false;
    const observer = new MutationObserver(() => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(() => {
        queued = false;
        paint();
        autoSelectNewest();
      });
    });
    observer.observe(grid, { childList: true, subtree: true });
  }

  $("fill").addEventListener("click", async () => {
    const button = $("fill");
    button.disabled = true;
    message("Fetching approved images...");
    const response = await send({ type: "pipeline:fill", original: originalMode() });
    button.disabled = false;
    if (!response.ok) {
      message(response.error, "bad");
      return;
    }
    const result = response.result || {};
    if (!result.ok) {
      message(result.error || "Fill cancelled.", result.cancelled ? "" : "bad");
      return;
    }
    const verb = result.replaced ? "Replaced with" : "Added";
    let text = verb + " " + result.added + " image" + (result.added === 1 ? "" : "s") + ". Now " + result.total + "/7.";
    if (result.dropped) text += " " + result.dropped + " did not fit.";
    message(text + " Review, then submit.", "ok");
    refresh();
  });

  $("push").addEventListener("click", async () => {
    // Explicit publish: syncs EVERY staged part once, then stops. No timers.
    message("Publishing session...");
    await autoPushStaged(true);
    refresh();
  });

  $("sessions").addEventListener("click", () => {
    if (typeof window.__ppSessionsOpen === "function") window.__ppSessionsOpen();
    else document.dispatchEvent(new CustomEvent("pp-sessions-toggle"));
  });

  $("staging").addEventListener("click", async () => {
    let session = sessionStorage.getItem("pp-session-id") || "";
    if (!session && typeof window.__ppSessionsEnsure === "function") {
      session = (await window.__ppSessionsEnsure()) || "";
    }
    const response = await send({ type: "pipeline:open-stage", session });
    if (!response.ok) {
      message("Could not open staging: " + (response.error || "unknown"), "bad");
      return;
    }
    message(session ? "Opened staging for " + session + "." : "Opened staging (all parts).", "ok");
  });

  $("clear").addEventListener("click", async () => {
    active = "";
    lockedUntil = Date.now() + 1500;
    counts = { frames: 0, approved: 0, staged: 0 };
    paint();
    renderCounts();
    const response = await send({ type: "pipeline:clear" });
    if (!response.ok) {
      message("Could not clear target: " + (response.error || "unknown"), "bad");
      return;
    }
    message("Target cleared.", "");
    refresh();
  });

  document.documentElement.appendChild(host);
  const revealDock = () => {
    if (document.getElementById("itemsContainer") || document.querySelector(".bi-card")) {
      host.style.display = "";
      return true;
    }
    return false;
  };
  if (!revealDock()) {
    const revealTimer = setInterval(() => {
      if (revealDock()) clearInterval(revealTimer);
    }, 500);
    setTimeout(() => clearInterval(revealTimer), 20000);
  }
  refresh();
})();


