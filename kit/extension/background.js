importScripts("pp-logic.js");

const SERVER = "http://127.0.0.1:8787";
const MAX_IMAGES = 7;
const AUTO_PUSH_QUIET_MS = 3000;

function newReqId() {
  try {
    if (typeof crypto !== "undefined" && crypto.randomUUID) {
      return crypto.randomUUID().replace(/-/g, "").slice(0, 16);
    }
  } catch (error) { /* fall through */ }
  return (Date.now().toString(16) + Math.random().toString(16).slice(2)).slice(0, 16);
}

// Fire-and-forget structured log to the local server so extension actions show
// up in the same log/correlation stream as the phone and server.
function serverLog(stage, event, fields, level, reqId) {
  try {
    const rid = reqId || newReqId();
    const body = Object.assign({ stage: stage, event: event, level: level || "info", reqId: rid }, fields || {});
    fetch(SERVER + "/api/log", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Pipeline-Request": rid },
      body: JSON.stringify(body),
      keepalive: true
    }).catch(() => {});
  } catch (error) { /* logging must never break the flow */ }
}

async function getJson(path) {
  const response = await fetch(SERVER + path, { cache: "no-store" });
  if (!response.ok) throw new Error(path + " returned " + response.status);
  return response.json();
}

async function getStatus() {
  const data = await getJson("/api/items");
  const active = data.active || "";
  const item = (data.items || []).find((entry) => entry.barcode === active) || null;
  const frames = item ? item.frames || [] : [];
  return {
    active,
    activeAt: data.activeAt || "",
    frames: frames.length,
    staged: frames.filter((frame) => frame.stage && frame.stage.status === "done").length,
    approved: frames.filter((frame) => frame.decision === "approved").length,
    items: (data.items || []).map((entry) => ({
      barcode: entry.barcode,
      frames: (entry.frames || []).length,
      staged: (entry.frames || []).filter((frame) => frame.stage && frame.stage.status === "done").length,
      approved: (entry.frames || []).filter((frame) => frame.decision === "approved").length
    }))
  };
}

async function getManifest(barcode) {
  return getJson("/api/items/" + encodeURIComponent(barcode) + "/manifest");
}

async function getStaged(barcode) {
  return getJson("/api/items/" + encodeURIComponent(barcode) + "/staged");
}

async function selectBarcode(barcode) {
  const value = String(barcode || "").trim();
  if (!value) throw new Error("A part number is required.");
  const reqId = newReqId();
  const response = await fetch(SERVER + "/api/selection", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Pipeline-Request": reqId },
    body: JSON.stringify({ barcode: value })
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    serverLog("extension", "select-failed", { barcode: value, status: response.status, error: data.error }, "warning", reqId);
    throw new Error(data.error || ("select returned " + response.status));
  }
  serverLog("extension", "select", { barcode: value }, "info", reqId);
  return response.json();
}

async function clearSelection() {
  const response = await fetch(SERVER + "/api/items/active/clear", { method: "POST" });
  if (!response.ok) throw new Error("clear returned " + response.status);
  return response.json();
}

async function sessionCreate() {
  const response = await fetch(SERVER + "/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}"
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || ("create session returned " + response.status));
  return data.session;
}

async function sessionList() {
  return getJson("/api/sessions");
}

async function sessionDelete(id) {
  const response = await fetch(SERVER + "/api/sessions/" + encodeURIComponent(id), { method: "DELETE" });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || ("delete returned " + response.status));
  }
  return response.json();
}

async function sessionSnapshot(id, cards) {
  const response = await fetch(SERVER + "/api/sessions/" + encodeURIComponent(id), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cards })
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || ("snapshot returned " + response.status));
  return data;
}

async function sessionImage(id, hash) {
  return fetchDataUrl(
    SERVER + "/api/sessions/" + encodeURIComponent(id) + "/image/" + encodeURIComponent(hash)
  );
}

async function sessionImagePut(id, hash, dataUrl) {
  const response = await fetch(
    SERVER + "/api/sessions/" + encodeURIComponent(id) + "/image/" + encodeURIComponent(hash),
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dataUrl })
    }
  );
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || ("image upload returned " + response.status));
  return data;
}

async function sessionRestore(tabId, id, inputSelector) {
  if (!tabId) throw new Error("No tab to restore into.");
  const session = await getJson("/api/sessions/" + encodeURIComponent(id));
  // Prefer the CURRENT staged frames for each part (the same source the relay
  // uses) so restoring never reverts a card to an old, partial snapshot. Only
  // fall back to the saved snapshot images when a part has no staged frames.
  const current = await getJson("/api/stage/parts?session=" + encodeURIComponent(id)).catch(() => null);
  const byPart = new Map();
  if (current && Array.isArray(current.parts)) {
    for (const part of current.parts) {
      const key = String(part.partNumber || part.barcode || "").toLowerCase();
      if (key) byPart.set(key, part);
    }
  }
  const results = [];
  const hashes = [];
  let added = 0;
  for (const card of session.cards || []) {
    const partNumber = String(card.partNumber || "").trim();
    if (!partNumber) continue;
    const staged = byPart.get(partNumber.toLowerCase());
    if (staged) {
      const ids = ((staged.selected && staged.selected.length ? staged.selected : (staged.frames || []).map((f) => f.frameId)) || []).map(String);
      if (ids.length) {
        try {
          const res = await stageRelay(staged.partNumber || staged.barcode || partNumber, ids, tabId);
          results.push({ part: partNumber, added: res.added, total: res.total, staged: true });
          if (res.ok) added += 1;
        } catch (error) {
          results.push({ part: partNumber, error: String(error.message || error), staged: true });
        }
        continue;
      }
    }
    const images = [];
    for (const image of card.images || []) {
      if (image.hash) hashes.push(image.hash);
      try {
        images.push(await fetchDataUrl(SERVER + image.url));
      } catch (error) {
        console.warn("[PP-sess] image fetch failed", partNumber, image.hash, error);
      }
    }
    try {
      const response = await chrome.scripting.executeScript({
        target: { tabId },
        world: "MAIN",
        func: restoreOneCardInPage,
        args: [{ partNumber, images, inputSelector: inputSelector || "" }]
      });
      const result = response && response[0] ? response[0].result : null;
      if (result) {
        results.push(result);
        if (!result.error) added += 1;
      } else {
        results.push({ part: partNumber, error: "no result" });
      }
    } catch (error) {
      results.push({ part: partNumber, error: String(error.message || error) });
    }
  }
  return { added, results, cardCount: (session.cards || []).length, hashes };
}

function readTabSessionId() {
  try {
    return window.sessionStorage.getItem("pp-session-id") || "";
  } catch (error) {
    return "";
  }
}

async function tabSessionId(tabId) {
  if (!tabId) return "";
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      world: "ISOLATED",
      func: readTabSessionId
    });
    return (results && results[0] && results[0].result) || "";
  } catch (error) {
    return "";
  }
}

// Staged parts, scoped to the SAME main page the operator is on (by that tab's
// session). Without this, a tab bound to one Bulk page would be handed every
// other page's parts and push them into the wrong page.
async function getStageParts(tabId, sessionId) {
  let sid = String(sessionId || "");
  if (!sid) {
    try { sid = await tabSessionId(tabId); } catch (error) { sid = ""; }
  }
  return getJson("/api/stage/parts" + (sid ? "?session=" + encodeURIComponent(sid) : ""));
}

async function stageContext(preferredTabId) {
  const preferred = Number(preferredTabId || 0);
  // Trust the tab we were explicitly told about first; its URL may not match a
  // legacy pattern.
  if (preferred) {
    try {
      const tab = await chrome.tabs.get(preferred);
      if (tab && tab.id) {
        const sessionId = await tabSessionId(tab.id);
        return { context: { tabId: tab.id, sessionId, title: tab.title || "" } };
      }
    } catch (error) {
      // fall through to a broad search
    }
  }
  const tabs = await chrome.tabs.query({});
  // The company page URL no longer contains "bulkimaging", so match ANY
  // swedemom.com tab (same rule the relay uses) instead of the old URL pattern.
  const company = tabs.filter((tab) => tab.id && isCompanyPage(tab.url));
  if (!company.length) return { context: { tabId: null, sessionId: "", title: "" } };

  let ordered = company.slice().sort((a, b) => (b.lastAccessed || 0) - (a.lastAccessed || 0));
  const active = tabs.find((tab) => tab.active) || null;
  if (active && active.id) {
    const found = company.find((tab) => tab.id === active.id);
    if (found) ordered = [found].concat(ordered.filter((tab) => tab.id !== found.id));
  }

  for (const tab of ordered) {
    const sessionId = await tabSessionId(tab.id);
    if (sessionId) {
      return { context: { tabId: tab.id, sessionId, title: tab.title || "" } };
    }
  }
  return { context: { tabId: ordered[0].id, sessionId: "", title: ordered[0].title || "" } };
}

async function openStage(tabId, sessionId) {
  const params = new URLSearchParams();
  if (sessionId) params.set("session", sessionId);
  if (tabId) params.set("tab", String(tabId));
  const url = SERVER + "/stage" + (params.toString() ? "?" + params.toString() : "");
  const created = await chrome.tabs.create({ url });
  return { tabId: created.id || null, url };
}

async function stageRelay(barcode, frameIds, tabId, sessionId) {
  const reqId = newReqId();
  const ids = Array.isArray(frameIds) ? frameIds.map((value) => String(value)) : [];
  if (!barcode) throw new Error("No part to relay.");
  if (!ids.length) throw new Error("Select at least one photo.");
  if (ids.length > MAX_IMAGES) throw new Error("Select " + MAX_IMAGES + " or fewer photos.");

  const tabs = await chrome.tabs.query({});
  const tab = pickCompanyTab(tabs, tabId);
  if (!tab || !tab.id) throw new Error("Open the company Bulk Imaging page first.");

  const parts = await getStageParts(tab.id, sessionId);
  const key = String(barcode).toLowerCase();
  const part = (parts.parts || []).find(
    (entry) => String(entry.barcode || "").toLowerCase() === key
  );
  if (!part) throw new Error("Part " + barcode + " has no staged photos on this page.");
  const byId = new Map();
  for (const frame of part.frames || []) byId.set(String(frame.frameId), frame);
  const picked = [];
  for (const id of ids) {
    const frame = byId.get(id);
    if (frame) picked.push(frame);
  }
  if (!picked.length) throw new Error("The selected photos are no longer available.");

  const images = [];
  for (const frame of picked.slice(0, MAX_IMAGES)) {
    // A frame the operator reverted stays the raw original, even on re-push.
    const source = frame.useOriginal && (frame.originalAbsoluteUrl || frame.originalUrl)
      ? (frame.originalAbsoluteUrl || (SERVER + frame.originalUrl))
      : SERVER + frame.previewUrl;
    const dataUrl = await fetchDataUrl(source);
    images.push({ frameId: frame.frameId, dataUrl });
  }

  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    world: "MAIN",
    func: setCardPhotosInPage,
    args: [{
      barcode: part.barcode || barcode,
      partNumber: part.partNumber || barcode,
      images
    }]
  });
  const result = results && results[0] ? results[0].result : null;
  if (!result) {
    serverLog("extension", "relay-failed", { barcode: barcode, error: "page rejected" }, "warning", reqId);
    throw new Error("The Bulk Imaging page did not accept the photos.");
  }
  syncSlots(tab.id, part.barcode || barcode).catch(() => {});

  // Mark only the frames that actually attached as relayed (I8). Attached photos
  // are recorded even when the attach was partial so a retry does not re-mark
  // them; the caller still sees a failure and the missing frame ids.
  const attachedIds = Array.isArray(result.frameIds) ? result.frameIds.filter(Boolean) : [];
  const relayedIds = PP.selectRelayedIds(attachedIds);
  if (relayedIds.length) {
    try {
      await fetch(SERVER + "/api/stage/" + encodeURIComponent(part.barcode || barcode) + "/relayed", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Pipeline-Request": reqId },
        body: JSON.stringify({ frameIds: relayedIds })
      });
    } catch (error) {
      console.warn("[PP-stage] could not mark relayed", error);
      serverLog("extension", "relay-mark-failed", { barcode: barcode, frameIds: relayedIds, error: String(error && error.message || error) }, "warning", reqId);
    }
  }
  if (relayedIds.length) {
    try {
      await fetch(SERVER + "/api/stage/" + encodeURIComponent(part.barcode || barcode) + "/published", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Pipeline-Request": reqId },
        body: JSON.stringify({ frameIds: relayedIds })
      });
    } catch (error) { /* best effort */ }
  }
  if (result.ok === false) {
    const missing = Array.isArray(result.missing) ? result.missing : [];
    serverLog("extension", "relay-partial", { barcode: barcode, added: relayedIds.length, missing: missing, error: String(result.error || "") }, "warning", reqId);
    return {
      ok: false,
      added: relayedIds.length,
      total: result.total || images.length,
      frameIds: relayedIds,
      missing: missing,
      error: String(result.error || ("Only " + relayedIds.length + " of " + images.length + " photos attached."))
    };
  }
  serverLog("extension", "relay", { barcode: barcode, requested: ids.length, added: relayedIds.length, total: result.total || images.length }, "info", reqId);
  return {
    ok: true,
    added: relayedIds.length,
    total: result.total || images.length,
    frameIds: relayedIds
  };
}

