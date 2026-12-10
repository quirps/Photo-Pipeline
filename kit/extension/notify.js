(() => {
  const PP_NOTIFY_VERSION = "0.6.2";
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
  const itemDetailCache = new Map(); // part -> normalized item details (conditions, title, ...)
  const itemDetailLoading = new Set();
  const itemDetailFailed = new Map(); // part -> timestamp
  const analysisCache = new Map(); // part -> { needs, analyzer }
  const analysisLoading = new Set();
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

  // ---------------------------------------------------------------------
  // Item conditions from the station â†’ shown as rows inside the card's
  // existing "Photo check" notifications (.ai-agent).
  // ---------------------------------------------------------------------
  function conditionSignature(needs) {
    return JSON.stringify((needs || []).map((need) => (need.label || "").toLowerCase()));
  }

  // Only surface a notification for a real, photographable defect, and say what
  // to shoot. Generic condition text ("good pre-owned condition", "edge wear",
  // "surface wear", "some wear") is dropped because it names no specific defect.
  const DEFECT_RULES = [
    [/(discolou?r|stain|yellow|foxing|water damage|tarnish)/i, "Discoloration", "close-up of the stains/discoloration"],
    [/(scuff|scratch|scraped|rubbed)/i, "Scuffs", "close-up of the scuffs or scratches"],
    [/(\bring\b|binder|spine|hinge|alignment)/i, "Spine/rings", "shot showing rings, spine and alignment"],
    [/(tear|rip|crease|folded|bent)/i, "Tears/creases", "close-up of the tear or crease"],
    [/(chip|crack|broken|missing|loose|detach|split)/i, "Damage", "close-up of the damage or missing part"],
    [/(fad|sun[- ]?faded|bleach)/i, "Fading", "shot of the faded area"],
    [/(writ|ink|pencil|mark|sticker|residue|label)/i, "Markings", "close-up of the markings/labels"],
    [/(dent|ding|crush|puncture)/i, "Dents", "close-up of the dent or puncture"],
  ];

  function defectNeeds(text) {
    const value = String(text || "");
    const out = [];
    for (const [pattern, label, prompt] of DEFECT_RULES) {
      if (out.some((need) => need.label === label)) continue;
      if (pattern.test(value)) out.push({ label, prompt });
    }
    return out;
  }

  function conditionsToNeeds(conditions) {
    const needs = [];
    for (const condition of conditions || []) {
      const text = [condition && condition.label, condition && condition.text]
        .filter(Boolean)
        .join(" ");
      for (const need of defectNeeds(text)) {
        if (!needs.some((entry) => entry.label === need.label)) needs.push(need);
      }
    }
    return needs.slice(0, 3);
  }

  function injectConditionNotifications(card, data) {
    const needs = conditionsToNeeds((data && data.conditions) || []);
    const existing = card.querySelector(".pp-condition-rows");
    if (!needs.length) {
      if (existing) existing.remove();
      return;
    }
    const signature = conditionSignature(needs);
    if (existing && existing.getAttribute("data-pp-sig") === signature) return;
    if (existing) existing.remove();

    let host = card.querySelector(".ai-agent");
    let rows;
    if (!host) {
      host = document.createElement("div");
      host.className = "ai-agent pp-condition-agent";
      rows = document.createElement("div");
      rows.className = "pp-condition-rows";
      host.appendChild(rows);
      const body = card.querySelector(".bi-card-body");
      if (body && body.parentNode === card) card.insertBefore(host, body);
      else card.appendChild(host);
    } else {
      rows = document.createElement("div");
      rows.className = "pp-condition-rows";
      const header = host.querySelector(".ai-agent-header");
      if (header && header.parentNode === host) header.insertAdjacentElement("afterend", rows);
      else host.insertBefore(rows, host.firstChild);
    }
    rows.setAttribute("data-pp-sig", signature);

    const title = document.createElement("div");
    title.textContent = "Needs a photo";
    title.style.cssText = "font:700 11px/1.4 system-ui,-apple-system,Segoe UI,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:#5eead4;margin:2px 0 2px;";
    rows.appendChild(title);

    needs.forEach((need) => {
      const row = document.createElement("div");
      row.className = "ai-agent-row pp-condition-row";
      row.style.cssText = "display:flex;gap:8px;align-items:flex-start;margin:3px 0;padding:6px 8px;border-radius:8px;border-left:3px solid #2dd4bf;background:rgba(13,148,136,.12);color:#ccfbf1;";
      const icon = document.createElement("i");
      icon.className = "bi bi-camera ai-agent-row-icon";
      icon.style.cssText = "color:#2dd4bf;margin-top:2px;flex:none;";
      const text = document.createElement("span");
      text.className = "ai-agent-row-text";
      text.textContent = need.label + " â€” " + need.prompt;
      row.append(icon, text);
      rows.appendChild(row);
    });
    console.log("[PP-fix] needs shown", data && data.partNumber, needs);
  }

  async function ensureCardCondition(card) {
    const part = cardPart(card);
    if (!part) return;
    if (itemDetailCache.has(part)) {
      injectConditionNotifications(card, itemDetailCache.get(part));
      return;
    }
    if (itemDetailLoading.has(part)) return;
    const failedAt = itemDetailFailed.get(part) || 0;
    if (Date.now() - failedAt < 120000) return;
    itemDetailLoading.add(part);
    try {
      const response = await send({
        type: "pipeline:condition",
        partNumber: part
      });
      if (!response.ok || !response.condition) {
        throw new Error(response.error || "no item details");
      }
      itemDetailCache.set(part, response.condition);
      injectConditionNotifications(card, response.condition);
    } catch (error) {
      itemDetailFailed.set(part, Date.now());
      console.warn("[PP-fix] item details fetch failed", part, error.message || error);
    } finally {
      itemDetailLoading.delete(part);
    }
  }

  // ---------------------------------------------------------------------
  // Optional "photo needs" panel (teal) derived from the same details,
  // shown only on the target card.
  // ---------------------------------------------------------------------
  function panelSignature(needs) {
    return JSON.stringify((needs || []).map((need) => (need.prompt || need.label || "").toLowerCase()));
  }

  function injectAnalysisPanel(card, data) {
    const needs = (data && data.needs) || [];
    const existing = card.querySelector(".pp-photo-needs");
    if (!needs.length) {
      if (existing) existing.remove();
      return;
    }
    const signature = panelSignature(needs);
    if (existing && existing.getAttribute("data-pp-sig") === signature) return;
    if (existing) existing.remove();

    const panel = document.createElement("div");
    panel.className = "pp-photo-needs";
    panel.setAttribute("data-pp-sig", signature);
    panel.style.cssText = [
      "margin:8px 12px 10px",
      "padding:10px 12px",
      "border-radius:12px",
      "background:linear-gradient(180deg,#0b2e2b,#06201e)",
      "border:2px solid #2dd4bf",
      "color:#ccfbf1",
      "font:13px/1.45 system-ui,-apple-system,Segoe UI,sans-serif",
      "box-shadow:0 8px 26px rgba(13,148,136,.28)"
    ].join(";");

    const header = document.createElement("div");
    header.style.cssText = "display:flex;align-items:center;gap:8px;margin-bottom:6px;";
    const dot = document.createElement("span");
    dot.style.cssText = "width:9px;height:9px;border-radius:50%;background:#2dd4bf;box-shadow:0 0 10px #2dd4bf;";
    const title = document.createElement("strong");
    title.textContent = "Photo needs from condition";
    title.style.cssText = "font-size:13px;letter-spacing:.02em;color:#5eead4;";
    const badge = document.createElement("span");
    badge.textContent = data.analyzer === "llm" ? "AI" : "RULES";
    badge.style.cssText = "margin-left:auto;font-size:10px;letter-spacing:.08em;padding:2px 7px;border-radius:999px;background:rgba(45,212,191,.16);border:1px solid rgba(45,212,191,.5);color:#99f6e4;";
    header.append(dot, title, badge);

    const list = document.createElement("div");
    list.style.cssText = "display:flex;flex-direction:column;gap:4px;";
    needs.slice(0, 6).forEach((need) => {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;gap:8px;align-items:flex-start;color:#ccfbf1;";
      const bullet = document.createElement("span");
      bullet.textContent = "\u25AA";
      bullet.style.cssText = "color:#2dd4bf;line-height:1.4;";
      const text = document.createElement("span");
      text.textContent = need.prompt || need.label || "";
      row.append(bullet, text);
      list.appendChild(row);
    });
    panel.append(header, list);

    const anchor = card.querySelector(".ai-agent");
    if (anchor && anchor.parentNode === card) {
      card.insertBefore(panel, anchor.nextSibling);
    } else {
      const body = card.querySelector(".bi-card-body");
      if (body && body.parentNode === card) card.insertBefore(panel, body);
      else card.appendChild(panel);
    }
  }

  async function ensureTargetAnalysis() {
    const target = document.querySelector(".bi-card.pp-target");
    if (!target) return;
    const part = cardPart(target);
    if (!part) return;
    const info = itemDetailCache.get(part);
    if (!info) return;
    const text = [info.conditionDescription, info.description].filter(Boolean).join(" ").trim();
    if (!text) return;
    if (analysisCache.has(part)) {
      injectAnalysisPanel(target, analysisCache.get(part));
      return;
    }
    if (analysisLoading.has(part)) return;
    analysisLoading.add(part);
    try {
      const response = await send({
        type: "pipeline:analyze-condition",
        condition: {
          partNumber: part,
          title: info.title || "",
          conditionDescription: info.conditionDescription || "",
          description: info.description || ""
        }
      });
      if (!response.ok || !response.analysis) throw new Error(response.error || "analysis failed");
      analysisCache.set(part, response.analysis);
      injectAnalysisPanel(target, response.analysis);
      console.log("[PP-fix] condition needs", part, response.analysis.analyzer, response.analysis.needs);
    } catch (error) {
      console.warn("[PP-fix] condition analysis failed", part, error.message || error);
    } finally {
      analysisLoading.delete(part);
    }
  }

  function scan() {
    const cards = document.querySelectorAll(".bi-card");
    for (const card of cards) {
      const hasNotifications = card.querySelector(".ai-agent");
      if (hasNotifications || card.classList.contains("pp-target")) {
        ensureCardCondition(card);
      }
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
    ensureTargetAnalysis();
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
