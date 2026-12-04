const $ = (id) => document.getElementById(id);

let batch = { active: "", items: [] };
let activeBarcode = "";
let activeTab = "all";
let lastPhotos = [];
let frameByName = new Map();
const rowNodes = new Map();
const cardNodes = new Map();
const stripNodes = new Map();
let unassignedRow = null;
let knownFrames = null;
let storeVersion = -1;
const pageOpenedAt = Date.now();
let pendingScrollBarcode = null;
let captureName = null;
let capturePinned = false;
let dragData = null;
let lastDragAt = 0;
let simReady = false;
let snapping = false;
let toastTimerId = 0;
let sseConnected = false;
let eventStream = null;
let refreshTimer = 0;
let offlineNotified = false;
let burst = { text: "", last: 0, target: null, preValue: "", timer: 0 };
const metaRequests = new Set();

function focusLabel(verdict) {
  return verdict === "retake" ? "retake" : verdict === "check" ? "check focus" : verdict === "unreadable" ? "unreadable" : verdict === "pending" ? "checking focus" : "in focus";
}
function chipText(verdict) {
  if (verdict === "retake") return "\u00d7 Retake";
  if (verdict === "check") return "! Check focus";
  if (verdict === "unreadable") return "? Can't read";
  if (verdict === "pending") return "\u2026 Checking focus";
  return "\u2713 In focus";
}
function focusBadgeText(verdict) {
  if (verdict === "retake") return "Retake";
  if (verdict === "check") return "Check focus";
  if (verdict === "unreadable") return "Can't read photo";
  if (verdict === "pending") return "Checking focus\u2026";
  return "In focus";
}
function stagePass(frame) {
  const stage = frame && frame.stage;
  const gate = stage && (stage.hardGate || stage.hard_gate);
  return Boolean(
    stage
      && stage.status === "done"
      && stage.rule
      && stage.rule.verdict === "pass"
      && !(gate && gate.fail)
  );
}
function stageBusy(frame) {
  const stage = frame && frame.stage;
  return Boolean(stage && (stage.status === "queued" || stage.status === "running"));
}
function cleanupText(entry) {
  if (!entry || entry.unassigned) return "Not in a part";
  if (entry.decision === "approved") return "Approved";
  if (entry.decision === "rejected") return "Sent back";
  const stage = entry.stage;
  if (!stage) return "Waiting to clean";
  if (stage.status === "queued") return "Waiting to clean";
  if (stage.status === "running") return "Cleaning background";
  if (stage.status === "error") return "Cleanup failed";
  if (stage.status === "done") return stagePass(entry) ? "Ready to check" : "Needs a look";
  return "Waiting to clean";
}
function cardStatus(entry) {
  if (entry.decision === "approved") return { text: "Approved", tone: "ok" };
  if (entry.decision === "rejected") return { text: "Sent back", tone: "bad" };
  if (entry.unassigned) return { text: "Not in a part", tone: "" };
  const stage = entry.stage;
  if (!stage) return { text: "Waiting to clean", tone: "warn" };
  if (stage.status === "queued") return { text: "Waiting to clean", tone: "warn" };
  if (stage.status === "running") return { text: "Cleaning background", tone: "warn" };
  if (stage.status === "error") return { text: "Cleanup failed", tone: "bad" };
  if (stage.status === "done") return stagePass(entry) ? { text: "Ready to check", tone: "ok" } : { text: "Needs a look", tone: "bad" };
  return { text: "Waiting to clean", tone: "warn" };
}

function itemEntries(item) {
  return (item.frames || [])
    .map((frame) => frameByName.get(frame.name) || { ...frame, itemBarcode: item.barcode, itemCompleted: Boolean(item.completed), unassigned: false })
    .sort((a, b) => (a.order || 0) - (b.order || 0));
}

function unassignedEntries() {
  return lastPhotos
    .filter((photo) => !frameByName.has(photo.name))
    .map((photo) => ({
      ...photo,
      itemBarcode: "",
      itemCompleted: false,
      frameId: null,
      stage: null,
      decision: null,
      unassigned: true,
    }))
    .sort((a, b) => String(b.received || "").localeCompare(String(a.received || "")));
}

function allEntries() {
  const entries = [...frameByName.values()];
  for (const entry of unassignedEntries()) entries.push(entry);
  return entries;
}

function entryByName(name) {
  if (frameByName.has(name)) return frameByName.get(name);
  return unassignedEntries().find((entry) => entry.name === name) || null;
}

