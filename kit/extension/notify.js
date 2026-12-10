(() => {
  const PP_NOTIFY_VERSION = "0.6.3";
  if (window.__ppNotifyVersion === PP_NOTIFY_VERSION) return;
  if (window.__ppNotify) {
    console.warn("[PP-fix] older watcher is already running; reload the page to load", PP_NOTIFY_VERSION);
    return;
  }
  window.__ppNotify = true;
  window.__ppNotifyVersion = PP_NOTIFY_VERSION;
  console.log("[PP-fix] notification watcher loaded", PP_NOTIFY_VERSION, location.href);

  const RETRY_DELAY_MS = 8000;
  const MAX_ATTEMPTS = 3;
  const MATCH_LIMIT = 40;
  const BRIGHT_STRENGTHS = [1.0, 1.7, 2.4];
  const DARK_STRENGTHS = [1.0, 1.5, 2.0];

  const frameState = new Map(); // frameId -> { attempts, lastAt, direction }
  const busy = new Set(); // `${barcode}|${photoIndex}|${kind}`
  const failed = new Map(); // `${barcode}|${photoIndex}|${kind}` -> timestamp
  const feedbackLogged = new Map(); // fingerprint -> timestamp
  const slotSyncAt = new Map(); // part -> timestamp
  const FEEDBACK_TTL_MS = 10 * 60 * 1000;
  const SLOT_SYNC_MS = 4000;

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

  function toast(text, color) {
    const host = document.createElement("div");
    host.style.cssText = [
      "position:fixed",
      "left:16px",
      "bottom:16px",
      "z-index:2147483647",
      "max-width:380px",
      "padding:10px 14px",
      "border-radius:12px",
      "font:600 13px/1.4 system-ui,-apple-system,Segoe UI,sans-serif",
      "color:#f5e9ff",
      "background:" + (color || "linear-gradient(115deg,#4c1d95,#7c3aed,#a855f7)"),
      "border:1px solid #d8b4fe",
      "box-shadow:0 12px 36px rgba(76,29,149,.55)",
      "pointer-events:none"
    ].join(";");
    host.textContent = text;
    document.documentElement.appendChild(host);
    setTimeout(() => host.remove(), 4500);
  }

  function brightnessKind(text) {
    const value = String(text || "").toLowerCase();
    if (!value) return null;
    if (
      /title|backstamp|reshoot|are these the right|add a (closer )?photo|wrong photo|lot spread|overlap|question/.test(value)
    ) {
      return null;
    }
    if (
      /backdrop.{0,30}(grey|gray)|(grey|gray).{0,30}backdrop|brighten|too dark|underexposed|increase.{0,20}light|washed out|lighting|exposure|white background/.test(value)
    ) {
      return "brighten";
    }
    if (/too bright|overexposed|blown out|glare|reduce.{0,20}light|too much light/.test(value)) {
      return "darken";
    }
    return null;
  }

  function notificationKind(text) {
    const bright = brightnessKind(text);
    if (bright) return { kind: bright, autoFix: true, severity: "warn" };
    const value = String(text || "").toLowerCase();
    if (!value) return { kind: "other", autoFix: false, severity: "info" };
    if (/shadow|softbox|hard light|harsh light|reflection|glare|glossy/.test(value)) {
      return { kind: "lighting", autoFix: false, severity: "warn" };
    }
    if (/backdrop|background|grey|gray|white background|paper|seam|shadow band/.test(value)) {
      return { kind: "background", autoFix: false, severity: "warn" };
    }
    if (/blur|out of focus|soft focus|not sharp|unsharp|shake/.test(value)) {
      return { kind: "focus", autoFix: false, severity: "warn" };
    }
    if (/color|white balance|tint|cast|yellow|blue|green/.test(value)) {
      return { kind: "color", autoFix: false, severity: "warn" };
    }
    if (/crop|too small|too large|zoom|framing|cut off|off.?center|not centered/.test(value)) {
      return { kind: "framing", autoFix: false, severity: "warn" };
    }
    if (/duplicate|similar|same photo|repeated|overlap/.test(value)) {
      return { kind: "duplicate", autoFix: false, severity: "warn" };
    }
    if (/label|stamp|serial|model number|part number|backstamp|marking/.test(value)) {
      return { kind: "label", autoFix: false, severity: "warn" };
    }
    if (/wrong part|wrong item|title|lot spread|question|reshoot|add a (closer )?photo/.test(value)) {
      return { kind: "request", autoFix: false, severity: "info" };
    }
    return { kind: "other", autoFix: false, severity: "info" };
  }

  function imageFingerprint(barcode, photoIndex) {
    if (!barcode || !photoIndex) return "";
    const cards = Array.from(document.querySelectorAll(".bi-card"));
    const card = cards.find((node) => {
      const badge = node.querySelector(".part-number-badge");
      return badge && badge.textContent.trim().toLowerCase() === String(barcode).toLowerCase();
    });
    if (!card) return "";
    const wrappers = Array.from(card.querySelectorAll(".thumbnail-wrapper")).filter(
      (wrapper) => !wrapper.classList.contains("placeholder-box") && wrapper.querySelector("img")
    );
    const wrapper = wrappers[photoIndex - 1];
    if (!wrapper) return "";
    const image = wrapper.querySelector("img");
    const src = wrapper.getAttribute("data-img") || (image && image.src) || "";
    let hash = 0;
    for (let index = 0; index < src.length; index += 1) {
      hash = ((hash * 31) + src.charCodeAt(index)) | 0;
    }
    return String(hash);
  }

  function logFeedback(barcode, photoIndex, text, info, extra) {
    if (!barcode) return;
    const kind = info && info.kind ? info.kind : "other";
    const imageHash = imageFingerprint(barcode, photoIndex);
    const fingerprint = [barcode, photoIndex || 0, kind, imageHash, String(text || "").slice(0, 160)].join("|");
    const now = Date.now();
    const last = feedbackLogged.get(fingerprint) || 0;
    if (last && now - last < FEEDBACK_TTL_MS) return;
    feedbackLogged.set(fingerprint, now);
    if (feedbackLogged.size > 2000) {
      const cutoff = now - FEEDBACK_TTL_MS;
      for (const [key, value] of feedbackLogged) {
        if (value < cutoff) feedbackLogged.delete(key);
      }
    }
    send({
      type: "pipeline:feedback",
      part: barcode,
      barcode,
      photoIndex: photoIndex || 0,
      slotIndex: photoIndex || 0,
      text: String(text || ""),
      kind,
      severity: (info && info.severity) || "warn",
      imageHash,
      capturedAt: new Date().toISOString(),
      pageUrl: location.href,
      ...(extra || {})
    });
  }

  function requestSlotSync(barcode) {
    if (!barcode) return;
    const now = Date.now();
    if (now - (slotSyncAt.get(barcode) || 0) < SLOT_SYNC_MS) return;
    slotSyncAt.set(barcode, now);
    send({ type: "pipeline:sync-slots", part: barcode });
  }

  function aiDone(card) {
    const agent = card.querySelector(".ai-agent");
    if (!agent) return false;
    const raw = agent.getAttribute("data-state");
    if (!raw) return true;
    try {
      const parsed = JSON.parse(raw);
      return !Array.isArray(parsed) || parsed[1] === "done";
    } catch (error) {
      return true;
    }
  }

  function cardPart(card) {
    const badge = card.querySelector(".part-number-badge");
    return badge ? badge.textContent.trim() : "";
  }

  async function handle(barcode, photoIndex, text, kind) {
    const key = barcode + "|" + photoIndex + "|" + kind;
    if (busy.has(key)) return;
    const failedAt = failed.get(key) || 0;
    if (Date.now() - failedAt < 60000) return;

    const matchResponse = await send({
      type: "pipeline:matchphoto",
      barcode,
      photoIndex
    });
    if (!matchResponse.ok || !matchResponse.match) {
      console.warn("[PP-fix] match failed", barcode, photoIndex, matchResponse.error, text);
      failed.set(key, Date.now());
      return;
    }
    const match = matchResponse.match;
    if (match.matched === false || (typeof match.distance === "number" && match.distance > MATCH_LIMIT)) {
      console.warn("[PP-fix] no pipeline match", barcode, photoIndex, "distance", match.distance, text);
      failed.set(key, Date.now());
      return;
    }

    const frameId = match.frameId;
    const strengths = kind === "darken" ? DARK_STRENGTHS : BRIGHT_STRENGTHS;
    let state = frameState.get(frameId) || { attempts: 0, lastAt: 0, direction: kind };
    if (state.direction !== kind || Date.now() - state.lastAt > 120000) {
      state = { attempts: 0, lastAt: 0, direction: kind };
    }
    if (state.attempts >= MAX_ATTEMPTS) {
      console.warn("[PP-fix] giving up on", frameId, "after", state.attempts, "attempts");
      failed.set(key, Date.now());
      return;
    }
    if (Date.now() - state.lastAt < RETRY_DELAY_MS) return;

    const strength = strengths[Math.min(state.attempts, strengths.length - 1)];
    busy.add(key);
    state.lastAt = Date.now();
    frameState.set(frameId, state);
    console.log("[PP-fix]", kind, barcode, "photo", photoIndex, "frame", frameId,
      "attempt", state.attempts + 1, "strength", strength, "distance", match.distance);

    const response = await send({
      type: "pipeline:fixlight",
      barcode,
      photoIndex,
      frameId,
      direction: kind,
      strength
    });
    busy.delete(key);
    logFeedback(
      barcode,
      photoIndex,
      "auto-fix " + kind + " x" + strength + (response.ok ? " applied" : " failed"),
      { kind: "auto-fix", severity: response.ok ? "info" : "warn" },
      {
        frameId,
        stageId: match ? match.stageId : "",
        autoFix: {
          direction: kind,
          strength,
          result: response.ok ? "applied" : "failed",
          error: response.ok ? "" : String(response.error || "")
        }
      }
    );
    requestSlotSync(barcode);

    if (!response.ok) {
      console.warn("[PP-fix] fix failed", barcode, photoIndex, response.error);
      failed.set(key, Date.now());
      return;
    }
    state.attempts += 1;
    state.lastAt = Date.now();
    frameState.set(frameId, state);
    console.log("[PP-fix] replaced", response);
    toast(
      (kind === "darken" ? "Darkened" : "Brightened") + " photo " + photoIndex +
      " on " + barcode + " (try " + state.attempts + ")"
    );
  }

  function scan() {
    const cards = document.querySelectorAll(".bi-card");
    for (const card of cards) {
      const barcode = cardPart(card);
      if (!barcode) continue;
      const rows = card.querySelectorAll(".ai-agent-row");
      for (const row of rows) {
        if (!row.classList.contains("ai-agent-row-flag")) continue;
        let photo = parseInt(row.getAttribute("data-photo") || "0", 10);
        const textNode = row.querySelector(".ai-agent-row-text");
        const text = textNode ? textNode.textContent.trim() : "";
        if (!text) continue;
        if (!photo) {
          const match = text.match(/(?:photo|image|picture|slot)\s*#?\s*(\d+)/i);
          if (match) photo = parseInt(match[1], 10);
        }
        const info = notificationKind(text);
        logFeedback(barcode, photo, text, info);
        if (!aiDone(card) || !info.autoFix || !photo) continue;
        handle(barcode, photo, text, info.kind);
      }
      requestSlotSync(barcode);
    }
  }

  let pending = 0;
  function schedule() {
    if (pending) return;
    pending = setTimeout(() => {
      pending = 0;
      scan();
    }, 250);
  }

  const grid = document.getElementById("itemsContainer");
  if (grid && "MutationObserver" in window) {
    const observer = new MutationObserver(schedule);
    observer.observe(grid, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["class", "data-state", "title"]
    });
  }
  setInterval(schedule, 1200);
  schedule();
})();