async function matchPhoto(barcode, image) {
  const response = await fetch(
    SERVER + "/api/items/" + encodeURIComponent(barcode) + "/match-photo",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ image })
    }
  );
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || ("match returned " + response.status));
  }
  return response.json();
}

function ppImageHash(value) {
  const text = String(value || "");
  let hash = 0;
  for (let index = 0; index < text.length; index += 1) {
    hash = ((hash * 31) + text.charCodeAt(index)) | 0;
  }
  return String(hash);
}

async function recordFeedback(tabId, payload) {
  const part = String((payload && (payload.part || payload.barcode || payload.partNumber)) || "").trim();
  if (!part) return { ok: false, error: "missing part" };
  const slotIndex = Math.max(0, Number((payload && (payload.slotIndex || payload.photoIndex)) || 0));
  let order = Array.isArray(payload && payload.orderSnapshot) ? payload.orderSnapshot.map(String) : [];
  let frameId = String((payload && payload.frameId) || "");
  let stageId = String((payload && payload.stageId) || "");
  if (!frameId) {
    try {
      const stored = await chrome.storage.local.get("slotOrder:" + part);
      const entry = stored && stored["slotOrder:" + part];
      if (entry && Array.isArray(entry.order) && entry.order.length) order = entry.order.map(String);
    } catch (error) { /* ignore */ }
    if (!order.length) {
      try {
        const slots = await getJson("/api/items/" + encodeURIComponent(part) + "/slots");
        if (slots && Array.isArray(slots.order)) order = slots.order.map(String);
      } catch (error) { /* ignore */ }
    }
    if (slotIndex > 0 && slotIndex <= order.length) frameId = String(order[slotIndex - 1] || "");
  }
  if (!frameId && slotIndex > 0 && tabId) {
    try {
      const results = await chrome.scripting.executeScript({
        target: { tabId },
        world: "MAIN",
        func: thumbDataUrlInPage,
        args: [{ barcode: part, photoIndex: slotIndex }]
      });
      const info = results && results[0] ? results[0].result : null;
      if (info && info.ok && info.image) {
        const match = await matchPhoto(part, info.image);
        if (match && match.frameId) {
          frameId = String(match.frameId);
          stageId = stageId || String(match.stageId || "");
        }
      }
    } catch (error) { /* keep the event without a frame */ }
  }
  const body = {
    part,
    frameId,
    slotIndex,
    orderSnapshot: order,
    stageId,
    text: String((payload && payload.text) || ""),
    kind: String((payload && payload.kind) || "other"),
    severity: String((payload && payload.severity) || "warn"),
    source: "company-ui",
    capturedAt: String((payload && payload.capturedAt) || new Date().toISOString()),
    pageUrl: String((payload && payload.pageUrl) || ""),
    autoFix: (payload && payload.autoFix) || null,
    match: (payload && payload.match) || null
  };
  let lastError = null;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    try {
      const response = await fetch(SERVER + "/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body)
      });
      if (response.ok) return response.json();
      const data = await response.json().catch(() => ({}));
      lastError = data.error || ("feedback returned " + response.status);
    } catch (error) {
      lastError = String(error.message || error);
    }
    await new Promise((resolve) => setTimeout(resolve, 400 * (attempt + 1)));
  }
  return { ok: false, error: String(lastError || "feedback failed") };
}

function readCardOrderInPage(payload) {
  const part = String((payload && (payload.part || payload.partNumber)) || "").trim().toLowerCase();
  const card = Array.from(document.querySelectorAll("#itemsContainer .bi-card, .bi-card")).find((node) => {
    const badge = node.querySelector(".part-number-badge");
    return badge && String(badge.textContent || "").trim().toLowerCase() === part;
  }) || null;
  if (!card) return { ok: false, error: "card not found" };
  const wrappers = Array.from(card.querySelectorAll(".thumbnail-wrapper")).filter(
    (wrapper) => !wrapper.classList.contains("placeholder-box") && wrapper.querySelector("img")
  );
  const map = (window.__ppFrameByImage && typeof window.__ppFrameByImage === "object")
    ? window.__ppFrameByImage
    : {};
  const hash = (value) => {
    const text = String(value || "");
    let h = 0;
    for (let index = 0; index < text.length; index += 1) h = ((h * 31) + text.charCodeAt(index)) | 0;
    return String(h);
  };
  const slots = wrappers.map((wrapper, index) => {
    const direct = String(wrapper.getAttribute("data-pp-frame-id") || "");
    const image = wrapper.querySelector("img");
    const src = wrapper.getAttribute("data-img") || (image && image.src) || "";
    const frameId = direct || String(map[hash(src)] || "");
    return { index: index + 1, frameId };
  });
  return { ok: true, order: slots.map((slot) => slot.frameId), slots, count: wrappers.length };
}

async function syncSlots(tabId, part) {
  if (!tabId || !part) return { ok: false, error: "missing tab or part" };
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    world: "MAIN",
    func: readCardOrderInPage,
    args: [{ part }]
  });
  const info = results && results[0] ? results[0].result : null;
  if (!info || !info.ok) return { ok: false, error: info ? info.error : "no page result" };
  if (!info.order.some(Boolean)) return { ok: true, skipped: true, order: info.order };
  let order = info.order.map(String);
  let slots = Array.isArray(info.slots) ? info.slots.slice() : [];
  let existing = null;
  try {
    const stored = await chrome.storage.local.get("slotOrder:" + part);
    existing = stored && stored["slotOrder:" + part];
  } catch (error) { /* storage is optional */ }
  if (order.some((value) => !value) && existing && Array.isArray(existing.order) &&
      existing.order.length === order.length) {
    order = order.map((value, index) => value || String(existing.order[index] || ""));
    slots = order.map((frameId, index) => ({ index: index + 1, frameId }));
  }
  if (order.some((value) => !value)) {
    return { ok: true, skipped: true, partial: true, order };
  }
  if (existing && Array.isArray(existing.order) &&
      existing.order.length === order.length &&
      existing.order.every((value, index) => String(value) === String(order[index]))) {
    return { ok: true, unchanged: true, order };
  }
  try {
    await chrome.storage.local.set({
      ["slotOrder:" + part]: { order, slots, at: Date.now() }
    });
  } catch (error) { /* storage is optional */ }
  const response = await fetch(SERVER + "/api/items/" + encodeURIComponent(part) + "/slots", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ order, slots })
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    return { ok: false, error: data.error || ("slots returned " + response.status) };
  }
  return response.json();
}

async function adjustFrame(barcode, frameId, direction, strength) {
  const response = await fetch(
    SERVER + "/api/items/" + encodeURIComponent(barcode) +
    "/frames/" + encodeURIComponent(frameId) + "/adjust",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ direction, strength })
    }
  );
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || ("adjust returned " + response.status));
  }
  const blob = await response.blob();
  const buffer = await blob.arrayBuffer();
  return "data:" + (blob.type || "image/jpeg") + ";base64," + toBase64(buffer);
}

async function analyzeCondition(texts) {
  const response = await fetch(SERVER + "/api/analyze-condition", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(texts)
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || ("analyze returned " + response.status));
  }
  return response.json();
}

async function persistItemInfo(partNumber, info) {
  const part = String(partNumber || "").trim();
  if (!part) throw new Error("partNumber required");
  const payload = {
    source: "extension",
    partNumber: part,
    pageUrl: (info && info.source) || "",
    raw: info ? info.raw : null
  };
  const response = await fetch(SERVER + "/api/items/" + encodeURIComponent(part) + "/item-info", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
  let data = {};
  try { data = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error(data.error || ("item-info returned " + response.status));
  return data;
}

async function captureItemInfo(tabId, partNumber) {
  const part = String(partNumber || "").trim();
  if (!tabId || !part) throw new Error("tab and partNumber required");
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    world: "MAIN",
    func: fetchPartConditionInPage,
    args: [{ partNumber: part }]
  });
  const info = results && results[0] ? results[0].result : null;
  if (!info || !info.ok) {
    throw new Error(info ? (info.error || ("HTTP " + info.status)) : "no GetItem data");
  }
  if (!info.raw) throw new Error("GetItem payload was empty");
  const saved = await persistItemInfo(part, info);
  const item = saved && saved.item ? saved.item : {};
  const specCount = item.specifications ? Object.keys(item.specifications).length : 0;
  serverLog("extension", "item-info", {
    barcode: part,
    title: item.title || "",
    specCount
  });
  return { ok: true, partNumber: part, item, fetchedAt: saved.fetchedAt || "" };
}

async function openBatch(tabId, sessionId) {
  const params = new URLSearchParams();
  if (sessionId) params.set("session", sessionId);
  if (tabId) params.set("tab", String(tabId));
  const url = SERVER + "/batch" + (params.toString() ? "?" + params.toString() : "");
  const created = await chrome.tabs.create({ url });
  return { tabId: created.id || null, url };
}

async function fixLight(tabId, barcode, photoIndex, frameId, direction, strength) {
  if (!tabId) throw new Error("No tab to fix.");
  let match = null;
  if (!frameId) {
    const infoResults = await chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: thumbDataUrlInPage,
      args: [{ barcode, photoIndex }]
    });
    const info = infoResults && infoResults[0] ? infoResults[0].result : null;
    if (!info || !info.ok) throw new Error(info ? info.error : "could not read the photo");
    match = await matchPhoto(barcode, info.image);
    if (!match || !match.frameId) throw new Error("no matching pipeline frame");
    if (match.matched === false) {
      throw new Error("photo did not match a pipeline frame (distance " + match.distance + ")");
    }
    frameId = match.frameId;
  }
  const dataUrl = await adjustFrame(barcode, frameId, direction || "brighten", strength);
  const replaceResults = await chrome.scripting.executeScript({
    target: { tabId },
    world: "MAIN",
    func: replaceCardPhotoInPage,
    args: [{ barcode, photoIndex, dataUrl, frameId }]
  });
  const replaced = replaceResults && replaceResults[0] ? replaceResults[0].result : null;
  if (!replaced || !replaced.ok) {
    throw new Error(replaced ? replaced.error : "could not replace the photo");
  }
  syncSlots(tabId, barcode).catch(() => {});
  return {
    frameId,
    stageId: match ? match.stageId : "",
    distance: match ? match.distance : null,
    replaced,
    strength
  };
}