function partStats(entries) {
  const total = entries.length;
  const approved = entries.filter((frame) => frame.decision === "approved").length;
  const ready = entries.filter((frame) => stagePass(frame) && !frame.decision).length;
  const busy = entries.filter(stageBusy).length;
  const retake = entries.filter((frame) => frame.verdict === "retake").length;
  const check = entries.filter((frame) => frame.verdict === "check").length;
  const cleaned = entries.filter((frame) => frame.stage && frame.stage.status === "done").length;
  return { total, approved, ready, busy, retake, check, cleaned, allApproved: total > 0 && approved === total };
}

function partFlags(entries) {
  const needsReshoot = entries.some((frame) =>
    frame.decision === "rejected" || (frame.verdict === "retake" && frame.decision !== "approved")
  );
  const needsManual = !needsReshoot && entries.some((frame) => {
    if (frame.decision === "approved") return false;
    if (frame.verdict === "check") return true;
    const stage = frame.stage;
    if (!stage) return false;
    if (stage.status === "error") return true;
    if (stage.status === "done") {
      if (!stagePass(frame)) return true;
      return !frame.decision;
    }
    return false;
  });
  return { needsReshoot, needsManual };
}

function partStatus(entries, item) {
  const flags = partFlags(entries);
  const stats = partStats(entries);
  if (flags.needsReshoot) return { label: "Needs reshoot", tone: "bad", row: "needs-reshoot", flags, stats };
  if (flags.needsManual) return { label: "Manual check", tone: "warn", row: "manual", flags, stats };
  if (item.completed) return { label: "Done", tone: "ok", row: "done", flags, stats };
  if (stats.allApproved) return { label: "All approved", tone: "ok", row: "done", flags, stats };
  if (stats.busy) return { label: "Cleaning", tone: "warn", row: "processing", flags, stats };
  if (!stats.total) return { label: "Waiting", tone: "", row: "", flags, stats };
  return { label: "In progress", tone: "", row: "", flags, stats };
}

function metaText(stats) {
  if (!stats.total) return "0 photos";
  const plural = stats.total === 1 ? "" : "s";
  const bits = [stats.total + " photo" + plural];
  if (stats.approved) bits.push(stats.approved + " approved");
  if (stats.ready) bits.push(stats.ready + " ready");
  if (stats.busy) bits.push(stats.busy + " cleaning");
  if (stats.retake) bits.push(stats.retake + " retake");
  if (!stats.approved && !stats.ready && !stats.busy && !stats.retake && stats.check) bits.push(stats.check + " check focus");
  return bits.join(" \u00b7 ");
}

function makeBadge(text, kind) {
  const badge = document.createElement("span");
  badge.className = "badge " + kind;
  badge.textContent = text;
  return badge;
}

function setStatus(state, label) {
  $("dot").dataset.state = state;
  $("status").textContent = label;
}

function toast(text, bad) {
  const element = $("toast");
  element.textContent = text;
  element.className = "toast" + (bad ? " bad" : "");
  element.hidden = false;
  clearTimeout(toastTimerId);
  toastTimerId = setTimeout(() => { element.hidden = true; }, 6000);
}

const rowObserver = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    const row = rowNodes.get(entry.target.dataset.barcode);
    if (!row || !row.item) continue;
    if (!row.item.metaState && !metaRequests.has(row.item.barcode)) {
      requestPartMeta(row.item.barcode, false);
    }
  }
}, { rootMargin: "300px 0px" });

function refBox(text, action, onClick) {
  const box = document.createElement("div");
  box.className = "ref-box";
  const label = document.createElement("span");
  label.textContent = text;
  box.append(label);
  if (action && onClick) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "retry";
    button.textContent = action;
    button.addEventListener("click", (event) => { event.stopPropagation(); onClick(); });
    box.append(button);
  }
  return box;
}

