const SERVER = "http://127.0.0.1:8787";
const MAX_IMAGES = 7;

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
  const response = await fetch(SERVER + "/api/selection", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ barcode: value })
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || ("select returned " + response.status));
  }
  return response.json();
}

async function clearSelection() {
  const response = await fetch(SERVER + "/api/items/active/clear", { method: "POST" });
  if (!response.ok) throw new Error("clear returned " + response.status);
  return response.json();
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
    args: [{ barcode, photoIndex, dataUrl }]
  });
  const replaced = replaceResults && replaceResults[0] ? replaceResults[0].result : null;
  if (!replaced || !replaced.ok) {
    throw new Error(replaced ? replaced.error : "could not replace the photo");
  }
  return {
    frameId,
    distance: match ? match.distance : null,
    replaced,
    strength
  };
}

async function injectSite(tabId) {
  if (!tabId) throw new Error("No tab to inject into.");
  await chrome.scripting.executeScript({ target: { tabId }, files: ["site.js", "notify.js"] });
}

async function injectMatchingTabs() {
  try {
    const tabs = await chrome.tabs.query({});
    for (const tab of tabs) {
      if (!tab.id) continue;
      const url = tab.url || "";
      if (/bulkimaging|bulk[-_]imaging/i.test(url)) {
        injectSite(tab.id).catch(() => {});
      }
    }
  } catch (error) {
    // best effort
  }
}

chrome.runtime.onInstalled.addListener(() => { injectMatchingTabs(); });
chrome.runtime.onStartup.addListener(() => { injectMatchingTabs(); });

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

async function buildPayload(barcode) {
  const manifest = await getManifest(barcode);
  if (!manifest || !Array.isArray(manifest.images) || !manifest.images.length) {
    throw new Error("No approved staged images for " + barcode + ".");
  }
  const selected = manifest.images.slice(0, MAX_IMAGES);
  const images = [];
  for (const image of selected) {
    const dataUrl = await fetchDataUrl(image.previewAbsoluteUrl || image.absoluteUrl);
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
  const itemList = typeof items !== "undefined" && Array.isArray(items)
    ? items
    : (Array.isArray(window.items) ? window.items : []);
  const addFiles = typeof processFilesForItem === "function"
    ? processFilesForItem
    : window.processFilesForItem;
  if (!itemList.length || typeof addFiles !== "function") {
    return Promise.resolve({ ok: false, error: "Bulk page is not ready." });
  }
  const target = itemList.find((entry) => String(entry.partNumber || "").toLowerCase() === key);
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
    const files = [];
    for (let index = 0; index < fresh.length; index += 1) {
      files.push(await toFile(fresh[index], index));
    }
    await addFiles(files, target);
    fresh.forEach((entry) => { pushed[entry.frameId] = true; });
    return {
      ok: true,
      added: files.length,
      total: target.images.length,
      skipped: (payload.images || []).length - files.length,
      frameIds: fresh.map((entry) => entry.frameId)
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

function replaceCardPhotoInPage(payload) {
  const part = String(payload.barcode || "").toLowerCase();
  const card = Array.from(document.querySelectorAll(".bi-card")).find((c) => {
    const badge = c.querySelector(".part-number-badge");
    return badge && badge.textContent.trim().toLowerCase() === part;
  });
  if (!card) return Promise.resolve({ ok: false, error: "card not found" });
  const wrappers = Array.from(card.querySelectorAll(".thumbnail-wrapper")).filter(
    (node) => !node.classList.contains("placeholder-box") && node.querySelector("img")
  );
  const old = wrappers[payload.photoIndex - 1];
  if (!old) return Promise.resolve({ ok: false, error: "photo not found" });
  const remove = old.querySelector(".remove-btn");
  if (!remove) return Promise.resolve({ ok: false, error: "remove button not found" });
  const itemList = typeof items !== "undefined" && Array.isArray(items)
    ? items
    : (Array.isArray(window.items) ? window.items : []);
  const addFiles = typeof processFilesForItem === "function"
    ? processFilesForItem
    : window.processFilesForItem;
  const target = itemList.find(
    (entry) => String(entry.partNumber || "").toLowerCase() === part
  );
  if (!target || typeof addFiles !== "function") {
    return Promise.resolve({ ok: false, error: "page is not ready" });
  }
  // Exact markup is captured in snippets/modal-remove.html:
  //   #removeImageModal .modal  ->  #confirmRemoveImage (Remove) / .ds-btn--danger
  const CONFIRM_WORDS = /(remove|delete|confirm|yes|ok|continue)/i;
  const CANCEL_WORDS = /(cancel|close|no\b|keep|back)/i;

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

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
        exact.click();
        await waitForDisconnect(1200);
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
          button.click();
          await waitForDisconnect(1200);
          return true;
        }
      }
      await sleep(60);
    }
    console.log("[PP-fix] no remove modal detected; continuing");
    return false;
  }

  return (async () => {
    remove.click();
    await confirmRemoval();
    await new Promise((resolve) => setTimeout(resolve, 180));
    const response = await fetch(payload.dataUrl);
    const blob = await response.blob();
    const file = new File(
      [blob],
      (payload.barcode || "photo") + "_bright.jpg",
      { type: blob.type || "image/jpeg" }
    );
    await addFiles([file], target);
    await new Promise((resolve) => setTimeout(resolve, 250));
    const count = Array.isArray(target.images) ? target.images.length : 0;
    return { ok: true, newIndex: count, count };
  })();
}