// Per-photo "revert to original": find the pipeline frame behind the clicked
// thumbnail, fetch that frame's RAW upload (before background removal) and put
// it back in the same slot. Every revert is logged as feedback so the learning
// loop sees exactly which washes the operator rejected and reverted.
async function revertToOriginal(tabId, barcode, photoIndex, frameIdHint) {
  if (!tabId) throw new Error("No company tab to revert in.");
  const part = String(barcode || "").trim();
  if (!part) throw new Error("No part number for that photo.");
  const slot = Math.max(1, Number(photoIndex) || 1);

  let frameId = String(frameIdHint || "").trim();
  let match = null;
  const staged = await getStaged(part);
  const images = Array.isArray(staged.images) ? staged.images : [];
  let entry = frameId ? images.find((image) => String(image.frameId) === frameId) : null;
  if (!entry) {
    // No usable hint (or it points at a frame that is no longer staged):
    // identify the clicked photo by its pixels.
    const infoResults = await chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: thumbDataUrlInPage,
      args: [{ barcode: part, photoIndex: slot }]
    });
    const info = infoResults && infoResults[0] ? infoResults[0].result : null;
    if (!info || !info.ok) throw new Error(info ? info.error : "could not read the photo");
    match = await matchPhoto(part, info.image);
    if (!match || !match.frameId) throw new Error("That photo does not match a pipeline frame.");
    if (match.matched === false) {
      throw new Error("That photo does not match a pipeline frame (distance " + match.distance + ").");
    }
    frameId = String(match.frameId);
    entry = images.find((image) => String(image.frameId) === frameId);
  }

  if (!entry || !entry.originalAbsoluteUrl) {
    throw new Error("No original photo is stored for this frame.");
  }
  const dataUrl = await fetchDataUrl(entry.originalAbsoluteUrl);
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    world: "MAIN",
    func: replaceCardPhotoInPage,
    args: [{ barcode: part, photoIndex: slot, dataUrl, frameId }]
  });
  const replaced = results && results[0] ? results[0].result : null;
  if (!replaced || !replaced.ok) {
    throw new Error(replaced ? replaced.error : "the page did not accept the original photo");
  }

  const order = images.map((image) => String(image.frameId));
  recordFeedback(tabId, {
    part,
    frameId,
    slotIndex: slot,
    orderSnapshot: order,
    stageId: entry.id || "",
    text: "Operator reverted photo #" + slot + " to the un-background-removed original.",
    kind: "revert-original",
    severity: "info",
    autoFix: {
      type: "revert-original",
      frameId,
      stageId: entry.id || "",
      photoIndex: slot,
      matchDistance: match ? match.distance : null,
      stageRule: entry.rule || "",
      similarCount: entry.similarCount || 1
    },
    match: match ? { distance: match.distance, matched: match.matched } : null
  }).catch(() => {});

  syncSlots(tabId, part).catch(() => {});
  return {
    ok: true,
    frameId,
    stageId: entry.id || "",
    photoIndex: slot,
    distance: match ? match.distance : null
  };
}

// Non-destructive sync: ensure every selected staged frame is on the card by
// APPENDING only the ones that are missing. Never clears existing photos, so a
// partial/failed add can never delete photos the operator is using.
async function repairPart(tabId, barcode, sessionId) {
  const tab = pickCompanyTab(await chrome.tabs.query({}), tabId);
  if (!tab || !tab.id) throw new Error("Open the company Bulk Imaging page first.");
  const parts = await getStageParts(tab.id, sessionId);
  const part = (parts.parts || []).find(
    (entry) => String(entry.barcode || "").toLowerCase() === String(barcode).toLowerCase()
  );
  if (!part) throw new Error("Part " + barcode + " is not on this page's staging.");
  const frames = part.frames || [];
  const byId = new Map();
  for (const frame of frames) byId.set(String(frame.frameId), frame);
  const selected = (part.selected && part.selected.length
    ? part.selected
    : frames.map((frame) => frame.frameId)).map(String).slice(0, MAX_IMAGES);

  const infoResults = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    world: "MAIN",
    func: readCardImageInfo,
    args: [{ barcode: part.barcode || barcode }]
  });
  const info = infoResults && infoResults[0] ? infoResults[0].result : null;
  if (!info) throw new Error("Could not read the card.");
  if (!info.exists) {
    // No card yet: create it normally (there is nothing to destroy).
    return stageRelay(part.partNumber || part.barcode || barcode, selected, tab.id, sessionId);
  }

  // Trust the actual image bytes on the card, NOT the data-pp-frame-id tags:
  // those tags go stale when the site re-renders and made repair believe a
  // missing photo was already present (so it was never added).
  const currentImages = new Set(info.images || []);
  let total = (info.images || []).length;
  const additions = [];
  const presentSelected = [];
  for (const id of selected) {
    const frame = byId.get(id);
    if (!frame) continue;
    const source = frame.useOriginal && (frame.originalAbsoluteUrl || frame.originalUrl)
      ? (frame.originalAbsoluteUrl || (SERVER + frame.originalUrl))
      : SERVER + frame.previewUrl;
    const dataUrl = await fetchDataUrl(source);
    if (currentImages.has(dataUrl)) { presentSelected.push(id); continue; }
    if (total + additions.length >= MAX_IMAGES) break;
    additions.push({ frameId: id, dataUrl });
  }

  const markIds = new Set(presentSelected.map(String));

  let addedIds = [];
  let out = null;
  if (additions.length) {
    // Reuse the proven per-file add loop (fresh target each attempt) but with
    // noClear so existing photos are never removed.
    const res = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      world: "MAIN",
      func: setCardPhotosInPage,
      args: [{
        barcode: part.barcode || barcode,
        partNumber: part.partNumber || barcode,
        images: additions,
        noClear: true
      }]
    });
    out = res && res[0] ? res[0].result : null;
    addedIds = out && Array.isArray(out.frameIds) ? out.frameIds : [];
    for (const id of addedIds) markIds.add(String(id));
  }

  const relayedIds = PP.selectRelayedIds(Array.from(markIds));
  // Only record a relay when this pass actually added something. Re-posting the
  // same set on every sweep was a no-op write that fed the sync loop.
  if (addedIds.length && relayedIds.length) {
    try {
      await fetch(SERVER + "/api/stage/" + encodeURIComponent(part.barcode || barcode) + "/relayed", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ frameIds: relayedIds })
      });
    } catch (error) { /* best effort */ }
  }
  if (addedIds.length) syncSlots(tab.id, part.barcode || barcode).catch(() => {});
  // Record the published revision even when nothing was added this pass, so the
  // board's ``dirty`` flag clears and a second click is a true no-op.
  if (relayedIds.length) {
    try {
      await fetch(SERVER + "/api/stage/" + encodeURIComponent(part.barcode || barcode) + "/published", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ frameIds: relayedIds })
      });
    } catch (error) { /* best effort */ }
  }
  return {
    ok: out ? out.ok !== false : true,
    added: addedIds.length,
    total: out && out.total ? out.total : total + addedIds.length,
    frameIds: addedIds
  };
}

async function injectSite(tabId) {
  if (!tabId) throw new Error("No tab to inject into.");
  await chrome.scripting.executeScript({ target: { tabId }, files: ["site.js", "notify.js", "sessions.js"] });
}

function looksLikeBulkPage(url) {
  return /bulkimaging|bulk[-_]imaging/i.test(String(url || ""));
}

// Any non-local swedemom.com tab is a valid company page. The Bulk Imaging URL
// changed and no longer contains "bulkimaging", so this is the reliable test.
function isCompanyPage(url) {
  const text = String(url || "");
  return /swedemom\.com/i.test(text) && !/127\.0\.0\.1|localhost/i.test(text);
}

// Pick the company tab to relay into. Accept ANY swedemom.com page (the bulk
// page's URL does not always contain "bulkimaging"), prefer the tab staging was
// opened from, then the active company tab, then any bulk-imaging tab.
function pickCompanyTab(tabs, preferredId) {
  const isLocal = (url) => /127\.0\.0\.1|localhost/i.test(String(url || ""));
  const company = (tabs || []).filter(
    (tab) => tab && tab.id && /swedemom\.com/i.test(String(tab.url || "")) && !isLocal(tab.url)
  );
  if (!company.length) return null;
  const bulk = company.filter((tab) => looksLikeBulkPage(tab.url));
  const preferred = Number(preferredId || 0);
  if (preferred) {
    const match = company.find((tab) => tab.id === preferred);
    if (match) return match;
  }
  return (
    bulk.find((tab) => tab.active) ||
    company.find((tab) => tab.active) ||
    bulk[0] ||
    company[0] ||
    null
  );
}

function isTargetPage(url) {
  return /swedemom\.com/i.test(String(url || ""));
}

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  const url = (tab && tab.url) || changeInfo.url || "";
  if ((changeInfo.url || changeInfo.status === "complete") && isTargetPage(url)) {
    injectSite(tabId).catch(() => {});
  }
});

chrome.tabs.onActivated.addListener(async (info) => {
  try {
    const tab = await chrome.tabs.get(info.tabId);
    if (isTargetPage(tab && tab.url)) injectSite(info.tabId).catch(() => {});
  } catch (error) {
    // ignore
  }
});

async function injectMatchingTabs() {
  try {
    const tabs = await chrome.tabs.query({});
    for (const tab of tabs) {
      if (!tab.id) continue;
      const url = tab.url || "";
      if (isTargetPage(url)) {
        injectSite(tab.id).catch(() => {});
      }
    }
  } catch (error) {
    // best effort
  }
}

chrome.runtime.onInstalled.addListener(() => { injectMatchingTabs(); });
chrome.runtime.onStartup.addListener(() => { injectMatchingTabs(); });
// Best effort: when the service worker (re)starts after an extension reload,
// re-inject into open tabs so the page overlay + Sessions icon come back
// without needing a manual page refresh.
injectMatchingTabs().catch(() => {});

function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const chunk = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(offset, offset + chunk));
  }
  return btoa(binary);
}

async function fetchDataUrl(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error("image returned " + response.status);
  const blob = await response.blob();
  const buffer = await blob.arrayBuffer();
  const type = blob.type || "image/jpeg";
  return "data:" + type + ";base64," + toBase64(buffer);
}

async function buildPayload(barcode, original) {
  const manifest = await getManifest(barcode);
  if (!manifest || !Array.isArray(manifest.images) || !manifest.images.length) {
    throw new Error("No approved staged images for " + barcode + ".");
  }
  const selected = manifest.images.slice(0, MAX_IMAGES);
  const images = [];
  for (const image of selected) {
    const sourceUrl = (original || image.useOriginal) && image.originalAbsoluteUrl
      ? image.originalAbsoluteUrl
      : (image.previewAbsoluteUrl || image.absoluteUrl);
    const dataUrl = await fetchDataUrl(sourceUrl);
    images.push({
      frameId: image.frameId,
      dataUrl,
      width: image.width,
      height: image.height
    });
  }
  return {
    barcode: manifest.barcode,
    partNumber: manifest.partNumber || manifest.barcode,
    images,
    approved: manifest.count,
    dropped: Math.max(0, manifest.count - selected.length)
  };
}

function pushPageImages(payload) {
  const MAX = 7;
  const partNumber = String(payload.partNumber || payload.barcode || "");
  const key = partNumber.toLowerCase();
  const getItems = () => (typeof items !== "undefined" && Array.isArray(items))
    ? items
    : (Array.isArray(window.items) ? window.items : []);
  const findTarget = () => getItems().find(
    (entry) => String((entry && entry.partNumber) || "").toLowerCase() === key
  ) || null;
  const addFiles = typeof processFilesForItem === "function"
    ? processFilesForItem
    : window.processFilesForItem;
  if (!getItems().length || typeof addFiles !== "function") {
    return Promise.resolve({ ok: false, error: "Bulk page is not ready." });
  }
  let target = findTarget();
  if (!target) {
    return Promise.resolve({ ok: false, error: "Part " + partNumber + " is not on this page." });
  }
  window.__ppPushedFrames = window.__ppPushedFrames || {};
  const pushed = window.__ppPushedFrames[key] || (window.__ppPushedFrames[key] = {});
  const existing = Array.isArray(target.images) ? target.images.length : 0;
  const available = MAX - existing;
  if (available <= 0) {
    return Promise.resolve({ ok: true, added: 0, full: true, total: existing, skipped: (payload.images || []).length });
  }
  const fresh = (payload.images || [])
    .filter((entry) => entry && entry.frameId && !pushed[entry.frameId])
    .slice(0, available);
  if (!fresh.length) {
    return Promise.resolve({ ok: true, added: 0, total: existing, skipped: 0 });
  }
  async function toFile(entry, index) {
    const response = await fetch(entry.dataUrl);
    const blob = await response.blob();
    return new File(
      [blob],
      partNumber + "_auto_" + String(index + 1).padStart(2, "0") + ".jpg",
      { type: blob.type || "image/jpeg" }
    );
  }
  return (async () => {
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const files = [];
    for (let index = 0; index < fresh.length; index += 1) {
      files.push(await toFile(fresh[index], index));
    }
    // Fetching the files awaited; the page may have re-rendered. Resolve again
    // so processFilesForItem does not get a stale item (which dumps files into
    // the global upload area). If it is gone, abort: do NOT fall back to the
    // detached object.
    target = findTarget();
    if (!target) {
      return { ok: false, error: "Part " + partNumber + " disappeared from the page." };
    }
    const before = Array.isArray(target.images) ? target.images.length : 0;
    const toAdd = files.slice(0, Math.max(0, MAX - before));
    if (!toAdd.length) {
      return { ok: true, added: 0, full: true, total: before, skipped: (payload.images || []).length };
    }
    await addFiles(toAdd, target);
    // Only mark frames pushed once the item actually owns them, otherwise they
    // would never be retried. Count the real delta so a partial attach marks
    // exactly the frames that landed (no duplicates on the next poll).
    let after = before;
    const deadline = Date.now() + 4000;
    while (Date.now() < deadline) {
      const current = findTarget();
      after = current && Array.isArray(current.images) ? current.images.length : after;
      if (after >= before + toAdd.length) break;
      await sleep(120);
    }
    const attached = PP.attachCount(before, after, toAdd.length);
    if (attached <= 0) {
      return {
        ok: false,
        added: 0,
        error: "Photos did not attach to " + partNumber + "; check the page upload area."
      };
    }
    const plan = PP.attachedEntries(fresh, attached);
    plan.entries.forEach((entry) => { pushed[entry.frameId] = true; });
    const card = Array.from(document.querySelectorAll("#itemsContainer .bi-card, .bi-card")).find((node) => {
      const badge = node.querySelector(".part-number-badge");
      return badge && String(badge.textContent || "").trim().toLowerCase() === key;
    }) || null;
    const wrappers = card
      ? Array.from(card.querySelectorAll(".thumbnail-wrapper")).filter(
          (wrapper) => !wrapper.classList.contains("placeholder-box") && wrapper.querySelector("img")
        )
      : [];
    const start = Math.max(0, wrappers.length - plan.entries.length);
    window.__ppFrameByImage = window.__ppFrameByImage || {};
    const hashText = (value) => {
      const text = String(value || "");
      let hash = 0;
      for (let index = 0; index < text.length; index += 1) {
        hash = ((hash * 31) + text.charCodeAt(index)) | 0;
      }
      return String(hash);
    };
    plan.entries.forEach((entry, index) => {
      const wrapper = wrappers[start + index];
      if (wrapper && entry && entry.frameId) {
        wrapper.setAttribute("data-pp-frame-id", String(entry.frameId));
      }
      if (entry && entry.frameId && entry.dataUrl) {
        window.__ppFrameByImage[hashText(entry.dataUrl)] = String(entry.frameId);
      }
    });
    return {
      ok: true,
      added: plan.added,
      total: after,
      skipped: (payload.images || []).length - plan.added,
      frameIds: plan.frameIds
    };
  })();
}