function ensureRow(barcode) {
  let row = rowNodes.get(barcode);
  if (row) return row;

  const section = document.createElement("section");
  section.className = "part-row";
  section.dataset.barcode = barcode;
  section.setAttribute("role", "group");

  const ident = document.createElement("div");
  ident.className = "part-ident";
  const line = document.createElement("div");
  line.className = "part-line";
  const number = document.createElement("button");
  number.type = "button";
  number.className = "part-name-wrap";
  number.title = "Click to focus this part for new photos.";
  number.addEventListener("click", () => selectPart(barcode, { scroll: false }));
  const badges = document.createElement("div");
  badges.className = "part-badges";
  line.append(number, badges);
  const title = document.createElement("p");
  title.className = "part-title-text";
  const meta = document.createElement("p");
  meta.className = "part-meta";
  const actions = document.createElement("div");
  actions.className = "part-actions";
  ident.append(line, title, meta, actions);

  const ref = document.createElement("div");
  ref.className = "part-ref";
  const photos = document.createElement("div");
  photos.className = "part-photos";

  section.append(ident, ref, photos);

  section.addEventListener("dragover", (event) => {
    if (!dragData || dragData.from === barcode) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    section.classList.add("drop");
  });
  section.addEventListener("dragleave", (event) => {
    if (!section.contains(event.relatedTarget)) section.classList.remove("drop");
  });
  section.addEventListener("drop", async (event) => {
    let payload = dragData;
    if (!payload) {
      try { payload = JSON.parse(event.dataTransfer.getData("application/json") || "null"); } catch { payload = null; }
    }
    if (!payload || payload.from === barcode) return;
    event.preventDefault();
    section.classList.remove("drop");
    await movePhoto(payload, barcode);
  });

  row = { section, number, badges, title, meta, actions, ref, photos, item: null };
  rowNodes.set(barcode, row);
  rowObserver.observe(section);
  return row;
}

function ensureUnassignedRow() {
  if (unassignedRow) return unassignedRow;
  const section = document.createElement("section");
  section.className = "part-row unassigned";
  section.setAttribute("role", "group");
  const ident = document.createElement("div");
  ident.className = "part-ident";
  const line = document.createElement("div");
  line.className = "part-line";
  const name = document.createElement("span");
  name.className = "part-name-wrap";
  name.textContent = "Unassigned";
  const meta = document.createElement("p");
  meta.className = "part-meta";
  meta.textContent = "Drag photos onto a part number to file them.";
  ident.append(line, meta);
  line.append(name);
  const ref = document.createElement("div");
  ref.className = "part-ref";
  ref.append(refBox("No reference"));
  const photos = document.createElement("div");
  photos.className = "part-photos";
  section.append(ident, ref, photos);
  unassignedRow = { section, photos, meta };
  return unassignedRow;
}

async function requestPartMeta(barcode, force) {
  if (metaRequests.has(barcode)) return;
  metaRequests.add(barcode);
  try {
    const response = await fetch("/api/parts/" + encodeURIComponent(barcode) + "/fetch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: Boolean(force) })
    });
    if (!response.ok) throw new Error("part details returned " + response.status);
    if (force) toast("Fetching part details again.");
  } catch (error) {
    if (force) toast("Could not fetch part details: " + (error.message || error), true);
  } finally {
    metaRequests.delete(barcode);
  }
}

function renderRef(row, item) {
  row.ref.replaceChildren();
  const state = item.metaState || "";
  if (state === "ok" && item.referenceUrl) {
    const link = document.createElement("a");
    link.href = item.referenceUrl;
    link.target = "_blank";
    link.rel = "noreferrer";
    const img = document.createElement("img");
    img.loading = "lazy";
    img.alt = "Reference for " + item.barcode;
    img.src = item.referenceUrl;
    img.addEventListener("error", () => {
      link.replaceChildren(refBox("Reference unavailable"));
    });
    link.append(img);
    const label = document.createElement("span");
    label.textContent = "Reference";
    row.ref.append(link, label);
    return;
  }
  if (state === "pending" || state === "") {
    row.ref.append(refBox("Fetching details\u2026"));
    return;
  }
  if (state === "auth") {
    row.ref.append(refBox("Station login needed", "Retry", () => requestPartMeta(item.barcode, true)));
    return;
  }
  if (state === "missing") {
    row.ref.append(refBox("No station record"));
    return;
  }
  row.ref.append(refBox("Details failed", "Retry", () => requestPartMeta(item.barcode, true)));
}

function renderPhotoRows(row, entries) {
  const container = row.photos;
  container.querySelectorAll(".part-photos-empty").forEach((element) => element.remove());
  if (!entries.length) {
    const empty = document.createElement("p");
    empty.className = "part-photos-empty";
    empty.textContent = row.section && row.section.classList.contains("unassigned")
      ? "No unassigned photos."
      : "No photos yet. New photos for this part will land here.";
    container.append(empty);
    return;
  }
  entries.forEach((entry, index) => {
    let node = cardNodes.get(entry.name);
    if (!node) {
      node = buildCard(entry);
      cardNodes.set(entry.name, node);
    }
    updateCard(node, entry);
    const current = container.children[index];
    if (current !== node.article) container.insertBefore(node.article, current || null);
  });
}

