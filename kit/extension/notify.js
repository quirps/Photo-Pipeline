(() => {
  const PP_NOTIFY_VERSION = "0.5.0";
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
  // Item conditions from the station → shown as rows inside the card's
  // existing "Photo check" notifications (.ai-agent).
  // ---------------------------------------------------------------------
  function conditionSignature(conditions) {
    return JSON.stringify((conditions || []).map((entry) => (entry.text || "").toLowerCase()));
  }

  function prettyLabel(label) {
    const value = String(label || "").trim();
    if (!value || /^condition$/i.test(value)) return "";
    return value.replace(/([a-z])([A-Z])/g, "$1 $2") + ": ";
  }

  function injectConditionNotifications(card, data) {
    const conditions = (data && data.conditions) || [];
    const existing = card.querySelector(".pp-condition-rows");
    if (!conditions.length) {
      if (existing) existing.remove();
      return;
    }
    const signature = conditionSignature(conditions);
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
    title.textContent = "Item condition";
    title.style.cssText = "font:700 11px/1.4 system-ui,-apple-system,Segoe UI,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:#5eead4;margin:2px 0 2px;";
    rows.appendChild(title);

    conditions.slice(0, 4).forEach((condition) => {
      const row = document.createElement("div");
      row.className = "ai-agent-row pp-condition-row";
      row.style.cssText = "display:flex;gap:8px;align-items:flex-start;margin:3px 0;padding:6px 8px;border-radius:8px;border-left:3px solid #2dd4bf;background:rgba(13,148,136,.12);color:#ccfbf1;";
      const icon = document.createElement("i");
      icon.className = "bi bi-info-circle ai-agent-row-icon";
      icon.style.cssText = "color:#2dd4bf;margin-top:2px;flex:none;";
      const text = document.createElement("span");
      text.className = "ai-agent-row-text";
      text.textContent = prettyLabel(condition.label) + condition.text;
      row.append(icon, text);
      rows.appendChild(row);
    });
    console.log("[PP-fix] conditions shown", data && data.partNumber, conditions);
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
      if (!aiDone(card)) continue;
      const barcode = cardPart(card);
      if (!barcode) continue;
      const rows = card.querySelectorAll(".ai-agent-row");
      for (const row of rows) {
        if (!row.classList.contains("ai-agent-row-flag")) continue;
        const photo = parseInt(row.getAttribute("data-photo") || "0", 10);
        if (!photo) continue;
        const textNode = row.querySelector(".ai-agent-row-text");
        const text = textNode ? textNode.textContent.trim() : "";
        const kind = brightnessKind(text);
        if (!kind) continue;
        handle(barcode, photo, text, kind);
      }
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