function thumbDataUrlInPage(payload) {
  const part = String(payload.barcode || "").toLowerCase();
  const card = Array.from(document.querySelectorAll(".bi-card")).find((c) => {
    const badge = c.querySelector(".part-number-badge");
    return badge && badge.textContent.trim().toLowerCase() === part;
  });
  if (!card) return { ok: false, error: "card not found" };
  const wrappers = Array.from(card.querySelectorAll(".thumbnail-wrapper")).filter(
    (node) => !node.classList.contains("placeholder-box") && node.querySelector("img")
  );
  const wrapper = wrappers[payload.photoIndex - 1];
  if (!wrapper) return { ok: false, error: "photo not found" };
  const img = wrapper.querySelector("img");
  const src = wrapper.getAttribute("data-img") || (img && img.src) || "";
  if (!src.startsWith("data:")) return { ok: false, error: "photo is not a data image" };
  return {
    ok: true,
    image: src,
    width: img ? img.naturalWidth : null,
    height: img ? img.naturalHeight : null
  };
}

function readCardImageInfo(payload) {
  const part = String((payload && payload.barcode) || "").toLowerCase();
  const card = Array.from(document.querySelectorAll(".bi-card")).find((c) => {
    const badge = c.querySelector(".part-number-badge");
    return badge && badge.textContent.trim().toLowerCase() === part;
  });
  if (!card) return { ok: true, exists: false, images: [], frameIds: [] };
  const wrappers = Array.from(card.querySelectorAll(".thumbnail-wrapper")).filter(
    (wrapper) => !wrapper.classList.contains("placeholder-box") && wrapper.querySelector("img")
  );
  const images = [];
  const frameIds = [];
  for (const wrapper of wrappers) {
    const img = wrapper.querySelector("img");
    const data = wrapper.getAttribute("data-img") || (img && img.src) || "";
    if (data) images.push(data);
    const fid = wrapper.getAttribute("data-pp-frame-id");
    if (fid) frameIds.push(String(fid));
  }
  return { ok: true, exists: true, images, frameIds };
}

function replaceCardPhotoInPage(payload) {
  const part = String(payload.barcode || "").toLowerCase();
  const slot = Math.max(0, (Number(payload.photoIndex) || 1) - 1);
  const findCard = () => Array.from(document.querySelectorAll(".bi-card")).find((c) => {
    const badge = c.querySelector(".part-number-badge");
    return badge && badge.textContent.trim().toLowerCase() === part;
  }) || null;
  const wrappersOf = (node) => node
    ? Array.from(node.querySelectorAll(".thumbnail-wrapper")).filter(
        (wrapper) => !wrapper.classList.contains("placeholder-box") && wrapper.querySelector("img")
      )
    : [];
  const dataOf = (wrapper) => {
    if (!wrapper) return "";
    const img = wrapper.querySelector("img");
    return wrapper.getAttribute("data-img") || (img && img.src) || "";
  };
  let card = findCard();
  if (!card) return Promise.resolve({ ok: false, error: "card not found" });
  const old = wrappersOf(card)[slot];
  if (!old) return Promise.resolve({ ok: false, error: "photo not found" });
  const remove = old.querySelector(".remove-btn");
  if (!remove) return Promise.resolve({ ok: false, error: "remove button not found" });
  const getItems = () => (typeof items !== "undefined" && Array.isArray(items))
    ? items
    : (Array.isArray(window.items) ? window.items : []);
  const findTarget = () => getItems().find(
    (entry) => String((entry && entry.partNumber) || "").toLowerCase() === part
  ) || null;
  const addFiles = typeof processFilesForItem === "function"
    ? processFilesForItem
    : window.processFilesForItem;
  let target = findTarget();
  if (!target || typeof addFiles !== "function") {
    return Promise.resolve({ ok: false, error: "page is not ready" });
  }

  // Put the replacement back in the slot the old photo occupied. The site's
  // processFilesForItem only ever appends, so without this the corrected photo
  // becomes the last photo and the light-fix check keeps cycling through the
  // rest of the card. Move the new thumbnail (and its model entry) back so
  // photo #1 stays photo #1.
  function placeBackInSlot(item, reference) {
    card = findCard() || card;
    const list = wrappersOf(card);
    if (!list.length) return false;
    let added = null;
    if (reference) {
      added = list.find((wrapper) => {
        const data = dataOf(wrapper);
        return Boolean(data) && (data === reference ||
          (data.length > 64 && reference.startsWith(data)) ||
          (reference.length > 64 && data.startsWith(reference)));
      }) || null;
    }
    // A re-encoded image may not match byte-for-byte; the site appends, so the
    // last thumbnail is the one just added.
    if (!added) added = list[list.length - 1] || null;
    if (!added) return false;
    const isLast = added === list[list.length - 1];
    const position = Math.min(slot, list.length - 1);
    const anchor = list[position];
    if (anchor && anchor !== added && anchor.parentNode) {
      anchor.parentNode.insertBefore(added, anchor);
    }
    // Mirror the DOM order in the page's item model (what the site submits).
    if (isLast && item && Array.isArray(item.images) && item.images.length > position + 1) {
      const entry = item.images.pop();
      item.images.splice(position, 0, entry);
    }
    return true;
  }
  // Exact markup is captured in snippets/modal-remove.html:
  //   #removeImageModal .modal  ->  #confirmRemoveImage (Remove) / .ds-btn--danger
  const CONFIRM_WORDS = /(remove|delete|confirm|yes|ok|continue)/i;
  const CANCEL_WORDS = /(cancel|close|no\b|keep|back)/i;

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  function clickLikeUser(el) {
    if (!el) return;
    const opts = { bubbles: true, cancelable: true, view: window };
    try {
      el.dispatchEvent(new PointerEvent("pointerdown", opts));
      el.dispatchEvent(new MouseEvent("mousedown", opts));
      el.dispatchEvent(new PointerEvent("pointerup", opts));
      el.dispatchEvent(new MouseEvent("mouseup", opts));
      el.dispatchEvent(new MouseEvent("click", opts));
    } catch (error) {
      try { el.click(); } catch (inner) { /* ignore */ }
    }
  }

  function forceCloseRemoveModal() {
    const modals = Array.from(document.querySelectorAll("#removeImageModal, .modal.show"));
    for (const modal of modals) {
      try {
        const instance = window.bootstrap && window.bootstrap.Modal && window.bootstrap.Modal.getInstance(modal);
        if (instance && typeof instance.hide === "function") instance.hide();
      } catch (error) { /* ignore */ }
      const dismiss = modal.querySelector('[data-bs-dismiss="modal"]');
      if (dismiss && modal.getClientRects().length) {
        try { dismiss.click(); } catch (error) { /* ignore */ }
      }
      modal.classList.remove("show", "in");
      modal.style.display = "none";
      modal.setAttribute("aria-hidden", "true");
      modal.removeAttribute("aria-modal");
    }
    document.querySelectorAll(".modal-backdrop").forEach((node) => node.remove());
    document.body.classList.remove("modal-open");
    document.body.style.removeProperty("overflow");
    document.body.style.removeProperty("padding-right");
  }

  function visibleModal() {
    const exact = document.getElementById("removeImageModal");
    if (exact && exact.getClientRects().length) return exact;
    const selectors = [
      ".modal.show",
      ".modal.in",
      ".swal2-popup",
      "[role='dialog']",
      ".modal-dialog",
      ".modal"
    ];
    for (const selector of selectors) {
      const nodes = Array.from(document.querySelectorAll(selector));
      for (const node of nodes) {
        if (node.getClientRects().length) return node;
      }
    }
    return null;
  }

  function exactConfirmButton() {
    const button =
      document.getElementById("confirmRemoveImage") ||
      document.querySelector("#removeImageModal .ds-btn--danger") ||
      document.querySelector("#removeImageModal .ds-dialog-foot .ds-btn--danger");
    return button && button.getClientRects().length ? button : null;
  }

  function findConfirm(modal) {
    const buttons = Array.from(
      modal.querySelectorAll("button, .btn, .ds-btn, a, [role='button'], .swal2-confirm")
    );
    for (const button of buttons) {
      const text = (button.textContent || "").trim().replace(/\s+/g, " ");
      if (!text || CANCEL_WORDS.test(text)) continue;
      if (CONFIRM_WORDS.test(text)) return button;
    }
    if (modal.id === "removeImageModal") {
      return modal.querySelector(".ds-btn--danger") || null;
    }
    return buttons.find((button) => /danger/i.test(String(button.className))) || null;
  }

  async function waitForDisconnect(ms) {
    const deadline = Date.now() + ms;
    while (old.isConnected && Date.now() < deadline) {
      await sleep(50);
    }
    return !old.isConnected;
  }

  async function confirmRemoval() {
    const deadline = Date.now() + 1800;
    while (Date.now() < deadline) {
      if (!old.isConnected) return true;

      const exact = exactConfirmButton();
      if (exact) {
        console.log("[PP-fix] confirming remove photo (#confirmRemoveImage)");
        clickLikeUser(exact);
        await waitForDisconnect(1200);
        forceCloseRemoveModal();
        return true;
      }

      const modal = visibleModal();
      if (modal) {
        if (!document.__ppRemoveHtmlLogged) {
          document.__ppRemoveHtmlLogged = true;
          console.log("[PP-fix] remove modal html:", modal.outerHTML);
        }
        const button = findConfirm(modal);
        if (button) {
          console.log("[PP-fix] confirming remove modal:", (button.textContent || "").trim());
          clickLikeUser(button);
          await waitForDisconnect(1200);
          forceCloseRemoveModal();
          return true;
        }
      }
      await sleep(60);
    }
    console.log("[PP-fix] no remove modal detected; continuing");
    return false;
  }

  async function attempt() {
    const guard = () => {
      try { forceCloseRemoveModal(); } catch (error) { /* ignore */ }
    };
    // Safety net: if anything stalls, never leave the remove modal or its
    // backdrop blocking the page.
    setTimeout(guard, 2500);
    setTimeout(guard, 6000);
    setTimeout(guard, 12000);
    try {
      const beforeCount = Array.isArray(target.images) ? target.images.length : 0;
      remove.click();
      await confirmRemoval();
      guard();
      const deadline = Date.now() + 1600;
      let removed = !old.isConnected;
      while (!removed && Date.now() < deadline) {
        await sleep(60);
        removed = !old.isConnected ||
          (Array.isArray(target.images) && target.images.length < beforeCount);
      }
      guard();
      if (!removed) {
        return { ok: false, error: "remove photo did not complete (modal closed)" };
      }
      await sleep(150);
      const response = await fetch(payload.dataUrl);
      const blob = await response.blob();
      const file = new File(
        [blob],
        (payload.barcode || "photo") + "_bright.jpg",
        { type: blob.type || "image/jpeg" }
      );
      // Removing re-rendered the list, so refresh the item before adding. A
      // stale item makes the site route the new file to the upload area.
      target = findTarget() || target;
      const base = Array.isArray(target.images) ? target.images.length : 0;
      const added = await Promise.race([
        Promise.resolve(addFiles([file], target)).then(() => true).catch(() => false),
        sleep(5000).then(() => false)
      ]);
      await sleep(200);
      guard();
      setTimeout(guard, 1200);
      setTimeout(guard, 3000);
      if (!added) {
        return { ok: false, error: "adding the replacement photo timed out (modal closed)" };
      }
      const deadline2 = Date.now() + 4000;
      let count = base;
      while (Date.now() < deadline2) {
        const current = findTarget() || target;
        count = Array.isArray(current.images) ? current.images.length : base;
        if (count > base) break;
        await sleep(120);
      }
      if (count <= base) {
        return { ok: false, error: "replacement did not attach; check the page upload area" };
      }
      target = findTarget() || target;
      const moved = placeBackInSlot(target, payload.dataUrl);
      card = findCard() || card;
      const wrappers = wrappersOf(card);
      const placed = wrappers[Math.min(slot, wrappers.length - 1)];
      if (placed && payload.frameId) {
        placed.setAttribute("data-pp-frame-id", String(payload.frameId));
      }
      window.__ppFrameByImage = window.__ppFrameByImage || {};
      if (payload.frameId && payload.dataUrl) {
        const hashText = String(payload.dataUrl);
        let hash = 0;
        for (let index = 0; index < hashText.length; index += 1) {
          hash = ((hash * 31) + hashText.charCodeAt(index)) | 0;
        }
        window.__ppFrameByImage[String(hash)] = String(payload.frameId);
      }
      return { ok: true, newIndex: slot + 1, count, moved };
    } catch (error) {
      guard();
      return { ok: false, error: "replace failed: " + (error.message || error) };
    } finally {
      guard();
    }
  }
  // Serialize replacements: the notification watcher can fire several light
  // fixes at once, and two overlapping reorders on the same card would race.
  const previous = (window.__ppReplaceQueue || Promise.resolve()).catch(() => {});
  const queued = previous.then(attempt);
  window.__ppReplaceQueue = queued.catch(() => {});
  return queued;
}