function updateRow(row, item) {
  row.item = item;
  const entries = itemEntries(item);
  const status = partStatus(entries, item);
  row.section.classList.remove("needs-reshoot", "manual", "done", "processing");
  if (status.row) row.section.classList.add(status.row);
  row.section.classList.toggle("focused", activeBarcode === item.barcode);
  row.number.textContent = item.barcode;
  row.number.classList.toggle("focused", activeBarcode === item.barcode);

  const badges = row.badges;
  badges.replaceChildren();
  badges.append(makeBadge(status.label, status.tone));

  const state = item.metaState || "";
  let titleText = "";
  let titleClass = "part-title-text";
  if (state === "ok") {
    titleText = item.title || "Untitled part";
  } else if (state === "pending" || state === "") {
    titleText = "Fetching part details\u2026";
    titleClass += " muted";
  } else if (state === "missing") {
    titleText = "No station record";
    titleClass += " muted";
  } else if (state === "auth") {
    titleText = "Station login needed";
    titleClass += " bad";
  } else {
    titleText = "Details unavailable";
    titleClass += " bad";
  }
  row.title.textContent = titleText;
  row.title.className = titleClass;
  row.title.title = state === "ok" ? (item.title || "") : (item.metaError || titleText);

  row.meta.textContent = metaText(status.stats)
    + (activeBarcode === item.barcode ? " \u00b7 New photos go here" : "")
    + (item.completed ? " \u00b7 Marked done" : "");

  const actions = row.actions;
  actions.replaceChildren();
  if (status.stats.cleaned) {
    const check = document.createElement("a");
    check.className = "link" + (status.stats.ready ? " primary" : "");
    check.href = "/verify?barcode=" + encodeURIComponent(item.barcode);
    check.textContent = status.stats.ready ? "Check " + status.stats.ready + " ready" : "Check photos";
    actions.append(check);
  }
  const isDone = Boolean(item.completed);
  const done = document.createElement("button");
  done.type = "button";
  done.textContent = isDone ? "Reopen" : "Mark done";
  if (!isDone) {
    done.disabled = status.stats.busy > 0 || status.stats.total === 0;
    done.title = status.stats.busy > 0 ? "Wait for background cleanup to finish" : status.stats.total === 0 ? "Add a photo first" : "";
    done.classList.toggle("primary", status.stats.allApproved);
  }
  done.addEventListener("click", () => setCompleted(item.barcode, !isDone));
  actions.append(done);

  renderRef(row, item);
  renderPhotoRows(row, entries);
}

function inTab(info) {
  if (activeTab === "all") return true;
  if (activeTab === "reshoot") return info.status.flags.needsReshoot;
  return info.status.flags.needsManual;
}

function renderTabs(allInfo) {
  const reshoot = allInfo.filter((info) => info.status.flags.needsReshoot).length;
  const manual = allInfo.filter((info) => info.status.flags.needsManual).length;
  $("tab-all-count").textContent = String(allInfo.length);
  $("tab-reshoot-count").textContent = String(reshoot);
  $("tab-manual-count").textContent = String(manual);
  document.querySelectorAll(".tab").forEach((tab) => {
    const active = tab.dataset.tab === activeTab;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
  });
}

