(() => {
  const PP_SESSIONS_VERSION = "0.7.13";
  console.log("[PP-sess] sessions.js injected", PP_SESSIONS_VERSION, location.href);

  function ppContextAlive() {
    try {
      return Boolean(chrome && chrome.runtime && chrome.runtime.id);
    } catch (error) {
      return false;
    }
  }

  // After an extension reload/update the old content script stays in the page
  // but its extension context is dead, so re-injection used to see
  // ``window.__ppSessions`` and bail — leaving a dead Sessions button. Take over
  // when the running instance is a different version or has stopped heartbeating.
  const ppBeatAge = Date.now() - (window.__ppSessionsBeat || 0);
  if (
    window.__ppSessions &&
    window.__ppSessionsVersion === PP_SESSIONS_VERSION &&
    ppBeatAge < 6000
  ) {
    return;
  }
  if (window.__ppSessions) {
    console.warn("[PP-sess] replacing stale session manager (beat age " + ppBeatAge + "ms)");
  }
  window.__ppSessions = true;
  window.__ppSessionsVersion = PP_SESSIONS_VERSION;
  window.__ppSessionsBeat = Date.now();
  console.log("[PP-sess] session manager loaded", PP_SESSIONS_VERSION, location.href);

  const SESSION_KEY = "pp-session-id";
  const SCAN_KEY = "pp-scan-selector";
  const SNAPSHOT_DELAY_MS = 1200;
  const MAX_IMAGES = 7;

  let sessionId = "";
  let restoring = false;
  let snapshotTimer = 0;
  let snapshotRunning = false;
  let snapshotAgain = false;
  let started = false;
  let learning = false;

  const hashCache = new Map();
  const sentImages = new Set();
  const previewCache = new Map();
  const itemInfoSent = new Set();
  const itemInfoRetryAt = new Map();
  let itemInfoRunning = false;
  let autoCaptureTimer = 0;
  let lastAutoSig = "";

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  // Sessions are day-scoped on the server; match its YYYY-MM-DD day key in the
  // operator's local timezone so a fresh tab never adopts yesterday's session.
  function localDay() {
    const now = new Date();
    const pad = (value) => String(value).padStart(2, "0");
    return now.getFullYear() + "-" + pad(now.getMonth() + 1) + "-" + pad(now.getDate());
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
  // Snapshot the page into a plain structure.
  // ---------------------------------------------------------------------
  function readCards() {
    const container = document.getElementById("itemsContainer");
    if (!container) return [];
    const out = [];
    for (const card of container.querySelectorAll(".bi-card")) {
      const badge = card.querySelector(".part-number-badge");
      const partNumber = badge ? badge.textContent.trim() : "";
      if (!partNumber) continue;
      const titleNode = card.querySelector(".item-title");
      const title = titleNode ? titleNode.textContent.trim() : "";
      const images = [];
      for (const wrapper of card.querySelectorAll(".thumbnail-wrapper")) {
        if (wrapper.classList.contains("placeholder-box")) continue;
        const img = wrapper.querySelector("img");
        if (!img) continue;
        const data = wrapper.getAttribute("data-img") || img.src || "";
        if (!data.startsWith("data:") || data.length < 64) continue;
        images.push({ data, width: img.naturalWidth || null, height: img.naturalHeight || null });
      }
      out.push({ partNumber, title, images });
    }
    return out;
  }

  async function hashDataUrl(dataUrl) {
    if (hashCache.has(dataUrl)) return hashCache.get(dataUrl);
    let hex = "";
    try {
      const comma = dataUrl.indexOf(",");
      const binary = atob(comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl);
      const bytes = new Uint8Array(binary.length);
      for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
      const digest = await crypto.subtle.digest("SHA-256", bytes);
      hex = Array.from(new Uint8Array(digest)).map((byte) => byte.toString(16).padStart(2, "0")).join("");
    } catch (error) {
      let value = 0x811c9dc5;
      for (let index = 0; index < dataUrl.length; index += 1) {
        value ^= dataUrl.charCodeAt(index);
        value = Math.imul(value, 0x01000193);
      }
      hex = ("00000000" + (value >>> 0).toString(16)).slice(-8) + ("00000000" + (dataUrl.length >>> 0).toString(16)).slice(-8);
    }
    if (hashCache.size > 2000) hashCache.clear();
    hashCache.set(dataUrl, hex);
    return hex;
  }

  // ---------------------------------------------------------------------
  // Session persistence
  // ---------------------------------------------------------------------
  async function ensureSession() {
    if (sessionId) return sessionId;
    const response = await send({ type: "pipeline:session-create" });
    if (!response.ok || !response.session) throw new Error(response.error || "could not create session");
    sessionId = response.session.id;
    sessionStorage.setItem(SESSION_KEY, sessionId);
    sentImages.clear();
    console.log("[PP-sess] created session", sessionId);
    return sessionId;
  }

  function scheduleSnapshot(delay) {
    clearTimeout(snapshotTimer);
    snapshotTimer = setTimeout(snapshot, typeof delay === "number" ? delay : SNAPSHOT_DELAY_MS);
  }

  function cardSignature(cards) {
    return (cards || []).map((card) =>
      String(card.partNumber || "") + ":" +
      (card.images || []).map((image) => (image.data || "").length).join(",")
    ).join("|");
  }

  async function captureItemInfoForCards(cards, force) {
    if (itemInfoRunning) return;
    itemInfoRunning = true;
    try {
      for (const card of cards || []) {
        const part = String(card.partNumber || "").trim();
        const key = part.toLowerCase();
        if (!part || itemInfoSent.has(key)) continue;
        if (!force && (itemInfoRetryAt.get(key) || 0) > Date.now()) continue;
        const response = await send({ type: "pipeline:capture-item-info", partNumber: part });
        if (response && response.ok) {
          itemInfoSent.add(key);
          itemInfoRetryAt.delete(key);
        } else {
          itemInfoRetryAt.set(key, Date.now() + 30000);
          console.warn("[PP-sess] item-info capture failed", part, response && response.error);
        }
      }
    } finally {
      itemInfoRunning = false;
    }
  }

  // Only the focused, visible tab may create/restore/snapshot a session. Several
  // Bulk Imaging tabs are often open at once; without this every background tab
  // created its own session and snapshotted the same cards, flooding the panel
  // with duplicate sessions.
  function tabActive() {
    try {
      return document.visibilityState === "visible" && document.hasFocus();
    } catch (error) {
      return !document.hidden;
    }
  }

  async function autoCaptureCurrentPage(force) {
    if (restoring || snapshotRunning) return;
    if (!tabActive()) return;
    const cards = readCards();
    if (!cards.length) return;
    const sig = cardSignature(cards);
    const missingInfo = cards.some((card) => !itemInfoSent.has(String(card.partNumber || "").toLowerCase()));
    if (!force && sig === lastAutoSig && !missingInfo) return;
    lastAutoSig = sig;
    try {
      await snapshot();
    } catch (error) {
      console.warn("[PP-sess] auto capture failed", error.message || error);
    }
  }

  function scheduleAutoCapture(delay) {
    clearTimeout(autoCaptureTimer);
    autoCaptureTimer = setTimeout(() => autoCaptureCurrentPage(false), typeof delay === "number" ? delay : 3500);
  }

  async function snapshot() {
    if (restoring) return;
    if (!tabActive()) return;
    const cards = readCards();
    // Never auto-write an empty card list. A blank or not-yet-rendered page used
    // to create empty sessions (and could wipe a real one); a reload mid-paint
    // must never destroy the operator's saved session.
    if (!cards.length) return;
    if (snapshotRunning) {
      snapshotAgain = true;
      return;
    }
    snapshotRunning = true;
    try {
      await ensureSession();
      const payloadCards = [];
      for (const card of cards) {
        const images = [];
        for (const image of card.images.slice(0, MAX_IMAGES)) {
          const hash = await hashDataUrl(image.data);
          if (!sentImages.has(hash)) {
            const put = await send({
              type: "pipeline:session-image-put",
              id: sessionId,
              hash,
              dataUrl: image.data
            });
            if (!put.ok) {
              console.warn("[PP-sess] image upload failed", hash, put.error);
              continue;
            }
            sentImages.add(hash);
          }
          images.push({ hash, width: image.width, height: image.height });
        }
        payloadCards.push({ partNumber: card.partNumber, title: card.title, images });
      }
      const response = await send({
        type: "pipeline:session-snapshot",
        id: sessionId,
        cards: payloadCards
      });
      if (!response.ok) {
        if (/not found|previous day/i.test(response.error || "")) {
          console.warn("[PP-sess] session expired; creating a new one", response.error);
          sessionStorage.removeItem(SESSION_KEY);
          sessionId = "";
          sentImages.clear();
          setBadge("expired", "warn");
          return;
        }
        setBadge("save failed", "bad");
        console.warn("[PP-sess] snapshot failed", response.error);
        return;
      }
      if (sentImages.size > 4000) sentImages.clear();
      setBadge(payloadCards.length + " cards", "ok");
      setGuardLine();
      captureItemInfoForCards(payloadCards).catch((error) => {
        console.warn("[PP-sess] item-info capture error", error.message || error);
      });
    } catch (error) {
      setBadge("offline", "bad");
      console.warn("[PP-sess] snapshot error", error.message || error);
    } finally {
      snapshotRunning = false;
      if (snapshotAgain) {
        snapshotAgain = false;
        scheduleSnapshot(500);
      }
    }
  }

  async function restoreSession(id, auto) {
    if (restoring || !id) return false;
    if (!auto) {
      const existing = readCards().length;
      if (existing && !window.confirm("This tab already has " + existing + " card(s). Restore this session and add any missing cards?")) {
        return false;
      }
    }
    restoring = true;
    setBadge("restoring...", "warn");
    let success = false;
    try {
      const response = await send({
        type: "pipeline:session-restore",
        id,
        inputSelector: localStorage.getItem(SCAN_KEY) || ""
      });
      if (!response.ok) {
        setBadge("restore failed", "bad");
        toast("Restore failed: " + (response.error || "unknown"));
        return false;
      }
      const result = response.result || {};
      const added = result.added || 0;
      const failures = (result.results || []).filter((entry) => entry && entry.error);
      sessionId = id;
      sessionStorage.setItem(SESSION_KEY, id);
      for (const hash of result.hashes || []) sentImages.add(hash);
      success = true;
      setBadge(added + " restored", "ok");
      if (failures.length) {
        toast("Restored " + added + " card(s); " + failures.length + " failed. Check the console.");
        console.warn("[PP-sess] restore failures", failures);
      } else {
        toast("Restored session with " + added + " card(s).");
      }
      setButtonState();
    } catch (error) {
      setBadge("restore failed", "bad");
      toast("Restore failed: " + (error.message || error));
    } finally {
      restoring = false;
      refreshList();
    }
    return success;
  }

  async function autoRestoreIfNeeded() {
    const bound = sessionStorage.getItem(SESSION_KEY) || "";
    if (!bound) return;
    sessionId = bound;
    setButtonState();
    const ok = await restoreSession(bound, true);
    if (!ok) {
      // Do not risk overwriting the saved copy with new work.
      sessionStorage.removeItem(SESSION_KEY);
      sessionId = "";
      sentImages.clear();
      setButtonState();
    }
  }

  // A tab with no binding always starts a new session; an existing session is
  // only adopted when the operator explicitly restores it from the panel or
  // reloads a tab that already holds its own sessionStorage binding.
  async function startNewSession() {
    sessionStorage.removeItem(SESSION_KEY);
    sessionId = "";
    sentImages.clear();
    const id = await ensureSession();
    setButtonState();
    setBadge("new session", "ok");
    refreshList();
    return id;
  }

  // UI: discrete top icon + sessions panel (shadow DOM)
  // ---------------------------------------------------------------------
  const host = document.createElement("div");
  host.setAttribute("data-pp-sessions", "1");
  host.style.cssText = "position:fixed;top:0;left:0;right:0;z-index:2147483601;pointer-events:none;display:flex;justify-content:center;";
  const shadow = host.attachShadow({ mode: "open" });
  shadow.innerHTML = `
    <style>
      :host { all: initial; }
      * { box-sizing: border-box; }
      .icon {
        display: flex; align-items: center; gap: 7px;
        height: 30px; padding: 0 11px;
        border-radius: 999px;
        background: rgba(18,21,26,.82);
        border: 1px solid #3a4250;
        color: #cfd6e2;
        font: 600 11.5px/1 system-ui, -apple-system, Segoe UI, sans-serif;
        cursor: pointer; user-select: none;
        opacity: .82; transition: opacity .15s ease, border-color .15s ease;
        box-shadow: 0 6px 20px rgba(0,0,0,.35);
        backdrop-filter: blur(6px);
        pointer-events: auto;
        margin-top: 8px;
      }
      .icon:hover { opacity: 1; border-color: #7c3aed; }
      .icon .dot { width: 7px; height: 7px; border-radius: 50%; background: #6b7280; }
      .icon .dot.ok { background: #34d399; }
      .icon .dot.warn { background: #f5b94c; }
      .icon .dot.bad { background: #f87171; }
      .panel {
        position: fixed; top: 46px; left: 50%; transform: none;
        width: min(390px, 92vw); max-height: 72vh;
        display: none; flex-direction: column;
        background: #12151a; border: 1px solid #333b47; border-radius: 14px;
        box-shadow: 0 24px 70px rgba(0,0,0,.6);
        color: #e8eaee;
        font: 12.5px/1.4 system-ui, -apple-system, Segoe UI, sans-serif;
        overflow: hidden;
        pointer-events: auto;
      }
      .panel.open { display: flex; }
      .phead { display: flex; align-items: center; gap: 8px; padding: 11px 13px; border-bottom: 1px solid #262b33; }
      .phead strong { font-size: 13px; }
      .phead .guard { margin-left: auto; color: #8b95a3; font-size: 11px; }
      .phead .guard.ok { color: #6ee7b7; }
      .phead .guard.bad { color: #fca5a5; }
      .list { overflow: auto; padding: 6px; }
      .sess { border: 1px solid #2a3039; border-radius: 10px; margin: 4px 2px; background: #171b21; }
      .sess.current { border-color: #7c3aed; box-shadow: 0 0 0 1px rgba(124,58,237,.35); }
      .srow { display: flex; align-items: center; gap: 8px; padding: 8px 10px; }
      .seq {
        min-width: 22px; height: 22px; border-radius: 999px;
        display: inline-flex; align-items: center; justify-content: center;
        background: #241b38; border: 1px solid #6d4bb0; color: #d8c7ff;
        font-weight: 700; font-size: 11px;
      }
      .smeta { flex: 1; min-width: 0; color: #9aa2ad; font-size: 11.5px; }
      .smeta b { color: #e8eaee; font-weight: 600; }
      .srow button {
        font: inherit; font-size: 11px; font-weight: 600;
        color: #f7ecff; background: #2a2140; border: 1px solid #6d4bb0;
        border-radius: 7px; padding: 4px 8px; cursor: pointer;
      }
      .srow button.danger { color: #fecaca; background: #2a1417; border-color: #5b2a2a; padding: 4px 7px; }
      .srow button:disabled { opacity: .5; cursor: default; }
      .cards { display: none; border-top: 1px solid #262b33; max-height: 190px; overflow: auto; padding: 6px; }
      .sess.expanded .cards { display: block; }
      .card-row { display: flex; gap: 8px; align-items: center; padding: 4px 4px; }
      .card-row img { width: 38px; height: 38px; border-radius: 6px; object-fit: cover; background: #0b0d10; flex: none; border: 1px solid #2a3039; }
      .card-row .ci { min-width: 0; }
      .card-row .pn { font: 700 11.5px ui-monospace, Consolas, monospace; color: #c4a6ff; }
      .card-row .ti { color: #9aa2ad; font-size: 11px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 290px; }
      .empty { color: #8b95a3; text-align: center; padding: 18px 10px; }
      .pfoot { display: flex; flex-wrap: wrap; gap: 8px; padding: 9px 11px; border-top: 1px solid #262b33; }
      .pfoot button {
        flex: 1; font: inherit; font-size: 11px; font-weight: 600;
        color: #e9dcff; background: #241b38; border: 1px solid #6d4bb0;
        border-radius: 8px; padding: 6px 8px; cursor: pointer;
      }
      .pfoot button.primary { color: #f7ecff; background: linear-gradient(115deg,#4c1d95,#7c3aed,#a855f7); border-color: #b58cff; }
      .toast {
        position: fixed; left: 50%; bottom: 22px; transform: translateX(-50%);
        background: #12301f; border: 1px solid #2f7a55; color: #c9f7e1;
        padding: 9px 14px; border-radius: 10px; font: 600 12px/1.4 system-ui, sans-serif;
        box-shadow: 0 14px 40px rgba(0,0,0,.5); opacity: 0; pointer-events: none;
        transition: opacity .18s ease;
      }
      .toast.show { opacity: 1; }
      .learn { position: fixed; inset: 0; z-index: 2147483647; cursor: crosshair; background: rgba(124,58,237,.08); border: 2px dashed #a855f7; }
      .learn .hint { position: fixed; top: 60px; left: 50%; transform: translateX(-50%); background: #241b38; color: #e9dcff; border: 1px solid #6d4bb0; border-radius: 10px; padding: 10px 14px; font: 600 13px system-ui; }
    </style>
    <div class="icon" id="icon" title="Saved sessions">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="7" width="13" height="13" rx="2"></rect><path d="M7 3h12a2 2 0 0 1 2 2v12"></path></svg>
      <span id="icon-label">Sessions</span>
      <span class="dot" id="dot"></span>
    </div>
    <div class="panel" id="panel">
      <div class="phead"><strong>Saved sessions</strong><span class="guard" id="guard">checking…</span></div>
      <div class="list" id="list"><div class="empty">Loading…</div></div>
      <div class="pfoot">
        <button id="new" type="button">New session</button>
        <button id="save" class="primary" type="button">Save now</button>
        <button id="capture" type="button">Capture batch</button>
        <button id="batch" type="button">Batch page</button>
        <button id="stage" type="button">Staging</button>
        <button id="scan" type="button">Set scan box</button>
        <button id="close" type="button">Close</button>
      </div>
    </div>
    <div class="toast" id="toast"></div>
  `;

  const $ = (id) => shadow.getElementById(id);

  function toast(text) {
    const el = $("toast");
    el.textContent = text;
    el.classList.add("show");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => el.classList.remove("show"), 3800);
  }

  function setBadge(text, tone) {
    $("icon-label").textContent = text || "Sessions";
    $("dot").className = "dot " + (tone || "");
  }

  function setButtonState() {
    const save = $("save");
    save.textContent = sessionId ? "Save now" : "Start session";
  }

  function setGuardLine() {
    send({ type: "pipeline:session-list" }).then((response) => {
      if (!response.ok) return;
      const guard = response.guard || {};
      const line = $("guard");
      line.textContent = "Day guard " + (guard.ok ? "OK" : "FAILED") + " · " + (response.sessions || []).length + " saved";
      line.className = "guard " + (guard.ok ? "ok" : "bad");
    });
  }

  function sessionTime(iso) {
    const value = new Date(iso).getTime();
    if (!Number.isFinite(value)) return "";
    return new Date(value).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  }

  async function loadPreview(sessEl, session) {
    const box = sessEl.querySelector(".cards");
    if (!box || box.getAttribute("data-loaded") === "1") return;
    box.setAttribute("data-loaded", "1");
    const cards = (session.cards || []).slice(0, 80);
    if (!cards.length) {
      box.innerHTML = '<div class="empty">No cards saved.</div>';
      return;
    }
    for (const card of cards) {
      const row = document.createElement("div");
      row.className = "card-row";
      const img = document.createElement("img");
      img.alt = "";
      const info = document.createElement("div");
      info.className = "ci";
      const pn = document.createElement("div");
      pn.className = "pn";
      pn.textContent = card.partNumber || "";
      const ti = document.createElement("div");
      ti.className = "ti";
      ti.textContent = card.title || "";
      info.append(pn, ti);
      row.append(img, info);
      box.appendChild(row);
      if (card.primary) {
        loadPreviewImage(session.id, card.primary).then((url) => { if (url) img.src = url; });
      }
    }
  }

  async function loadPreviewImage(id, hash) {
    const key = id + "|" + hash;
    if (previewCache.has(key)) return previewCache.get(key);
    const response = await send({ type: "pipeline:session-image", id, hash });
    const url = response.ok ? response.dataUrl : "";
    if (previewCache.size > 600) previewCache.clear();
    previewCache.set(key, url);
    return url;
  }

  let sessionsCache = [];

  function renderList(listing) {
    sessionsCache = listing.sessions || [];
    const list = $("list");
    list.textContent = "";
    if (!sessionsCache.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "No sessions saved today yet.";
      list.appendChild(empty);
      return;
    }
    for (const session of sessionsCache) {
      const el = document.createElement("div");
      el.className = "sess" + (session.id === sessionId ? " current" : "");
      el.setAttribute("data-id", session.id);

      const row = document.createElement("div");
      row.className = "srow";
      const seq = document.createElement("span");
      seq.className = "seq";
      seq.textContent = String(session.seq || "");
      const meta = document.createElement("span");
      meta.className = "smeta";
      meta.innerHTML = "<b>" + (session.cardCount || 0) + " cards</b> · " +
        sessionTime(session.createdAt) + " · " + (session.imageCount || 0) + " photos";
      const restore = document.createElement("button");
      restore.type = "button";
      restore.textContent = session.id === sessionId ? "Reload" : "Restore";
      restore.addEventListener("click", (event) => {
        event.stopPropagation();
        restoreSession(session.id, false);
      });
      const del = document.createElement("button");
      del.type = "button";
      del.className = "danger";
      del.textContent = "\u2715";
      del.title = "Delete this saved session";
      del.addEventListener("click", async (event) => {
        event.stopPropagation();
        if (!window.confirm("Delete saved session " + (session.seq || "") + " (" + (session.cardCount || 0) + " cards)?")) return;
        const response = await send({ type: "pipeline:session-delete", id: session.id });
        if (!response.ok) {
          toast("Delete failed: " + (response.error || "unknown"));
          return;
        }
        if (session.id === sessionId) {
          sessionStorage.removeItem(SESSION_KEY);
          sessionId = "";
          setButtonState();
        }
        toast("Deleted session " + (session.seq || "") + ".");
        refreshList();
      });
      row.append(seq, meta, restore, del);

      const cards = document.createElement("div");
      cards.className = "cards";
      el.append(row, cards);
      el.addEventListener("mouseenter", () => {
        el.classList.add("expanded");
        loadPreview(el, session);
      });
      el.addEventListener("mouseleave", () => el.classList.remove("expanded"));
      row.addEventListener("click", () => {
        el.classList.toggle("expanded");
        if (el.classList.contains("expanded")) loadPreview(el, session);
      });
      list.appendChild(el);
    }
  }

  async function refreshList() {
    const response = await send({ type: "pipeline:session-list" });
    if (!response.ok) {
      $("list").innerHTML = '<div class="empty">Server unreachable.</div>';
      $("guard").textContent = "offline";
      $("guard").className = "guard bad";
      return;
    }
    renderList(response);
    const guard = response.guard || {};
    const line = $("guard");
    line.textContent = "Day guard " + (guard.ok ? "OK" : "FAILED") + " · " + (response.sessions || []).length + " saved";
    line.className = "guard " + (guard.ok ? "ok" : "bad");
  }

  function openPanel(open) {
    const panel = $("panel");
    const shouldOpen = typeof open === "boolean" ? open : !panel.classList.contains("open");
    if (shouldOpen) {
      try {
        const icon = $("icon").getBoundingClientRect();
        const width = Math.min(390, Math.max(260, window.innerWidth - 16));
        const left = Math.max(8, Math.min(window.innerWidth - width - 8, icon.left + icon.width / 2 - width / 2));
        const maxHeight = Math.min(window.innerHeight * 0.72, 520);
        let top = icon.bottom + 8;
        if (top + maxHeight > window.innerHeight - 8) top = Math.max(8, icon.top - maxHeight - 8);
        panel.style.width = width + "px";
        panel.style.left = left + "px";
        panel.style.top = top + "px";
        panel.style.maxHeight = maxHeight + "px";
      } catch (error) { /* fall back to the CSS position */ }
    }
    panel.classList.toggle("open", shouldOpen);
    panel.style.display = shouldOpen ? "flex" : "none";
    if (shouldOpen) refreshList();
  }

  window.__ppSessionsOpen = () => openPanel(true);

  let iconOpenedAt = 0;
  $("icon").addEventListener("pointerdown", (event) => {
    event.preventDefault();
    if (!$("panel").classList.contains("open")) {
      openPanel(true);
      iconOpenedAt = Date.now();
    }
  });
  $("icon").addEventListener("click", (event) => {
    if (Date.now() - iconOpenedAt < 400) return;
    openPanel();
  });
  document.addEventListener("pp-sessions-toggle", () => openPanel(true));
  $("close").addEventListener("click", () => openPanel(false));
  $("stage").addEventListener("click", async () => {
    let id = sessionId || sessionStorage.getItem(SESSION_KEY) || "";
    if (!id && typeof window.__ppSessionsEnsure === "function") {
      id = (await window.__ppSessionsEnsure()) || "";
    }
    const response = await send({ type: "pipeline:open-stage", session: id });
    if (!response.ok) {
      toast("Could not open staging: " + (response.error || "unknown"));
      return;
    }
    toast(id ? "Opened staging for " + id + "." : "Opened staging (all parts).");
  });
  $("new").addEventListener("click", async () => {
    try {
      const id = await startNewSession();
      toast("Started a new session " + id + ".");
    } catch (error) {
      toast("Could not start a new session: " + (error.message || error));
    }
  });
  $("save").addEventListener("click", async () => {
    const cards = readCards();
    if (!cards.length) {
      toast("No cards on the page to save yet.");
      return;
    }
    if (!sessionId) {
      try { await ensureSession(); } catch (error) { toast("Could not start a session: " + (error.message || error)); return; }
    }
    await snapshot();
    toast("Saved " + cards.length + " card(s) to session " + (sessionId || "") + ".");
  });
  $("capture").addEventListener("click", async () => {
    const cards = readCards();
    if (!cards.length) {
      toast("No cards on the page to capture yet.");
      return;
    }
    try {
      await ensureSession();
      await snapshot();
      await captureItemInfoForCards(cards, true);
      toast("Captured " + cards.length + " card(s) to batch staging.");
    } catch (error) {
      toast("Capture failed: " + (error.message || error));
    }
  });
  $("batch").addEventListener("click", async () => {
    const id = sessionStorage.getItem(SESSION_KEY) || sessionId || "";
    const response = await send({ type: "pipeline:open-batch", session: id });
    if (!response.ok) {
      toast("Could not open batch staging: " + (response.error || "unknown"));
      return;
    }
    toast("Opened batch staging.");
  });

  $("scan").addEventListener("click", () => startLearn());
  $("scan").title = "Tell the extension which input the scanner/manual part entry uses.";

  function startLearn() {
    if (learning) return;
    learning = true;
    openPanel(false);
    toast("Click the part-number / scanner input once.");
    const done = (event) => {
      const target = event.target;
      const el = target && target.nodeType === 1 ? target.closest("input, textarea") : null;
      document.removeEventListener("click", done, true);
      learning = false;
      if (!el || (el.tagName !== "INPUT" && el.tagName !== "TEXTAREA")) {
        toast("That was not an input. Try 'Set scan box' again.");
        return;
      }
      const selector = cssSelector(el);
      localStorage.setItem(SCAN_KEY, selector);
      toast("Scan box saved: " + selector);
      console.log("[PP-sess] scan selector saved", selector);
    };
    document.addEventListener("click", done, true);
    setTimeout(() => {
      if (!learning) return;
      document.removeEventListener("click", done, true);
      learning = false;
      toast("Set scan box cancelled.");
    }, 15000);
  }

  function cssSelector(el) {
    if (el.id) return "#" + CSS.escape(el.id);
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && parts.length < 6) {
      let sel = node.tagName.toLowerCase();
      if (node.getAttribute("name")) sel += '[name="' + node.getAttribute("name").replace(/"/g, '\\"') + '"]';
      else if (node.getAttribute("placeholder")) sel += '[placeholder="' + node.getAttribute("placeholder").replace(/"/g, '\\"') + '"]';
      else if (typeof node.className === "string" && node.className.trim()) {
        sel += "." + CSS.escape(node.className.trim().split(/\s+/)[0]);
      }
      parts.unshift(sel);
      node = node.parentElement;
      if (node && node.id) { parts.unshift("#" + CSS.escape(node.id)); break; }
    }
    return parts.join(" > ");
  }

  // ---------------------------------------------------------------------
  // Observing the page
  // ---------------------------------------------------------------------
  function observe() {
    const resume = () => {
      if (tabActive()) scheduleAutoCapture(500);
    };
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("focus", resume);
    const grid = document.getElementById("itemsContainer");
    if (grid && "MutationObserver" in window) {
      let queued = false;
      const observer = new MutationObserver(() => {
        if (restoring) return;
        if (queued) return;
        queued = true;
        requestAnimationFrame(() => {
          queued = false;
          setButtonState();
          scheduleAutoCapture(3500);
        });
      });
      observer.observe(grid, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["data-img", "class"]
      });
    }
  }

  function waitFor(condition, timeoutMs) {
    return new Promise((resolve) => {
      const startedAt = Date.now();
      const timer = setInterval(() => {
        let value = null;
        try { value = condition(); } catch (error) { value = null; }
        if (value) {
          clearInterval(timer);
          resolve(value);
        } else if (Date.now() - startedAt > timeoutMs) {
          clearInterval(timer);
          resolve(null);
        }
      }, 150);
    });
  }

  async function init() {
    if (started) return;
    started = true;
    // Remove any stale/dead instance left after an extension reload so the
    // Sessions icon always re-mounts fresh (no duplicate, no dead button).
    document.querySelectorAll("[data-pp-sessions]").forEach((node) => node.remove());
    (document.body || document.documentElement).appendChild(host);
    const mountUi = () => {
      window.__ppSessionsLoaded = true;
      console.log("[PP-sess] sessions button mounted");
      setTimeout(() => {
        try {
          const rect = $("icon").getBoundingClientRect();
          if (!rect.width || !rect.height) {
            console.warn("[PP-sess] icon has no size; check page CSS");
          } else {
            console.log("[PP-sess] icon rect", Math.round(rect.left), Math.round(rect.top), Math.round(rect.width), Math.round(rect.height));
          }
        } catch (error) { /* ignore */ }
      }, 700);
      setButtonState();
    };
    if (!tabActive()) {
      // Background tab: do nothing until the operator actually switches to it.
      const wake = () => {
        if (!tabActive()) return;
        document.removeEventListener("visibilitychange", wake);
        window.removeEventListener("focus", wake);
        mountUi();
        continueInit().catch((error) => console.warn("[PP-sess] init failed", error.message || error));
      };
      document.addEventListener("visibilitychange", wake);
      window.addEventListener("focus", wake);
      return;
    }
    mountUi();
    await continueInit();
  }

  async function continueInit() {
    const grid = await waitFor(() => document.getElementById("itemsContainer"), 15000);
    if (!grid) {
      // Not a Bulk Imaging page (or it renders late): the Sessions panel should
      // still list saved sessions instead of sitting on "Loading…" forever.
      setBadge("sessions", "");
      refreshList();
      return;
    }
    // Give the page a moment in case it restores its own cards after paint.
    await sleep(1400);
    if (document.hidden) {
      // Still initialize; the observer will snapshot when visible.
    }
    const initial = readCards();
    let bound = sessionStorage.getItem(SESSION_KEY) || "";
    if (bound) {
      const listing = await send({ type: "pipeline:session-list" });
      const match = listing && listing.ok
        ? (listing.sessions || []).find((s) => s.id === bound)
        : null;
      // Drop a binding from a previous day (or a deleted session) so a new tab
      // does not inherit "Save now" for a session we can no longer write to.
      if (listing && listing.ok && (!match || match.day !== localDay())) {
        console.log("[PP-sess] dropping stale session binding", bound);
        sessionStorage.removeItem(SESSION_KEY);
        sessionId = "";
        bound = "";
      }
    }
    if (initial.length === 0) {
      if (bound) {
        await autoRestoreIfNeeded();
      } else {
        // Fresh tab (no sessionStorage binding): always start a new session.
        // Existing sessions are only restored explicitly from the panel.
        try {
          await ensureSession();
          setButtonState();
          setBadge("new session", "ok");
        } catch (error) {
          setBadge("offline", "bad");
          console.warn("[PP-sess] could not start a session", error.message || error);
        }
      }
    } else {
      // The page already had cards at load; do not overwrite a stale binding.
      sessionId = "";
      sessionStorage.removeItem(SESSION_KEY);
      setButtonState();
    }
    observe();
    if (readCards().length) scheduleAutoCapture(2500);
    refreshList();
  }

  window.__ppSessionsEnsure = async () => {
    try {
      if (readCards().length) {
        await ensureSession();
        await snapshot();
      }
    } catch (error) {
      console.warn("[PP-sess] ensure session failed", error.message || error);
    }
    return sessionStorage.getItem(SESSION_KEY) || sessionId || "";
  };

  // Heartbeat + orphan detection. A live instance refreshes the beat; one whose
  // extension context died (after a reload) clears itself so a fresh injection
  // can re-mount the Sessions button instead of inheriting a dead copy.
  setInterval(() => {
    if (!ppContextAlive()) {
      if (window.__ppSessionsVersion === PP_SESSIONS_VERSION) {
        window.__ppSessions = false;
        window.__ppSessionsBeat = 0;
      }
      try { host.remove(); } catch (error) { /* ignore */ }
      return;
    }
    if (window.__ppSessionsVersion === PP_SESSIONS_VERSION) {
      window.__ppSessionsBeat = Date.now();
    }
  }, 1500);

  // Periodic safety net: if cards appeared/changed without a mutation we saw,
  // still capture the open session to batch staging (debounced, no-op when the
  // card signature and GetItem captures are already current).
  setInterval(() => {
    if (tabActive() && !restoring && readCards().length) scheduleAutoCapture(300);
  }, 15000);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