async function setCardPhotosInPage(payload) {
  const MAX = 7;
  const partNumber = String((payload && payload.partNumber) || (payload && payload.barcode) || "");
  const barcode = String((payload && payload.barcode) || partNumber);
  const images = (payload && payload.images) || [];
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  };
  const getItems = () => {
    if (typeof items !== "undefined" && Array.isArray(items)) return items;
    if (Array.isArray(window.items)) return window.items;
    return [];
  };
  const addFiles = typeof processFilesForItem === "function" ? processFilesForItem : window.processFilesForItem;
  if (typeof addFiles !== "function") return Promise.resolve({ ok: false, error: "Bulk page is not ready." });
  const keys = [partNumber.toLowerCase(), barcode.toLowerCase()].filter(Boolean);
  // The site re-renders `items` and the card DOM whenever photos change. Resolve
  // both fresh so we never hand a detached/stale object to processFilesForItem:
  // doing that makes the site dump the files into the global upload area.
  const findTarget = () => getItems().find(
    (entry) => keys.indexOf(String((entry && entry.partNumber) || "").toLowerCase()) >= 0
  ) || null;
  const findCard = () => Array.from(
    document.querySelectorAll("#itemsContainer .bi-card, .bi-card")
  ).find((node) => {
    const badge = node.querySelector(".part-number-badge");
    return badge && keys.indexOf(badge.textContent.trim().toLowerCase()) >= 0;
  }) || null;
  const thumbCount = (node) => node
    ? node.querySelectorAll(".thumbnail-wrapper:not(.placeholder-box) img").length
    : 0;
  const findInput = () => {
    const candidates = Array.from(document.querySelectorAll("input, textarea")).filter(visible);
    let best = null;
    let bestScore = -1;
    for (const el of candidates) {
      const type = String(el.getAttribute("type") || "text").toLowerCase();
      if (!["", "text", "search", "tel"].includes(type)) continue;
      const text = [el.getAttribute("placeholder"), el.getAttribute("aria-label"), el.getAttribute("name"), el.id]
        .join(" ").toLowerCase();
      let score = 0;
      if (/part|scan|barcode|sku|item/.test(text)) score += 10;
      if (el.closest("#itemsContainer")) score -= 25;
      if (el.closest(".bi-card")) score -= 25;
      if (type === "text" || type === "") score += 1;
      if (score > bestScore) { bestScore = score; best = el; }
    }
    return best;
  };
  const setInputValue = (el, value) => {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    if (descriptor && descriptor.set) descriptor.set.call(el, value); else el.value = value;
  };
  const pressEnterKey = (el) => {
    const opts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
    el.dispatchEvent(new KeyboardEvent("keydown", opts));
    el.dispatchEvent(new KeyboardEvent("keypress", opts));
    el.dispatchEvent(new KeyboardEvent("keyup", opts));
  };
  const waitForTarget = async (timeoutMs) => {
    const end = Date.now() + timeoutMs;
    while (Date.now() < end) {
      const found = findTarget();
      if (found) return found;
      await sleep(150);
    }
    return null;
  };
  let target = findTarget();
  let card = findCard();
  if (!target) {
    // Card not on the page yet: add it by scanning the part number, then sync
    // its photos. This is what lets "Push staged now" populate parts that were
    // never opened on the Bulk page.
    const input = findInput();
    if (input) {
      input.focus();
      setInputValue(input, partNumber);
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      pressEnterKey(input);
      target = await waitForTarget(2500);
      if (!target) {
        const form = input.closest("form");
        if (form && typeof form.requestSubmit === "function") {
          form.requestSubmit();
        } else {
          const button = Array.from(document.querySelectorAll("button, [role=button]"))
            .filter(visible)
            .find((node) => /^(add|scan|lookup|find|enter)$/i.test((node.textContent || "").trim()));
          if (button) button.click();
        }
        target = await waitForTarget(4000);
      }
      card = findCard();
    }
  }
  if (!target) return Promise.resolve({ ok: false, error: "Part " + partNumber + " is not on this page and could not be added." });

  async function settleModal() {
    for (let index = 0; index < 8; index += 1) {
      const modals = Array.from(document.querySelectorAll("#removeImageModal, .modal.show, [role='dialog']")).filter(visible);
      if (!modals.length) return;
      const modal = modals[0];
      const danger = modal.querySelector("#confirmRemoveImage, .ds-btn--danger, .swal2-confirm");
      let button = danger;
      if (!button) {
        button = Array.from(modal.querySelectorAll("button")).find((node) => {
          const text = (node.textContent || "").trim();
          // Never click Reset/Clear/Continue: the site's Reset returns photos to
          // the page-wide upload area, which is exactly what we must avoid.
          return /(remove|delete|confirm|yes|ok)/i.test(text) &&
            !/(cancel|close|no\b|keep|back|reset|clear|continue)/i.test(text);
        }) || null;
      }
      if (button) {
        button.click();
        await sleep(220);
        continue;
      }
      const dismiss = modal.querySelector('[data-bs-dismiss="modal"]');
      if (dismiss) {
        dismiss.click();
        await sleep(180);
        continue;
      }
      break;
    }
    document.querySelectorAll(".modal-backdrop").forEach((node) => node.remove());
    document.body.classList.remove("modal-open");
    document.body.style.removeProperty("overflow");
    document.body.style.removeProperty("padding-right");
  }

  async function photosCleared() {
    const count = Array.isArray(target.images) ? target.images.length : 0;
    if (count > 0) return false;
    if (!card) return true;
    return card.querySelectorAll(".thumbnail-wrapper:not(.placeholder-box) img").length === 0;
  }

  async function refreshRefs() {
    target = findTarget() || target;
    card = findCard() || card;
  }

  async function clearPhotos() {
    await refreshRefs();
    if (await photosCleared()) return true;
    // Delete each old photo with its per-photo Remove button. Do NOT click the
    // card's Reset button: the site labels it "Return photos to the upload
    // area", so Reset is what dumps photos into the page-wide upload area.
    let guard = 0;
    while (guard < 16) {
      await refreshRefs();
      if (await photosCleared()) return true;
      guard += 1;
      const remove = card
        ? card.querySelector(".thumbnail-wrapper:not(.placeholder-box) .remove-btn") ||
          card.querySelector(".thumbnail-wrapper .remove-btn")
        : null;
      if (!remove) break;
      remove.click();
      await sleep(220);
      await settleModal();
      await sleep(220);
    }
    await refreshRefs();
    return photosCleared();
  }

  return (async () => {
    // De-duplicate identical images (different frameIds, same bytes) so the
    // card gets each photo once.
    const uniq = [];
    const seen = new Set();
    for (const entry of images) {
      if (!entry || !entry.dataUrl || seen.has(entry.dataUrl)) continue;
      seen.add(entry.dataUrl);
      uniq.push(entry);
    }
    const noClear = Boolean(payload && payload.noClear);
    const cleared = noClear ? true : await clearPhotos();
    if (!cleared) {
      return { ok: false, error: "Could not clear the existing photos on the card. Remove them manually (do not use Reset, which sends them to the upload area) and retry.", cleared: false };
    }
    const want = Math.min(uniq.length, MAX);
    const files = [];
    for (let index = 0; index < want; index += 1) {
      const response = await fetch(uniq[index].dataUrl);
      const blob = await response.blob();
      files.push(new File(
        [blob],
        partNumber + "_stage_" + String(index + 1).padStart(2, "0") + ".jpg",
        { type: blob.type || "image/jpeg" }
      ));
    }
    if (!files.length) return { ok: false, error: "No photos to add." };

    // Give the re-render a moment to put the card back before adding.
    const readyDeadline = Date.now() + 2500;
    do {
      await refreshRefs();
      if (target && card) break;
      await sleep(100);
    } while (Date.now() < readyDeadline);

    const present = () => {
      const model = Array.isArray(target.images) ? target.images.length : 0;
      return Math.max(model, thumbCount(card));
    };
    const wrappersOf = () => card
      ? Array.from(card.querySelectorAll(".thumbnail-wrapper")).filter(
          (wrapper) => !wrapper.classList.contains("placeholder-box") && wrapper.querySelector("img")
        )
      : [];
    const hashText = (value) => {
      const text = String(value || "");
      let hash = 0;
      for (let index = 0; index < text.length; index += 1) {
        hash = ((hash * 31) + text.charCodeAt(index)) | 0;
      }
      return String(hash);
    };

    // Add one file at a time and verify each one lands. Handing the site the
    // whole batch at once is what dropped 2 of 5 (it processes asynchronously
    // and silently ignores overflow); adding singly also lets us tag exactly
    // which frame attached so staging marks the right ones relayed.
    const attachedIds = [];
    const missing = [];
    for (let index = 0; index < files.length; index += 1) {
      const entry = uniq[index] || {};
      let landed = false;
      for (let tryIndex = 0; tryIndex < 3 && !landed; tryIndex += 1) {
        await refreshRefs();
        const liveTarget = findTarget();
        if (!liveTarget) break;
        target = liveTarget;
        card = findCard() || card;
        const before = present();
        try { await addFiles([files[index]], target); } catch (error) { /* retried below */ }
        const waitUntil = Date.now() + 5000;
        while (Date.now() < waitUntil) {
          await sleep(150);
          await refreshRefs();
          if (present() > before) { landed = true; break; }
        }
        await settleModal();
      }
      if (landed) {
        await refreshRefs();
        const wrappers = wrappersOf();
        const wrapper = wrappers[wrappers.length - 1];
        if (wrapper && entry.frameId) wrapper.setAttribute("data-pp-frame-id", String(entry.frameId));
        if (entry.frameId) attachedIds.push(String(entry.frameId));
        window.__ppFrameByImage = window.__ppFrameByImage || {};
        if (entry.frameId && entry.dataUrl) window.__ppFrameByImage[hashText(entry.dataUrl)] = String(entry.frameId);
      } else if (entry.frameId) {
        missing.push(String(entry.frameId));
      }
    }

    const total = present();
    if (missing.length) {
      return {
        ok: false,
        cleared: true,
        added: attachedIds.length,
        total,
        frameIds: attachedIds,
        missing,
        error: "Only " + attachedIds.length + " of " + files.length +
          " photos attached to " + partNumber + ". Retry, or attach the rest by hand."
      };
    }
    return {
      ok: true,
      added: attachedIds.length,
      total,
      cleared: true,
      frameIds: attachedIds
    };
  })();
}