function renderBoard() {
  const items = batch.items.slice().sort((a, b) => String(a.created || "").localeCompare(String(b.created || "")) || a.barcode.localeCompare(b.barcode));
  const allInfo = items.map((item) => {
    const entries = itemEntries(item);
    return { item, entries, status: partStatus(entries, item) };
  });

  if (pendingScrollBarcode) {
    const target = allInfo.find((info) => info.item.barcode === pendingScrollBarcode);
    if (target && !inTab(target)) activeTab = "all";
  }
  renderTabs(allInfo);

  const list = $("board-list");
  const visible = allInfo.filter(inTab);
  const seenRows = new Set();
  const seenCards = new Set();
  let index = 0;

  for (const info of visible) {
    seenRows.add(info.item.barcode);
    const row = ensureRow(info.item.barcode);
    updateRow(row, info.item);
    for (const entry of info.entries) seenCards.add(entry.name);
    const current = list.children[index];
    if (current !== row.section) list.insertBefore(row.section, current || null);
    index += 1;
  }
  for (const [barcode, row] of rowNodes) {
    if (!seenRows.has(barcode)) row.section.remove();
  }

  const unassigned = unassignedEntries();
  const showUnassigned = activeTab === "all" && unassigned.length > 0;
  if (showUnassigned) {
    const row = ensureUnassignedRow();
    row.meta.textContent = unassigned.length + " photo" + (unassigned.length === 1 ? "" : "s") + " \u00b7 Drag onto a part to file";
    renderPhotoRows(row, unassigned);
    for (const entry of unassigned) seenCards.add(entry.name);
    const current = list.children[index];
    if (current !== row.section) list.insertBefore(row.section, current || null);
    index += 1;
  } else if (unassignedRow) {
    unassignedRow.section.remove();
  }

  for (const [name, node] of [...cardNodes]) {
    if (!seenCards.has(name)) {
      node.article.remove();
      cardNodes.delete(name);
    }
  }

  const hasContent = visible.length > 0 || showUnassigned;
  $("board-empty").hidden = hasContent;
  if (!hasContent) {
    $("board-empty").querySelector("h2").textContent = activeTab === "reshoot"
      ? "Nothing needs a reshoot"
      : activeTab === "manual" ? "Nothing needs a manual check" : "Scan a part number";
    $("board-empty").querySelector("p").textContent = activeTab === "reshoot"
      ? "Every part has an in-focus, approved photo."
      : activeTab === "manual" ? "No photos are waiting for a person to check." : "Part blocks stay in scan order. Titles and reference photos load from the station.";
  }

  if (pendingScrollBarcode) {
    const row = rowNodes.get(pendingScrollBarcode);
    if (row) {
      const target = row;
      requestAnimationFrame(() => {
        target.section.scrollIntoView({ block: "center", behavior: "smooth" });
        target.section.classList.remove("flash");
        void target.section.offsetWidth;
        target.section.classList.add("flash");
      });
    }
    pendingScrollBarcode = null;
  }
}

function updateTop() {
  const frames = [...frameByName.values()];
  const busy = frames.filter(stageBusy).length;
  const ready = frames.filter((frame) => stagePass(frame) && !frame.decision).length;
  const live = $("live");
  if (busy) {
    live.hidden = false;
    $("live-text").textContent = "Cleaning " + busy;
  } else {
    live.hidden = true;
  }
  const count = $("ready-count");
  count.hidden = ready === 0;
  count.textContent = String(ready);
  const canSnap = simReady && Boolean(activeBarcode) && !snapping;
  $("sim-snap").disabled = !canSnap;
  $("sim-burst").disabled = !canSnap;
  $("sim-hint").textContent = activeBarcode ? "No camera needed. Uses the focused part." : "Focus a part first.";
}

async function selectPart(value, options) {
  const barcode = String(value || "").trim();
  if (!barcode) {
    $("scan-input").focus();
    return;
  }
  try {
    const response = await fetch("/api/items/active", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ barcode })
    });
    if (!response.ok) throw new Error("focus returned " + response.status);
    const data = await response.json();
    activeBarcode = data.active || barcode;
    if (options && options.scroll) pendingScrollBarcode = activeBarcode;
    closeCapture();
    $("scan-input").value = "";
    $("scan-input").focus();
    await refresh();
  } catch (error) {
    toast("Could not focus " + barcode + ": " + (error.message || error), true);
    setStatus("down", "Offline");
  }
}

async function setCompleted(barcode, completed) {
  try {
    const response = await fetch("/api/items/" + encodeURIComponent(barcode) + "/completed", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ completed })
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || ("update returned " + response.status));
    if (completed) {
      activeBarcode = data.active || "";
      toast(barcode + " marked done. Scan the next part.");
      await refresh();
    } else {
      toast(barcode + " reopened.");
      await selectPart(barcode, { scroll: false });
    }
  } catch (error) {
    toast("Could not update the part: " + (error.message || error), true);
  }
}

async function movePhoto(payload, to) {
  try {
    const url = payload.from
      ? "/api/items/" + encodeURIComponent(payload.from) + "/frames/" + encodeURIComponent(payload.frameId) + "/move"
      : "/api/items/" + encodeURIComponent(to) + "/frames";
    const body = payload.from ? { to } : { name: payload.name };
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || ("move returned " + response.status));
    toast((payload.from ? "Moved to " : "Added to ") + to + ". Background cleanup started.");
    await refresh();
  } catch (error) {
    toast("Could not move photo: " + (error.message || error), true);
  }
}