function fetchPartConditionInPage(partNumber) {
  const url = "/hub/Item/GetItemByPartNumber?partNumber=" + encodeURIComponent(partNumber);
  return fetch(url, { credentials: "include", headers: { Accept: "application/json" } })
    .then((response) => {
      if (!response.ok) return { ok: false, status: response.status };
      return response.json().then((data) => {
        const item = (data && data.Data) || {};
        return {
          ok: true,
          partNumber: item.Partnum || partNumber,
          title: item.Title || "",
          conditionDescription: item.ConditionDescription || "",
          description: item.Description || ""
        };
      });
    })
    .catch((error) => ({ ok: false, error: String(error.message || error) }));
}

async function autoPush(tabId, barcode, sinceIso, pushedIds) {
  if (!tabId) throw new Error("No tab to push into.");
  const t0 = performance.now();
  const manifest = await getStaged(barcode);
  const t1 = performance.now();
  const pushed = new Set(pushedIds || []);
  const wanted = (manifest.images || []).filter((image) => {
    if (!image || !image.frameId) return false;
    if (pushed.has(image.frameId)) return false;
    if (sinceIso && image.received && image.received < sinceIso) return false;
    return true;
  });
  if (!wanted.length) return { pushed: [], result: null };
  const images = [];
  for (const image of wanted) {
    const dataUrl = await fetchDataUrl(image.previewAbsoluteUrl || image.absoluteUrl);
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
  const pushedOut = result && Array.isArray(result.frameIds)
    ? result.frameIds
    : wanted.map((image) => image.frameId);
  console.log(
    "[PP] autopush", barcode,
    "staged_ms", Math.round(t1 - t0),
    "fetch_ms", Math.round(t2 - t1),
    "inject_ms", Math.round(t3 - t2),
    "images", images.length,
    "result", result
  );
  return { pushed: pushedOut, result };
}

async function fillActiveTab(barcodeOverride) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) throw new Error("No active tab.");
  const url = tab.url || "";
  if (!/^https:\/\/np\.swedemom\.com\/hub\/Account\/BulkImagingPage/i.test(url)) {
    throw new Error("Open the company Bulk Imaging page first.");
  }
  const status = await getStatus();
  const barcode = String(barcodeOverride || status.active || "").trim();
  if (!barcode) throw new Error("No scanned item. Scan a barcode in the local pipeline first.");
  const payload = await buildPayload(barcode);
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
  const target = itemList.find((entry) => String(entry.partNumber || "").toLowerCase() === key);
  if (!target) {
    return Promise.resolve({
      ok: false,
      error: "Part " + partNumber + " is not on this page. Scan it on the page, then fill again."
    });
  }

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
    fillActiveTab(message.barcode)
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
    autoPush(tabId, message.barcode, message.since, message.pushed)
      .then((data) => sendResponse({ ok: true, pushed: data.pushed, result: data.result }))
      .catch((error) => sendResponse({ ok: false, error: String(error.message || error) }));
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
  if (message.type === "pipeline:condition") {
    const tabId = sender && sender.tab && sender.tab.id;
    chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: fetchPartConditionInPage,
      args: [message.partNumber]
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
});

chrome.commands.onCommand.addListener(async (command) => {
  if (command !== "toggle-overlay") return;
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) return;
  chrome.tabs.sendMessage(tab.id, { type: "toggle-overlay" }).catch(() => {});
});