function restoreOneCardInPage(payload) {
  const partNumber = String((payload && payload.partNumber) || "").trim();
  const images = (payload && payload.images) || [];
  const inputSelector = String((payload && payload.inputSelector) || "");
  if (!partNumber) return Promise.resolve({ part: "", error: "missing part number" });

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  };
  const getItems = () => {
    if (typeof items !== "undefined" && Array.isArray(items)) return items;
    if (Array.isArray(window.items)) return window.items;
    return [];
  };
  const findItem = (part) => {
    const key = part.toLowerCase();
    return getItems().find((entry) => String((entry && entry.partNumber) || "").toLowerCase() === key) || null;
  };
  const addFiles = typeof processFilesForItem === "function" ? processFilesForItem : window.processFilesForItem;

  const findInput = () => {
    if (inputSelector) {
      try {
        const selected = document.querySelector(inputSelector);
        if (selected && visible(selected)) return selected;
      } catch (error) {
        // ignore a stale selector
      }
    }
    const candidates = Array.from(document.querySelectorAll("input, textarea")).filter(visible);
    let best = null;
    let bestScore = -1;
    for (const el of candidates) {
      const type = String(el.getAttribute("type") || "text").toLowerCase();
      if (!["", "text", "search", "tel"].includes(type)) continue;
      const text = [
        el.getAttribute("placeholder"),
        el.getAttribute("aria-label"),
        el.getAttribute("name"),
        el.id
      ].join(" ").toLowerCase();
      let score = 0;
      if (/part|scan|barcode|sku|item/.test(text)) score += 10;
      if (el.closest("#itemsContainer")) score -= 25;
      if (el.closest(".bi-card")) score -= 25;
      if (type === "text" || type === "") score += 1;
      if (score > bestScore) {
        bestScore = score;
        best = el;
      }
    }
    return best;
  };

  const setValue = (el, value) => {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    if (descriptor && descriptor.set) descriptor.set.call(el, value);
    else el.value = value;
  };

  const pressEnter = (el) => {
    const opts = { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true };
    el.dispatchEvent(new KeyboardEvent("keydown", opts));
    el.dispatchEvent(new KeyboardEvent("keypress", opts));
    el.dispatchEvent(new KeyboardEvent("keyup", opts));
  };

  const waitForItem = async (part, timeoutMs) => {
    const startedAt = Date.now();
    while (Date.now() - startedAt < timeoutMs) {
      const found = findItem(part);
      if (found) return found;
      await sleep(150);
    }
    return null;
  };

  const dataUrlToFile = async (dataUrl, name) => {
    const response = await fetch(dataUrl);
    const blob = await response.blob();
    return new File([blob], name, { type: blob.type || "image/jpeg" });
  };

  return (async () => {
    let target = findItem(partNumber);
    let created = false;
    if (!target) {
      const input = findInput();
      if (!input) return { part: partNumber, error: "scanner input not found; use Set scan box" };
      input.focus();
      setValue(input, partNumber);
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      pressEnter(input);
      target = await waitForItem(partNumber, 2500);
      if (!target) {
        const form = input.closest("form");
        if (form && typeof form.requestSubmit === "function") {
          form.requestSubmit();
        } else {
          const button = Array.from(document.querySelectorAll("button, [role=button]"))
            .filter(visible)
            .find((node) => /^(add|scan|lookup|find|enter)$/i.test((node.textContent || "").trim()));
          if (button) button.click();
        }
        target = await waitForItem(partNumber, 4000);
      }
      created = Boolean(target);
    }
    if (!target) return { part: partNumber, error: "card did not appear after entering the part number" };

    await sleep(300);
    const wanted = (images || []).slice(0, 7);
    const existing = Array.isArray(target.images) ? target.images.length : 0;
    const room = Math.max(0, 7 - existing);
    const toAdd = wanted.slice(0, room);
    let added = 0;
    if (toAdd.length) {
      if (typeof addFiles !== "function") {
        return { part: partNumber, error: "page image handler not available", created };
      }
      const files = [];
      for (let index = 0; index < toAdd.length; index += 1) {
        files.push(await dataUrlToFile(
          toAdd[index],
          partNumber + "_restore_" + String(index + 1).padStart(2, "0") + ".jpg"
        ));
      }
      try {
        await addFiles(files, target);
        added = files.length;
      } catch (error) {
        return { part: partNumber, error: "image add failed: " + (error.message || error), created };
      }
    }
    return {
      part: partNumber,
      created,
      added,
      total: Array.isArray(target.images) ? target.images.length : existing + added
    };
  })();
}

function fetchPartConditionInPage(arg) {
  const partNumber = typeof arg === "string" ? arg : String((arg && arg.partNumber) || "");
  const itemId = typeof arg === "object" && arg ? String(arg.itemId || "") : "";
  const headers = { Accept: "application/json" };

  const clean = (value) =>
    String(value == null ? "" : value)
      .replace(/<[^>]+>/g, " ")
      .replace(/\s+/g, " ")
      .trim();

  const findItem = (node, depth) => {
    if (depth > 7 || node == null) return null;
    if (Array.isArray(node)) {
      for (const entry of node) {
        const hit = findItem(entry, depth + 1);
        if (hit) return hit;
      }
      return null;
    }
    if (typeof node === "object") {
      const keys = Object.keys(node);
      const hasId = keys.some(
        (key) => /^(itemid|id)$/i.test(key) && node[key] != null &&
          String(node[key]).trim() !== "" && String(node[key]) !== "0"
      );
      const hasPart = keys.some(
        (key) => /^(partnum|partnumber|partno|sku)$/i.test(key) && node[key]
      );
      if (hasId || hasPart) return node;
      for (const key of keys) {
        const hit = findItem(node[key], depth + 1);
        if (hit) return hit;
      }
    }
    return null;
  };

  const pick = (node, names) => {
    if (!node || typeof node !== "object") return "";
    const wanted = names.map((name) => name.toLowerCase());
    for (const key of Object.keys(node)) {
      if (wanted.includes(key.toLowerCase()) && node[key] != null && String(node[key]).trim() !== "") {
        return clean(node[key]);
      }
    }
    return "";
  };

  const collectConditions = (node, out, depth, inCondition) => {
    if (depth > 6 || node == null) return;
    if (Array.isArray(node)) {
      for (const value of node) collectConditions(value, out, depth + 1, inCondition);
      return;
    }
    if (typeof node !== "object") return;
    for (const key of Object.keys(node)) {
      const value = node[key];
      const keyIsCondition = /condition|defect|flaw|damage|note/i.test(key);
      const nextContext = inCondition || keyIsCondition;
      if (value && typeof value === "object") {
        collectConditions(value, out, depth + 1, nextContext);
        continue;
      }
      if (inCondition && /id$/i.test(key)) continue;
      const text = clean(value);
      if (!text || text.length < 3 || /^\d+$/.test(text)) continue;
      if (nextContext) out.push({ label: key, text });
    }
  };

  const getJson = async (url) => {
    try {
      const response = await fetch(url, { credentials: "include", headers });
      const text = await response.text();
      if (!response.ok) return { ok: false, status: response.status };
      try {
        return { ok: true, data: JSON.parse(text) };
      } catch (error) {
        return { ok: false, status: response.status, error: "non-JSON response" };
      }
    } catch (error) {
      return { ok: false, error: String(error.message || error) };
    }
  };

  const collectItemDicts = (node, out, depth) => {
    if (depth > 6 || node == null) return;
    if (Array.isArray(node)) {
      for (const value of node) collectItemDicts(value, out, depth + 1);
      return;
    }
    if (typeof node !== "object") return;
    const keys = Object.keys(node);
    const hasId = keys.some(
      (key) => /^itemid$/i.test(key) && node[key] != null &&
        String(node[key]).trim() !== "" && String(node[key]) !== "0"
    );
    if (hasId) out.push(node);
    for (const key of keys) collectItemDicts(node[key], out, depth + 1);
  };

  return (async () => {
    let resolvedId = "";
    if (partNumber) {
      const search = await getJson("/hub/Item/GetItemSearchResult?partNumber=" + encodeURIComponent(partNumber));
      if (search.ok && search.data) {
        const entries = [];
        collectItemDicts(search.data, entries, 0);
        const wanted = partNumber.toLowerCase();
        let chosen = null;
        for (const entry of entries) {
          const value = pick(entry, ["Partnum", "PartNumber", "PartNo", "PartNum", "Sku"]).toLowerCase();
          if (value && value === wanted) { chosen = entry; break; }
        }
        if (!chosen && entries.length) chosen = entries[0];
        if (chosen) resolvedId = pick(chosen, ["ItemId", "Id"]);
      }
    }
    if (!resolvedId) resolvedId = itemId;

    const urls = [];
    if (resolvedId) {
      urls.push(
        "/hub/Item/GetItemDetails?itemId=" + encodeURIComponent(resolvedId) +
        (partNumber ? "&partNumber=" + encodeURIComponent(partNumber) : "")
      );
      urls.push("/hub/Item/GetItem?itemId=" + encodeURIComponent(resolvedId));
    }
    if (partNumber) {
      urls.push("/hub/Item/GetItemDetails?partNumber=" + encodeURIComponent(partNumber));
      urls.push("/hub/Item/GetItemByPartNumber?partNumber=" + encodeURIComponent(partNumber));
    }

    let data = null;
    let source = "";
    for (const url of urls) {
      const result = await getJson(url);
      if (result.ok && result.data) {
        data = result.data;
        source = url;
        if (findItem(result.data, 0)) break;
      }
    }
    if (!data) return { ok: false, error: "item details unavailable", partNumber, itemId };

    const root = data && data.Data;
    const item = findItem(data, 0) || (root && typeof root === "object" ? root : data) || {};

    const found = [];
    collectConditions(item, found, 0);
    if (root && typeof root === "object" && root !== item) collectConditions(root, found, 0);

    const seen = new Set();
    const conditions = [];
    const pushCondition = (label, text) => {
      const value = clean(text);
      if (!value || value.length < 3 || /^\d+$/.test(value)) return;
      const signature = value.toLowerCase();
      if (seen.has(signature)) return;
      seen.add(signature);
      conditions.push({ label: String(label || "Condition"), text: value.slice(0, 600) });
    };
    found.forEach((entry) => pushCondition(entry.label, entry.text));

    const conditionDescription = pick(item, ["ConditionDescription", "ConditionDesc", "Condition"]);
    const description = pick(item, ["Description"]);
    if (!conditions.length) {
      if (conditionDescription) pushCondition("ConditionDescription", conditionDescription);
      else if (description) pushCondition("Description", description);
    }

    return {
      ok: true,
      partNumber: pick(item, ["Partnum", "PartNumber", "PartNo", "PartNum", "Sku"]) || partNumber,
      itemId: pick(item, ["ItemId", "Id"]) || itemId,
      title: pick(item, ["Title", "ShortDescription"]),
      conditionDescription,
      description,
      conditions,
      source,
      raw: data
    };
  })();
}

async function pushAllStaged(tabId, allowBlocked = false) {
  // Non-destructive full sync: for every part with staged frames, ensure each
  // selected photo is present by APPENDING missing ones (creates missing cards).
  // Existing photos are never cleared, so this cannot delete the operator's work.
  // Parts the evals mark as not ready are skipped unless explicitly overridden.
  const parts = await getStageParts(tabId);
  const list = Array.isArray(parts.parts) ? parts.parts : [];
  let partsDone = 0;
  let photos = 0;
  const failed = [];
  const blocked = [];
  for (const part of list) {
    const frames = (part.selected && part.selected.length)
      ? part.selected
      : (part.frames || []).map((frame) => frame.frameId);
    const ids = (frames || []).map(String);
    if (!ids.length) continue;
    if (!allowBlocked && part.ready === false) {
      blocked.push({
        part: part.partNumber || part.barcode,
        reason: (part.evalSummary && part.evalSummary.blocks) || 0
      });
      continue;
    }
    try {
      const res = await repairPart(tabId, part.partNumber || part.barcode, "");
      if (res && res.ok !== false) {
        partsDone += 1;
        photos += res.added || 0;
      } else {
        failed.push({ part: part.partNumber || part.barcode, error: String((res && res.error) || "incomplete") });
      }
    } catch (error) {
      failed.push({ part: part.partNumber || part.barcode, error: String(error.message || error) });
    }
  }
  return { ok: failed.length === 0, parts: partsDone, photos, blocked, failed };
}