function buildCard(entry) {
  const article = document.createElement("article");
  article.className = "photo-card " + entry.verdict;
  article.draggable = true;
  article.title = "Click to view full size. Drag onto a part to move it.";

  const img = document.createElement("img");
  img.loading = "lazy";
  img.draggable = false;
  img.addEventListener("error", () => {
    const placeholder = document.createElement("div");
    placeholder.className = "card-placeholder";
    placeholder.textContent = "Photo unavailable";
    img.replaceWith(placeholder);
  });

  const top = document.createElement("div");
  top.className = "photo-top";
  const chip = document.createElement("span");
  chip.className = "chip";
  top.append(chip);

  const foot = document.createElement("div");
  foot.className = "photo-foot";
  const status = document.createElement("span");
  status.className = "photo-status";
  const check = document.createElement("a");
  check.className = "photo-check";
  check.textContent = "Check";
  check.hidden = true;
  foot.append(status, check);

  article.append(img, top, foot);
  const node = { article, img, chip, status, check, entry: null };

  article.addEventListener("click", (event) => {
    if (event.target.closest("a,button")) return;
    if (Date.now() - lastDragAt < 350) return;
    if (node.entry) showCapture(node.entry, true);
  });
  article.addEventListener("dragstart", (event) => {
    const current = node.entry;
    if (!current || !current.name) { event.preventDefault(); return; }
    const payload = current.unassigned
      ? { name: current.name, from: "", frameId: null }
      : { name: current.name, from: current.itemBarcode, frameId: current.frameId };
    if (!payload.from && !current.unassigned) { event.preventDefault(); return; }
    dragData = payload;
    lastDragAt = Date.now();
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("application/json", JSON.stringify(payload));
    event.dataTransfer.setData("text/plain", payload.name);
    article.classList.add("dragging");
  });
  article.addEventListener("dragend", () => {
    dragData = null;
    article.classList.remove("dragging");
    document.querySelectorAll(".part-row.drop").forEach((element) => element.classList.remove("drop"));
  });
  return node;
}

function updateCard(node, entry) {
  node.entry = entry;
  if (node.img.getAttribute("src") !== entry.url) {
    node.img.src = entry.url;
    node.img.alt = "Photo received at " + new Date(entry.received).toLocaleTimeString();
  }
  node.img.title = entry.name;
  node.chip.className = "chip " + entry.verdict;
  node.chip.textContent = chipText(entry.verdict);
  if (entry.focus && entry.focus.reasons) node.chip.title = entry.focus.reasons.join(" ");

  const status = cardStatus(entry);
  node.status.textContent = status.text;
  node.status.className = "photo-status" + (status.tone ? " " + status.tone : "");

  const canCheck = stagePass(entry) && entry.decision !== "approved" && Boolean(entry.itemBarcode);
  node.check.hidden = !canCheck;
  if (canCheck) node.check.href = "/verify?barcode=" + encodeURIComponent(entry.itemBarcode);

  const dragging = node.article.classList.contains("dragging");
  node.article.className = "photo-card " + entry.verdict
    + (entry.unassigned ? " unassigned" : "")
    + (dragging ? " dragging" : "");
}

function showCapture(entry, pinned) {
  if (!entry) return;
  captureName = entry.name;
  capturePinned = Boolean(pinned);
  setCaptureFields(entry);
  $("capture").hidden = false;
  document.body.classList.add("capture-open");
  $("cap-latest").hidden = !capturePinned;
  renderStrip();
}

function setCaptureFields(entry) {
  $("cap-img").src = entry.url;
  $("cap-img").alt = "Photo received at " + new Date(entry.received).toLocaleTimeString();
  $("cap-part").textContent = entry.itemBarcode ? "Part " + entry.itemBarcode : "Not in a part";
  $("cap-time").textContent = new Date(entry.received).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const badge = $("cap-focus");
  badge.className = "focus-badge " + entry.verdict;
  badge.textContent = focusBadgeText(entry.verdict);
  $("cap-reason").textContent = entry.focus && entry.focus.reasons ? entry.focus.reasons.join(" ") : "";
  $("cap-focus-num").textContent = entry.focus && typeof entry.focus.acutance === "number" ? "Focus " + entry.focus.acutance.toFixed(2) : "";
  let clean = cleanupText(entry);
  if (stageBusy(entry)) {
    const busy = [...frameByName.values()].filter(stageBusy).length;
    if (busy > 1) clean += " \u00b7 " + busy + " in background";
  }
  $("cap-clean").textContent = clean;
  $("capture").className = "capture state-" + (entry.verdict || "pending");
}

function renderStrip() {
  const strip = $("cap-strip");
  let recent = allEntries().sort((a, b) => String(b.received || "").localeCompare(String(a.received || ""))).slice(0, 10);
  if (captureName && !recent.some((entry) => entry.name === captureName)) {
    const current = entryByName(captureName);
    if (current) recent = recent.concat([current]);
  }
  const seen = new Set();
  recent.forEach((entry, index) => {
    seen.add(entry.name);
    let thumb = stripNodes.get(entry.name);
    if (!thumb) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "cap-thumb";
      const img = document.createElement("img");
      img.alt = "";
      img.loading = "lazy";
      button.append(img);
      button.addEventListener("click", () => {
        const chosen = entryByName(entry.name);
        if (chosen) showCapture(chosen, true);
      });
      thumb = { el: button, img };
      stripNodes.set(entry.name, thumb);
    }
    thumb.img.src = entry.url;
    thumb.el.title = (entry.itemBarcode || "Unassigned") + " \u00b7 " + focusLabel(entry.verdict);
    thumb.el.className = "cap-thumb " + (entry.verdict || "pending") + (entry.name === captureName ? " current" : "");
    const current = strip.children[index];
    if (current !== thumb.el) strip.insertBefore(thumb.el, current || null);
  });
  for (const [name, thumb] of [...stripNodes]) {
    if (!seen.has(name)) {
      thumb.el.remove();
      stripNodes.delete(name);
    }
  }
}

function updateCapture() {
  if ($("capture").hidden || !captureName) return;
  const entry = entryByName(captureName);
  if (!entry) return;
  setCaptureFields(entry);
  renderStrip();
}

function closeCapture() {
  $("capture").hidden = true;
  captureName = null;
  capturePinned = false;
  document.body.classList.remove("capture-open");
}

function detectNewFrames(entries) {
  if (knownFrames === null) return;
  const fresh = entries.filter((entry) => !knownFrames.has(entry.name));
  for (const entry of entries) knownFrames.add(entry.name);
  if (!fresh.length || document.hidden) return;
  fresh.sort((a, b) => String(b.received || "").localeCompare(String(a.received || "")));
  if ($("capture").hidden) {
    showCapture(fresh[0], false);
  } else if (capturePinned) {
    $("cap-latest").hidden = false;
    renderStrip();
  } else {
    showCapture(fresh[0], false);
  }
}

async function loadSimOptions() {
  try {
    const response = await fetch("/api/simulate", { cache: "no-store" });
    if (!response.ok) return;
    const data = await response.json();
    const sources = data.sources || [];
    if (!sources.length) return;
    const select = $("sim-source");
    select.replaceChildren(...sources.map((source) => {
      const option = document.createElement("option");
      option.value = source.id;
      option.textContent = source.label + (source.kb ? "  \u00b7  " + source.kb + " KB" : "");
      return option;
    }));
    simReady = true;
    $("tools").hidden = false;
    updateTop();
  } catch {}
}

async function snap(count) {
  if (snapping || !activeBarcode) return;
  snapping = true;
  updateTop();
  const source = $("sim-source").value;
  const barcode = activeBarcode;
  try {
    for (let index = 0; index < count; index++) {
      if (index) await new Promise((resolve) => setTimeout(resolve, 650));
      const response = await fetch("/api/simulate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ barcode, source })
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || ("snap returned " + response.status));
    }
  } catch (error) {
    toast("Snap failed: " + (error.message || error), true);
  } finally {
    snapping = false;
    updateTop();
    await refresh();
  }
}

function scheduleRefresh(delay) {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(refresh, delay == null ? 160 : delay);
}

function applyItems(payload) {
  if (!payload || !Array.isArray(payload.items)) return;
  if (typeof payload.version === "number") {
    if (payload.version < storeVersion) return;
    storeVersion = payload.version;
  }
  batch = { active: payload.active || "", items: payload.items };
  activeBarcode = batch.active || "";
  frameByName = new Map();
  for (const item of batch.items) {
    for (const frame of item.frames || []) {
      frameByName.set(frame.name, {
        ...frame,
        itemBarcode: item.barcode,
        itemCompleted: Boolean(item.completed),
        unassigned: false
      });
    }
  }
  setStatus("ok", "Online");
  offlineNotified = false;
  renderBoard();
  updateTop();
  updateCapture();
  detectNewFrames(allEntries());
  scheduleRefresh(160);
}

function connectEvents() {
  if (!("EventSource" in window)) return;
  try { eventStream = new EventSource("/api/events"); } catch { return; }
  eventStream.addEventListener("open", () => { sseConnected = true; });
  eventStream.addEventListener("error", () => { sseConnected = false; });
  eventStream.addEventListener("message", (event) => {
    let payload = null;
    try { payload = JSON.parse(event.data); } catch { return; }
    applyItems(payload);
  });
}