// Automatically push staged parts that are NOT on the main page yet. Asynchronous
// staging finishes after the operator has moved to the next scan, so an active
// -only auto-push leaves earlier parts pending forever. This sweeps every
// pending part (except the one currently being captured, which the fast active
// auto-push handles) so the main page always converges to staging.
let pendingSyncRunning = false;
const pendingSyncFailures = new Map();
async function syncPendingStaged(tabId, activeBarcode) {
  if (pendingSyncRunning) return { ok: true, busy: true, parts: 0, photos: 0, failed: [] };
  if (!tabId) return { ok: false, error: "No company tab." };
  pendingSyncRunning = true;
  try {
    const parts = await getStageParts(tabId, "");
    const list = (Array.isArray(parts.parts) ? parts.parts : []).filter((part) => {
      if (!part.pending && !part.repair) return false;
      if (part.missing || part.noItem) return false;
      return (part.frames || []).length > 0;
    });
    let partsDone = 0;
    let photos = 0;
    const failed = [];
    const now = Date.now();
    for (const part of list) {
      const frames = (part.selected && part.selected.length)
        ? part.selected
        : (part.frames || []).map((frame) => frame.frameId);
      const ids = (frames || []).map(String);
      if (!ids.length) continue;
      const key = String(part.barcode || part.partNumber || "");
      const signature = ids.join(",");
      const previous = pendingSyncFailures.get(key);
      if (previous && previous.signature === signature && now - previous.at < 45000) {
        continue; // recently failed for this exact set; back off
      }
      try {
        // Append-only repair: add missing photos, never clear existing ones.
        const res = await repairPart(tabId, part.partNumber || part.barcode, "");
        if (res && res.ok !== false) {
          partsDone += 1;
          photos += res.added || 0;
          pendingSyncFailures.delete(key);
        } else {
          failed.push({ part: part.partNumber || part.barcode, error: String((res && res.error) || "incomplete") });
          pendingSyncFailures.set(key, { signature, at: now });
        }
      } catch (error) {
        failed.push({ part: part.partNumber || part.barcode, error: String(error.message || error) });
        pendingSyncFailures.set(key, { signature, at: now });
      }
    }
    return { ok: failed.length === 0, parts: partsDone, photos, failed };
  } finally {
    pendingSyncRunning = false;
  }
}

async function autoPush(tabId, barcode, sinceIso, pushedIds, original) {
  if (!tabId) throw new Error("No tab to push into.");
  const t0 = performance.now();
  const manifest = await getStaged(barcode);
  const t1 = performance.now();
  const stagedImages = Array.isArray(manifest.images) ? manifest.images : [];
  let newestMs = 0;
  for (const image of stagedImages) {
    const ms = Number(image && image.receivedMs) || 0;
    if (ms > newestMs) newestMs = ms;
  }
  // Hold pushes until the item has been quiet for a moment, so a quick retake
  // can supersede a near-identical earlier shot before either is pushed.
  if (newestMs && Date.now() - newestMs < AUTO_PUSH_QUIET_MS) {
    return { pushed: [], result: null, waiting: true };
  }
  const sinceMs = sinceIso ? Date.parse(sinceIso) : 0;
  // Key pushed state by barcode|frameId: frameIds restart at 0001 for every
  // item, so a bare id from item A would silently block item B's first photo.
  const wanted = PP.wantedFrames(stagedImages, pushedIds, manifest.barcode || barcode, sinceMs);
  if (!wanted.length) return { pushed: [], result: null };
  const images = [];
  for (const image of wanted) {
    const sourceUrl = (original || image.useOriginal) && image.originalAbsoluteUrl
      ? image.originalAbsoluteUrl
      : (image.previewAbsoluteUrl || image.absoluteUrl);
    const dataUrl = await fetchDataUrl(sourceUrl);
    images.push({ frameId: image.frameId, dataUrl, width: image.width, height: image.height });
  }
  const t2 = performance.now();
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    world: "MAIN",
    func: pushPageImages,
    args: [{
      barcode: manifest.barcode || barcode,
      partNumber: manifest.partNumber || barcode,
      images
    }]
  });
  const t3 = performance.now();
  const result = results && results[0] ? results[0].result : null;
  // Only report frames the page confirmed it attached. Never assume success here,
  // or a misrouted add would be marked pushed and never retried.
  const pushedOut = result && Array.isArray(result.frameIds)
    ? result.frameIds
    : [];
  console.log(
    "[PP] autopush", barcode,
    "staged_ms", Math.round(t1 - t0),
    "fetch_ms", Math.round(t2 - t1),
    "inject_ms", Math.round(t3 - t2),
    "images", images.length,
    "result", result
  );
  if (pushedOut.length) syncSlots(tabId, manifest.barcode || barcode).catch(() => {});
  return { pushed: pushedOut, result };
}

async function fillActiveTab(barcodeOverride, original) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) throw new Error("No active tab.");
  const url = tab.url || "";
  if (!isCompanyPage(url)) {
    throw new Error("Open the company Bulk Imaging page first.");
  }
  const status = await getStatus();
  const barcode = String(barcodeOverride || status.active || "").trim();
  if (!barcode) throw new Error("No scanned item. Scan a barcode in the local pipeline first.");
  const payload = await buildPayload(barcode, original);
  const results = await chrome.scripting.executeScript({
    target: { tabId: tab.id },
    world: "MAIN",
    func: fillPageInPage,
    args: [payload]
  });
  const result = results && results[0] ? results[0].result : null;
  if (!result) throw new Error("The page did not return a result.");
  return result;
}