async function refresh() {
  try {
    const [photosRes, itemsRes] = await Promise.all([
      fetch("/api/photos", { cache: "no-store" }),
      fetch("/api/items", { cache: "no-store" })
    ]);
    if (!photosRes.ok) throw new Error("photos request returned " + photosRes.status);
    if (!itemsRes.ok) throw new Error("items request returned " + itemsRes.status);
    const data = await photosRes.json();
    const nextBatch = await itemsRes.json();
    if (typeof nextBatch.version === "number" && nextBatch.version < storeVersion) {
      scheduleRefresh(120);
      return;
    }
    if (typeof nextBatch.version === "number") {
      storeVersion = Math.max(storeVersion, nextBatch.version);
    }

    batch = nextBatch;
    activeBarcode = batch.active || "";
    lastPhotos = data.items || [];
    frameByName = new Map();
    for (const item of batch.items || []) {
      for (const frame of item.frames || []) {
        frameByName.set(frame.name, {
          ...frame,
          itemBarcode: item.barcode,
          itemCompleted: Boolean(item.completed),
          unassigned: false
        });
      }
    }
    setStatus("ok", "Online");
    offlineNotified = false;

    if (knownFrames === null) {
      const all = allEntries();
      knownFrames = new Set(all.map((entry) => entry.name));
      const recent = all
        .filter((entry) => entry.received && Date.parse(entry.received) >= pageOpenedAt - 2000)
        .sort((a, b) => String(b.received || "").localeCompare(String(a.received || "")));
      if (recent.length && !document.hidden) {
        setTimeout(() => showCapture(recent[0], false), 0);
      }
    }

    renderBoard();
    updateTop();
    updateCapture();
    detectNewFrames(allEntries());
  } catch (error) {
    setStatus("down", "Offline");
    if (!offlineNotified) {
      offlineNotified = true;
      toast("Server offline. Check that the server is running.", true);
    }
  }
}

function scanSubmit(value, options) {
  const barcode = String(value || "").trim();
  if (!barcode) {
    $("scan-input").focus();
    return;
  }
  selectPart(barcode, options || { scroll: true });
}

function clearBurst() {
  clearTimeout(burst.timer);
  burst = { text: "", last: 0, target: null, preValue: "", timer: 0 };
}

function restoreBurstTarget() {
  const target = burst.target;
  if (!target || target === $("scan-input")) return;
  if (target.tagName === "INPUT" || target.tagName === "TEXTAREA") {
    try { target.value = burst.preValue; } catch {}
  }
}

document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
  const target = event.target;
  if (target === $("scan-input")) return;

  if (event.key === "Enter") {
    if (burst.text.length >= 3 && Date.now() - burst.last < 260) {
      event.preventDefault();
      event.stopPropagation();
      const text = burst.text;
      clearBurst();
      closeCapture();
      $("scan-input").value = text;
      scanSubmit(text, { scroll: true });
    }
    return;
  }
  if (event.key.length !== 1) return;

  const now = Date.now();
  if (burst.text && now - burst.last <= 55) {
    event.preventDefault();
    event.stopPropagation();
    burst.text += event.key;
    burst.last = now;
    restoreBurstTarget();
    const input = $("scan-input");
    input.value = burst.text;
    input.focus();
    clearBurst();
    return;
  }

  burst.text = event.key;
  burst.last = now;
  burst.target = target;
  burst.preValue = target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA") ? target.value : "";
  clearTimeout(burst.timer);
  burst.timer = setTimeout(() => { if (Date.now() - burst.last > 280) clearBurst(); }, 320);
}, true);

$("scan-form").addEventListener("submit", (event) => {
  event.preventDefault();
  scanSubmit($("scan-input").value, { scroll: true });
});
$("scan-input").addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    $("scan-input").value = "";
    clearBurst();
  }
});
document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    activeTab = tab.dataset.tab;
    renderBoard();
  });
});
$("sim-snap").addEventListener("click", () => snap(1));
$("sim-burst").addEventListener("click", () => snap(3));
$("cap-close").addEventListener("click", closeCapture);
$("cap-latest").addEventListener("click", () => {
  capturePinned = false;
  const entries = allEntries().sort((a, b) => String(b.received || "").localeCompare(String(a.received || "")));
  if (entries.length) showCapture(entries[0], false);
});

document.addEventListener("keydown", (event) => {
  if (!$("capture").hidden && event.key === "Escape") {
    event.preventDefault();
    closeCapture();
  }
});

$("scan-input").focus();
refresh();
loadSimOptions();
connectEvents();
setInterval(() => { if (!document.hidden && !sseConnected) refresh(); }, 4000);
setInterval(() => { if (!document.hidden) refresh(); }, 15000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