function fillPageInPage(payload) {
  const MAX = 7;
  const partNumber = String(payload.partNumber || payload.barcode || "");
  const key = partNumber.toLowerCase();
  const itemList = typeof items !== "undefined" && Array.isArray(items)
    ? items
    : (Array.isArray(window.items) ? window.items : []);
  const addFiles = typeof processFilesForItem === "function"
    ? processFilesForItem
    : window.processFilesForItem;
  if (!itemList.length || typeof addFiles !== "function") {
    return Promise.resolve({ ok: false, error: "Bulk page is not ready. Reload it and try again." });
  }
  let target = itemList.find((entry) => String(entry.partNumber || "").toLowerCase() === key);
  if (!target) {
    return Promise.resolve({
      ok: false,
      error: "Part " + partNumber + " is not on this page. Scan it on the page, then fill again."
    });
  }
  // Resolve the item from the CURRENT model; the grid re-renders `items` and
  // the card DOM while the operator is looking at the cap-warning modal.
  const findLiveTarget = () => {
    const list = typeof items !== "undefined" && Array.isArray(items)
      ? items
      : (Array.isArray(window.items) ? window.items : []);
    return list.find((entry) => String(entry.partNumber || "").toLowerCase() === key) || null;
  };

  function cardFor() {
    const headers = Array.from(document.querySelectorAll(".item-card-header"));
    for (const header of headers) {
      const badge = header.querySelector(".part-number-badge");
      if (badge && badge.textContent.trim().toLowerCase() === key) {
        return header.closest(".bi-card, .card");
      }
    }
    return null;
  }

  function installStyle() {
    if (document.getElementById("pp-fill-style")) return;
    const style = document.createElement("style");
    style.id = "pp-fill-style";
    style.textContent = [
      ".pp-fill-card { outline: 3px solid #7aa2f7 !important; outline-offset: 2px !important; box-shadow: 0 0 0 6px rgba(122,162,247,.18) !important; }",
      ".pp-fill-existing { outline: 3px solid #f87171 !important; outline-offset: -3px !important; }",
      ".pp-fill-new { outline: 3px solid #3ddc97 !important; outline-offset: -3px !important; }"
    ].join("\n");
    document.head.appendChild(style);
  }

  function highlight() {
    installStyle();
    const card = cardFor();
    if (!card) return null;
    card.classList.add("pp-fill-card");
    card.querySelectorAll(".thumbnail-wrapper").forEach((node) => node.classList.add("pp-fill-existing"));
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    return card;
  }

  function clearHighlight() {
    document.querySelectorAll(".pp-fill-card").forEach((node) => node.classList.remove("pp-fill-card"));
    document.querySelectorAll(".pp-fill-existing").forEach((node) => node.classList.remove("pp-fill-existing"));
  }

  function toast(message, bad) {
    const host = document.createElement("div");
    host.style.cssText = "position:fixed;right:20px;bottom:20px;z-index:2147483647;";
    const box = document.createElement("div");
    box.textContent = message;
    box.style.cssText = [
      "max-width:420px",
      "padding:14px 18px",
      "border-radius:12px",
      "font:14px/1.4 system-ui,-apple-system,Segoe UI,sans-serif",
      "color:#f4f6fa",
      "background:" + (bad ? "#4a1d1d" : "#123a2a"),
      "border:1px solid " + (bad ? "#a85555" : "#2f9e6e"),
      "box-shadow:0 18px 50px rgba(0,0,0,.45)"
    ].join(";");
    host.appendChild(box);
    document.body.appendChild(host);
    setTimeout(() => host.remove(), 7000);
  }

  function modal(existingCount, newCount, total) {
    return new Promise((resolve) => {
      const host = document.createElement("div");
      host.style.cssText = "position:fixed;inset:0;z-index:2147483647;";
      const shadow = host.attachShadow({ mode: "open" });
      const style = document.createElement("style");
      style.textContent = `
        .backdrop{position:fixed;inset:0;background:rgba(6,8,12,.82);display:flex;align-items:center;justify-content:center;font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;color:#e8eaee}
        .panel{width:min(760px,94vw);max-height:90vh;overflow:auto;background:#12151a;border:1px solid #333b47;border-radius:16px;box-shadow:0 30px 90px rgba(0,0,0,.6)}
        .top{display:flex;align-items:center;gap:10px;padding:16px 20px;border-bottom:1px solid #262b33}
        .top strong{font-size:16px}.top .code{margin-left:auto;font:13px ui-monospace,Consolas,monospace;color:#9db3e8}
        .body{padding:16px 20px}.warn{color:#fecaca;background:#241417;border:1px solid #5b2a2a;border-radius:10px;padding:10px 12px;margin-bottom:14px}
        .cols{display:grid;grid-template-columns:1fr 1fr;gap:14px}
        .col h4{margin:0 0 8px;font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:#9aa2ad}
        .strip{display:flex;flex-wrap:wrap;gap:8px}
        .thumb{width:92px;height:92px;border-radius:8px;overflow:hidden;background:#0b0d10;border:2px solid #262b33}
        .thumb img{width:100%;height:100%;object-fit:cover;display:block}
        .existing .thumb{border-color:#f87171}.new .thumb{border-color:#3ddc97}
        .actions{display:flex;gap:10px;justify-content:flex-end;padding:14px 20px;border-top:1px solid #262b33}
        button{font:inherit;border-radius:8px;padding:8px 14px;cursor:pointer}
        .cancel{background:#1d222a;border:1px solid #333b47;color:#e8eaee}
        .go{background:#2f6f4f;border:1px solid #3f9e70;color:#ecfff6}
        .note{color:#9aa2ad;font-size:12px;margin-top:8px}
      `;
      const backdrop = document.createElement("div");
      backdrop.className = "backdrop";
      const panel = document.createElement("div");
      panel.className = "panel";

      const top = document.createElement("div");
      top.className = "top";
      const title = document.createElement("strong");
      title.textContent = "Image cap warning";
      const code = document.createElement("span");
      code.className = "code";
      code.textContent = partNumber;
      top.append(title, code);

      const body = document.createElement("div");
      body.className = "body";
      const warn = document.createElement("div");
      warn.className = "warn";
      warn.textContent = existingCount + " existing + " + newCount + " pipeline = " + total
        + " images. The page allows " + MAX + ". Replacing clears the existing images first.";

      const cols = document.createElement("div");
      cols.className = "cols";
      const existingCol = document.createElement("div");
      existingCol.className = "col existing";
      const existingTitle = document.createElement("h4");
      existingTitle.textContent = "Existing, replaced (" + existingCount + ")";
      const existingStrip = document.createElement("div");
      existingStrip.className = "strip";
      (Array.isArray(target.images) ? target.images : []).forEach((src) => {
        const box = document.createElement("div");
        box.className = "thumb";
        const img = document.createElement("img");
        img.alt = "";
        img.src = src;
        box.appendChild(img);
        existingStrip.appendChild(box);
      });
      existingCol.append(existingTitle, existingStrip);

      const newCol = document.createElement("div");
      newCol.className = "col new";
      const newTitle = document.createElement("h4");
      newTitle.textContent = "Pipeline, added (" + newCount + ")";
      const newStrip = document.createElement("div");
      newStrip.className = "strip";
      payload.images.forEach((entry) => {
        const box = document.createElement("div");
        box.className = "thumb";
        const img = document.createElement("img");
        img.alt = "";
        img.src = entry.dataUrl;
        box.appendChild(img);
        newStrip.appendChild(box);
      });
      newCol.append(newTitle, newStrip);
      cols.append(existingCol, newCol);

      const note = document.createElement("div");
      note.className = "note";
      note.textContent = "Proceed only if the pipeline images are the real shots for this part.";

      body.append(warn, cols, note);

      const actions = document.createElement("div");
      actions.className = "actions";
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "cancel";
      cancel.textContent = "Cancel";
      const go = document.createElement("button");
      go.type = "button";
      go.className = "go";
      go.textContent = "Replace all and fill";
      actions.append(cancel, go);
      panel.append(top, body, actions);
      backdrop.appendChild(panel);
      shadow.append(style, backdrop);
      document.body.appendChild(host);

      function finish(value) {
        host.remove();
        resolve(value);
      }
      cancel.addEventListener("click", () => finish(false));
      go.addEventListener("click", () => finish(true));
      backdrop.addEventListener("click", (event) => {
        if (event.target === backdrop) finish(false);
      });
    });
  }

  async function dataUrlToFile(dataUrl, name) {
    const response = await fetch(dataUrl);
    const blob = await response.blob();
    return new File([blob], name, { type: blob.type || "image/jpeg" });
  }

  return (async () => {
    highlight();
    const existing = Array.isArray(target.images) ? target.images.length : 0;
    window.__ppPushedFrames = window.__ppPushedFrames || {};
    const pushedMap = window.__ppPushedFrames[key] || (window.__ppPushedFrames[key] = {});
    const freshImages = payload.images.filter((entry) => !entry.frameId || !pushedMap[entry.frameId]);
    const incoming = freshImages.slice(0, MAX);
    if (!incoming.length) {
      clearHighlight();
      return { ok: true, added: 0, total: existing, dropped: payload.dropped || 0, nothingNew: true };
    }
    const total = existing + incoming.length;
    let replace = false;
    if (total > MAX) {
      const proceed = await modal(existing, incoming.length, total);
      if (!proceed) {
        clearHighlight();
        return { ok: false, cancelled: true, error: "Cancelled by operator." };
      }
      replace = true;
    }
    const files = [];
    for (let index = 0; index < incoming.length; index += 1) {
      const name = partNumber + "_" + String(index + 1).padStart(4, "0") + ".jpg";
      files.push(await dataUrlToFile(incoming[index].dataUrl, name));
    }
    // The cap-warning modal and the file building awaited; the item may be a
    // stale object now. A stale object makes the site dump files into the
    // page-wide upload area, so re-resolve and abort if it is gone.
    const liveTarget = findLiveTarget();
    if (!liveTarget) {
      clearHighlight();
      return { ok: false, error: "Part " + partNumber + " left the page before adding; nothing was changed." };
    }
    target = liveTarget;
    if (replace) target.images = [];
    const available = MAX - target.images.length;
    const toAdd = files.slice(0, Math.max(0, available));
    if (!toAdd.length) {
      clearHighlight();
      return { ok: false, error: "No image slots were available." };
    }
    await addFiles(toAdd, target);
    incoming.slice(0, toAdd.length).forEach((entry) => {
      if (entry.frameId) pushedMap[entry.frameId] = true;
    });
    clearHighlight();
    highlight();
    const message = replace
      ? "Replaced with " + toAdd.length + " pipeline image" + (toAdd.length === 1 ? "" : "s") + "."
      : "Added " + toAdd.length + " pipeline image" + (toAdd.length === 1 ? "" : "s") + ".";
    toast(partNumber + ": " + message + " Review, then submit on the company site.");
    return {
      ok: true,
      replaced: replace,
      added: toAdd.length,
      total: target.images.length,
      dropped: incoming.length - toAdd.length + (payload.dropped || 0)
    };
  })();
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || !message.type) return;
  if (message.type === "pipeline:log") {
    serverLog(
      String(message.stage || "extension"),
      String(message.event || "client"),
      (message.fields && typeof message.fields === "object") ? message.fields : {},
      String(message.level || "info")
    );
    sendResponse({ ok: true });
    return true;
  }
  if (message.type === "pipeline:status") {
    getStatus()
      .then((status) => sendResponse({ ok: true, status }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:manifest") {
    getManifest(message.barcode)
      .then((manifest) => sendResponse({ ok: true, manifest }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:fill") {
    fillActiveTab(message.barcode, Boolean(message.original))
      .then((result) => sendResponse({ ok: true, result }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:select") {
    selectBarcode(message.barcode)
      .then((data) => sendResponse({ ok: true, active: data.active || "" }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:clear") {
    clearSelection()
      .then(() => sendResponse({ ok: true, active: "" }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:autopush") {
    const tabId = sender && sender.tab && sender.tab.id;
    const reqId = newReqId();
    autoPush(tabId, message.barcode, message.since, message.pushed, Boolean(message.original))
      .then((data) => {
        if (data && data.result && (data.result.added || data.result.ok === false)) {
          serverLog("extension", "autopush", {
            barcode: message.barcode,
            added: data.result.added || 0,
            ok: data.result.ok !== false,
            error: data.result.error || null
          }, data.result.ok === false ? "warning" : "info", reqId);
        }
        sendResponse({ ok: true, pushed: data.pushed, result: data.result });
      })
      .catch((error) => {
        serverLog("extension", "autopush-failed", { barcode: message.barcode, error: String(error.message || error) }, "warning", reqId);
        sendResponse({ ok: false, error: String(error.message || error) });
      });
    return true;
  }
  if (message.type === "pipeline:matchphoto") {
    const tabId = sender && sender.tab && sender.tab.id;
    chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: thumbDataUrlInPage,
      args: [{ barcode: message.barcode, photoIndex: message.photoIndex }]
    })
      .then((results) => {
        const info = results && results[0] ? results[0].result : null;
        if (!info || !info.ok) throw new Error(info ? info.error : "could not read the photo");
        return matchPhoto(message.barcode, info.image);
      })
      .then((match) => sendResponse({ ok: true, match }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:capture-item-info") {
    const tabId = sender && sender.tab && sender.tab.id;
    captureItemInfo(tabId, message.partNumber)
      .then((data) => sendResponse(data))
      .catch((error) => {
        serverLog("extension", "item-info-failed", {
          barcode: message.partNumber || "",
          error: String(error.message || error)
        }, "warning");
        sendResponse({ ok: false, error: String(error.message || error) });
      });
    return true;
  }
  if (message.type === "pipeline:condition") {
    const tabId = sender && sender.tab && sender.tab.id;
    chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: fetchPartConditionInPage,
      args: [{ partNumber: message.partNumber || "", itemId: message.itemId || "" }]
    })
      .then((results) => {
        const info = results && results[0] ? results[0].result : null;
        if (!info || !info.ok) {
          throw new Error(info ? (info.error || ("HTTP " + info.status)) : "no condition data");
        }
        return info;
      })
      .then((info) => sendResponse({ ok: true, condition: info }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:analyze-condition") {
    analyzeCondition(message.condition)
      .then((data) => sendResponse({ ok: true, analysis: data }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:fixlight") {
    const tabId = sender && sender.tab && sender.tab.id;
    fixLight(tabId, message.barcode, message.photoIndex, message.frameId, message.direction, message.strength)
      .then((data) => sendResponse({ ok: true, ...data }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:revert-original") {
    const tabId = (sender && sender.tab && sender.tab.id) || message.tabId;
    revertToOriginal(tabId, message.barcode, message.photoIndex, message.frameId)
      .then((data) => sendResponse(data))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:restage") {
    const { barcode, frameId } = message;
    if (!barcode || !frameId) { sendResponse({ ok: false, error: "barcode and frameId required" }); return false; }
    fetch(SERVER + "/api/items/" + encodeURIComponent(barcode) + "/frames/" + encodeURIComponent(frameId) + "/restage", { method: "POST" })
      .then(async (response) => {
        let data = {};
        try { data = await response.json(); } catch (_) {}
        serverLog("extension", "restage", { barcode, frameId, status: response.status }, response.ok ? "info" : "warning");
        sendResponse({ ok: response.ok, status: response.status, ...data });
      })
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:card-mode") {
    getJson("/api/items/" + encodeURIComponent(message.barcode))
      .then((item) => {
        const frames = (item && item.frames) || [];
        const f = frames[0] || {};
        const stage = f.stage || {};
        const mode = (stage.params && stage.params.mode) || stage.mode || f.requestedMode || "";
        sendResponse({ ok: true, mode, frameId: f.frameId || "", stageStatus: stage.status || "" });
      })
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:feedback") {
    const tabId = sender && sender.tab && sender.tab.id;
    recordFeedback(tabId, message)
      .then((data) => sendResponse(data))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:sync-slots") {
    const tabId = sender && sender.tab && sender.tab.id;
    syncSlots(tabId, message.part)
      .then((data) => sendResponse(data))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:inject") {
    chrome.tabs.query({ active: true, currentWindow: true })
      .then((tabs) => {
        const tab = tabs && tabs[0];
        return injectSite(tab && tab.id).then(() => ({ tabId: tab && tab.id }));
      })
      .then((info) => sendResponse({ ok: true, tabId: info.tabId }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:session-create") {
    sessionCreate()
      .then((session) => sendResponse({ ok: true, session }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:session-list") {
    sessionList()
      .then((data) => sendResponse({ ok: true, sessions: data.sessions || [], guard: data.guard || {} }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:session-snapshot") {
    sessionSnapshot(message.id, message.cards)
      .then((data) => sendResponse({ ok: true, ...data }))
      .catch((error) => {
        serverLog("extension", "session-snapshot-failed", {
          sessionId: message.id,
          cards: Array.isArray(message.cards) ? message.cards.length : null,
          error: String(error.message || error)
        }, "warning");
        sendResponse({ ok: false, error: String(error.message || error) });
      });
    return true;
  }
  if (message.type === "pipeline:session-image") {
    sessionImage(message.id, message.hash)
      .then((dataUrl) => sendResponse({ ok: true, dataUrl }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:session-image-put") {
    sessionImagePut(message.id, message.hash, message.dataUrl)
      .then((data) => sendResponse({ ok: true, ...data }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:session-delete") {
    sessionDelete(message.id)
      .then(() => sendResponse({ ok: true }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:session-restore") {
    const tabId = sender && sender.tab && sender.tab.id;
    sessionRestore(tabId, message.id, message.inputSelector)
      .then((result) => sendResponse({ ok: true, result }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:stage-context") {
    stageContext(message.tabId)
      .then((data) => sendResponse({ ok: true, ...data }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:open-stage") {
    const tabId = (sender && sender.tab && sender.tab.id) || message.tabId;
    openStage(tabId, message.session)
      .then((data) => sendResponse({ ok: true, ...data }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:open-batch") {
    const tabId = (sender && sender.tab && sender.tab.id) || message.tabId;
    openBatch(tabId, message.session)
      .then((data) => sendResponse({ ok: true, ...data }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:stage-relay") {
    stageRelay(message.barcode, message.frameIds, message.tabId, message.session)
      .then((result) => sendResponse(result))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:push-all-staged") {
    const tabId = Number(message.tabId || (sender && sender.tab && sender.tab.id) || 0);
    pushAllStaged(tabId, Boolean(message.allowBlocked))
      .then((result) => sendResponse({ ok: true, ...result }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
  if (message.type === "pipeline:sync-pending") {
    const tabId = Number(message.tabId || (sender && sender.tab && sender.tab.id) || 0);
    syncPendingStaged(tabId, message.active)
      .then((result) => sendResponse({ ok: true, ...result }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
    return true;
  }
});

chrome.commands.onCommand.addListener(async (command) => {
  if (command !== "toggle-overlay") return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) return;
  chrome.tabs.sendMessage(tab.id, { type: "toggle-overlay" }).catch(() => {});
});

