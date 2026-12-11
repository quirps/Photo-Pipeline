"use strict";

const el = (id) => document.getElementById(id);

const state = {
  info: null,
  job: null,
  items: [],
  filter: "all",
  source: null,
  pollTimer: null,
  recentTimer: null,
  viewer: null,
};

/* ---------------------------------------------------------------- utils */

async function api(path, options = {}) {
  const opts = { ...options };
  if (opts.body && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
    opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  }
  const response = await fetch(path, opts);
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!response.ok) {
    const detail = data && data.detail ? data.detail : typeof data === "string" ? data : "";
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return data;
}

const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

function isMobile() {
  return window.matchMedia("(max-width: 620px)").matches;
}

function focusWork() {
  if (!isMobile()) return;
  const target = document.querySelector(".work");
  if (target) target.scrollIntoView({ block: "start", behavior: "auto" });
}

function fmtEta(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return "";
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))}s left`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  return `${minutes}m ${rest}s left`;
}

function levelOf(item) {
  if (!item) return "ok";
  if (item.status === "running") return "running";
  if (item.status === "error" || item.error) return "error";
  const level = item.assessment && item.assessment.level;
  if (level) return level;
  return item.status === "warn" ? "warn" : "ok";
}

function firstAlert(item) {
  if (item.error) return item.error;
  const alerts = (item.assessment && item.assessment.alerts) || [];
  return alerts.length ? alerts[0].message : "";
}

function bgSummary(item) {
  const codes = new Set(((item.assessment && item.assessment.alerts) || []).map((a) => a.code));
  if (codes.has("background_leftover")) return "leftover";
  if (codes.has("background_uneven") || codes.has("background_range") || codes.has("seam")) return "uneven";
  return "even";
}

function artifact(item, name) {
  const url = item.artifacts && item.artifacts[name];
  return url ? `${url}?rev=${item.rev || 0}` : "";
}

/* -------------------------------------------------------------- batches */

async function loadInfo() {
  try {
    state.info = await api("/api/info");
    const rembg = state.info.rembg ? "rembg is installed" : "rembg is not installed, so GrabCut is the fallback";
    const model = state.info.model ? ` Mask model: ${state.info.model}.` : "";
    el("env-note").textContent = `Backend ready. ${rembg}.${model} Version ${state.info.version}.`;
    if (state.info.defaults && state.info.defaults.backend) {
      el("backend").value = state.info.defaults.backend;
    }
  } catch (error) {
    el("env-note").textContent = `Server check failed: ${error.message}`;
  }
}

function restoreForm() {
  const savedInput = localStorage.getItem("bgremover.input");
  const savedMasks = localStorage.getItem("bgremover.masks");
  if (savedInput) el("input").value = savedInput;
  if (savedMasks) el("masks").value = savedMasks;
  for (const id of ["input", "out", "masks"]) {
    const node = el(id);
    node.title = node.value;
    node.addEventListener("input", () => {
      node.title = node.value;
    });
  }
}

async function startBatch(event) {
  event.preventDefault();
  el("form-error").hidden = true;
  const payload = {
    input: el("input").value.trim(),
    out: el("out").value.trim() || null,
    masks: el("masks").value.trim() || null,
    backend: el("backend").value,
    format: el("format").value,
    order: el("order").value,
    layout: el("layout").value,
    limit: Number(el("limit").value) || 0,
    feather: Number(el("feather").value) || 1.5,
  };
  if (!payload.input) {
    showFormError("Enter the folder that holds the photos.");
    return;
  }
  el("start").disabled = true;
  el("start").textContent = "Starting";
  try {
    const job = await api("/api/jobs", { method: "POST", body: payload });
    localStorage.setItem("bgremover.input", payload.input);
    localStorage.setItem("bgremover.masks", payload.masks || "");
    state.items = [];
    state.filter = "all";
    state.job = job;
    showWork();
    renderProgress();
    renderTable();
    watch(job.id);
    focusWork();
    loadRecent();
  } catch (error) {
    showFormError(error.message);
  } finally {
    el("start").disabled = false;
    el("start").textContent = "Start batch";
  }
}

function showFormError(message) {
  const box = el("form-error");
  box.textContent = message;
  box.hidden = false;
}

async function pickFolder(id) {
  const node = el(id);
  const button = document.querySelector(`[data-pick="${id}"]`);
  if (!node || !button) return;
  button.disabled = true;
  button.textContent = "Opening";
  el("form-error").hidden = true;
  try {
    const result = await api("/api/pick-folder", {
      method: "POST",
      body: {
        initial: node.value.trim() || null,
        title: id === "masks" ? "Choose the masks folder" : "Choose the images folder",
      },
    });
    if (result.ok && result.path) {
      node.value = result.path;
      node.title = node.value;
      node.dispatchEvent(new Event("input"));
    }
  } catch (error) {
    showFormError(`Folder browser: ${error.message}`);
  } finally {
    button.disabled = false;
    button.textContent = "Browse";
  }
}

function watch(jobId) {
  stopWatching();
  const source = new EventSource(`/api/jobs/${jobId}/events`);
  state.source = source;
  source.onmessage = (event) => {
    let data;
    try {
      data = JSON.parse(event.data);
    } catch {
      return;
    }
    handleEvent(data);
  };
  source.addEventListener("final", (event) => {
    try {
      state.job = JSON.parse(event.data);
    } catch {
      /* ignore */
    }
    source.close();
    state.source = null;
    finalize(jobId);
  });
  source.onerror = () => {
    source.close();
    state.source = null;
    startPolling(jobId);
  };
}

function stopWatching() {
  if (state.source) {
    state.source.close();
    state.source = null;
  }
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function startPolling(jobId) {
  if (state.pollTimer) return;
  state.pollTimer = setInterval(async () => {
    try {
      const job = await api(`/api/jobs/${jobId}`);
      state.job = job;
      const data = await api(`/api/jobs/${jobId}/items`);
      state.items = data.items || [];
      renderProgress();
      renderTable();
      if (job.state === "done" || job.state === "error" || job.state === "cancelled") {
        finalize(jobId);
      }
    } catch {
      /* retry next tick */
    }
  }, 1000);
}

function handleEvent(event) {
  const kind = event.type;
  if (kind === "start") {
    state.job = {
      ...(state.job || {}),
      id: event.job_id,
      state: "running",
      total: event.total,
      current: 0,
      input: event.input,
      out: event.out,
      counts: state.job?.counts || { ok: 0, warn: 0, error: 0 },
    };
    renderProgress();
    renderTable();
  } else if (kind === "item_start") {
    state.job = {
      ...(state.job || {}),
      state: "running",
      current: Math.max(0, (event.index || 1) - 1),
      total: event.total,
      current_name: event.item ? event.item.name : null,
    };
    renderProgress();
  } else if (kind === "item_done") {
    state.job = {
      ...(state.job || {}),
      state: "running",
      current: event.index,
      total: event.total,
      counts: event.counts,
      eta: event.eta,
      elapsed: event.elapsed,
      current_name: event.item ? event.item.name : null,
    };
    if (event.item) upsertItem(event.item);
    renderProgress();
    renderTable();
  } else if (kind === "item_updated") {
    if (event.item) {
      upsertItem(event.item);
      if (state.viewer && state.viewer.item && state.viewer.item.id === event.item.id) {
        state.viewer.item = event.item;
        renderInspector();
      }
    }
  } else if (kind === "done") {
    state.job = {
      ...(state.job || {}),
      state: event.summary.cancelled ? "cancelled" : "done",
      current: event.summary.total,
      total: event.summary.total,
      elapsed: event.summary.elapsed_seconds,
      eta: 0,
    };
    renderProgress();
    renderTable();
    loadRecent();
  } else if (kind === "error") {
    state.job = { ...(state.job || {}), state: "error", error: event.message };
    renderProgress();
  }
}

async function finalize(jobId) {
  stopWatching();
  try {
    const job = await api(`/api/jobs/${jobId}`);
    state.job = job;
    const data = await api(`/api/jobs/${jobId}/items`);
    state.items = data.items || [];
  } catch {
    /* keep what we have */
  }
  renderProgress();
  renderTable();
  loadRecent();
}

function upsertItem(item) {
  const index = state.items.findIndex((candidate) => candidate.id === item.id);
  if (index >= 0) state.items[index] = item;
  else state.items.push(item);
  state.items.sort((a, b) => a.order - b.order);
}

async function loadRecent() {
  try {
    const data = await api("/api/jobs");
    const list = el("recent-list");
    list.innerHTML = "";
    const jobs = data.jobs || [];
    if (!jobs.length) {
      const empty = document.createElement("li");
      empty.className = "r-empty";
      empty.textContent = "No batches yet.";
      list.appendChild(empty);
      return;
    }
    for (const job of jobs.slice(0, 12)) {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.addEventListener("click", () => openJob(job.id));
      const name = document.createElement("span");
      name.className = "r-name";
      name.textContent = basename(job.input);
      name.title = job.input || "";
      const meta = document.createElement("span");
      meta.className = "r-meta";
      meta.textContent = `${job.current || 0}/${job.total || 0} · ${job.state} · ${shortDate(job.created)}`;
      button.append(name, meta);
      li.appendChild(button);
      list.appendChild(li);
    }
  } catch {
    /* ignore */
  }
}

function shortDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function basename(value) {
  if (!value) return "";
  const parts = value.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || value;
}

async function openJob(jobId) {
  try {
    stopWatching();
    const job = await api(`/api/jobs/${jobId}`);
    const data = await api(`/api/jobs/${jobId}/items`);
    state.job = job;
    state.items = data.items || [];
    showWork();
    renderProgress();
    renderTable();
    focusWork();
    if (job.state === "running" || job.state === "queued") watch(jobId);
  } catch (error) {
    showFormError(error.message);
  }
}

/* ------------------------------------------------------------- rendering */

function showWork() {
  el("empty").classList.add("hidden");
}

function renderProgress() {
  const job = state.job;
  if (!job) return;
  el("progress").classList.remove("hidden");
  const total = job.total || 0;
  const current = job.current || 0;
  const done = job.state === "done" || job.state === "cancelled" || job.state === "error";
  const percent = total ? (done ? 100 : Math.round((current / total) * 100)) : 0;

  el("bar-fill").style.width = `${percent}%`;
  el("bar").setAttribute("aria-valuenow", String(percent));

  let label = "Removing backgrounds";
  if (job.state === "queued") label = "Queued";
  if (job.state === "done") label = "Batch finished";
  if (job.state === "cancelled") label = "Batch cancelled";
  if (job.state === "error") label = "Batch failed";
  el("progress-label").textContent = label;
  el("progress-count").textContent = total ? `${current} of ${total}` : "";

  el("progress-current").textContent = job.current_name
    ? job.current_name
    : done
    ? job.out
    : "";
  el("progress-eta").textContent =
    job.state === "running" && job.eta ? fmtEta(job.eta) : done ? `${job.elapsed || 0}s total` : "";

  const counts = job.counts || { ok: 0, warn: 0, error: 0 };
  el("count-ok").textContent = counts.ok || 0;
  el("count-warn").textContent = counts.warn || 0;
  el("count-error").textContent = counts.error || 0;

  const running = job.state === "running" || job.state === "queued";
  el("cancel").classList.toggle("hidden", !running);

  const status = el("status");
  if (job.state === "running") {
    status.textContent = `Running ${current} of ${total}`;
  } else if (job.state === "queued") {
    status.textContent = "Starting";
  } else if (job.state === "done") {
    status.textContent = `Finished: ${counts.ok} clean, ${counts.warn} to check, ${counts.error} failed`;
  } else if (job.state === "cancelled") {
    status.textContent = "Cancelled";
  } else if (job.state === "error") {
    status.textContent = `Failed: ${job.error || "unknown error"}`;
  } else {
    status.textContent = "Idle";
  }

  const link = el("manifest-link");
  if (done) {
    link.classList.remove("hidden");
    link.href = `/api/jobs/${job.id}/manifest`;
  } else {
    link.classList.add("hidden");
  }
}

function visibleItems() {
  if (state.filter === "problems") {
    return state.items.filter((item) => ["warn", "error"].includes(levelOf(item)));
  }
  if (state.filter === "ok") {
    return state.items.filter((item) => levelOf(item) === "ok");
  }
  return state.items;
}

function renderTable() {
  const items = state.items;
  const problems = items.filter((item) => ["warn", "error"].includes(levelOf(item)));
  const clean = items.filter((item) => levelOf(item) === "ok");
  el("f-all").textContent = items.length;
  el("f-problems").textContent = problems.length;
  el("f-ok").textContent = clean.length;

  document.querySelectorAll(".filters .chip").forEach((chip) => {
    chip.classList.toggle("selected", chip.dataset.filter === state.filter);
  });

  const alerts = el("alerts");
  if (items.length) {
    alerts.classList.remove("hidden");
    alerts.classList.toggle("all-clear", problems.length === 0 && state.job && state.job.state !== "running");
    el("alerts-title").textContent = problems.length ? `Needs a look: ${problems.length}` : "All clean";
    const list = el("alert-list");
    list.innerHTML = "";
    if (!problems.length) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent =
        state.job && state.job.state === "running"
          ? "No problems so far."
          : "No alerts. Still spot-check the hard edges before you ship.";
      list.appendChild(li);
    }
    for (const item of problems.slice(0, 8)) {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.addEventListener("click", () => openViewer(item.id));
      const sev = document.createElement("span");
      sev.className = `sev ${levelOf(item)}`;
      sev.textContent = levelOf(item);
      const name = document.createElement("span");
      name.className = "a-name";
      name.textContent = item.name;
      const msg = document.createElement("span");
      msg.className = "a-msg";
      msg.textContent = firstAlert(item);
      const wrap = document.createElement("span");
      wrap.append(name, document.createTextNode(" "), msg);
      button.append(sev, wrap);
      li.appendChild(button);
      list.appendChild(li);
    }
    if (problems.length > 8) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = `And ${problems.length - 8} more in the table.`;
      list.appendChild(li);
    }
  } else {
    alerts.classList.add("hidden");
  }

  const rows = visibleItems();
  const wrap = el("table-wrap");
  const body = el("items");
  body.innerHTML = "";
  if (!rows.length) {
    wrap.classList.add("hidden");
    if (items.length) {
      el("empty").classList.remove("hidden");
      el("empty").querySelector("h3").textContent = "No items match this filter";
      el("empty").querySelector("p").textContent = "Switch the filter to see the rest of the batch.";
    }
    return;
  }
  el("empty").classList.add("hidden");
  wrap.classList.remove("hidden");

  for (const item of rows) {
    const level = levelOf(item);
    const tr = document.createElement("tr");

    const order = document.createElement("td");
    order.className = "order";
    order.textContent = String(item.order).padStart(2, "0");

    const file = document.createElement("td");
    const fileCell = document.createElement("button");
    fileCell.type = "button";
    fileCell.className = "file-cell file-button";
    fileCell.setAttribute("aria-label", `Open ${item.name}`);
    fileCell.addEventListener("click", () => openViewer(item.id));
    const thumb = document.createElement("img");
    thumb.alt = "";
    thumb.loading = "lazy";
    const thumbSrc = artifact(item, "stage-preview.jpg") || artifact(item, "original-preview.jpg");
    if (thumbSrc) {
      thumb.src = thumbSrc;
      thumb.addEventListener("error", () => {
        thumb.style.display = "none";
      });
    } else {
      thumb.style.display = "none";
    }
    const fileText = document.createElement("div");
    fileText.className = "file-text";
    const name = document.createElement("div");
    name.className = "file-name";
    name.textContent = item.name;
    const sub = document.createElement("div");
    sub.className = "file-sub";
    sub.textContent = item.error ? item.error : item.output_name || item.source_rel || "";
    fileText.append(name, sub);
    const cta = document.createElement("span");
    cta.className = "file-cta";
    cta.setAttribute("aria-hidden", "true");
    cta.textContent = "Open";
    fileCell.append(thumb, fileText, cta);
    file.appendChild(fileCell);

    const result = document.createElement("td");
    const pill = document.createElement("span");
    pill.className = `pill ${level}`;
    pill.textContent =
      level === "ok" ? "Clean" : level === "warn" ? "Check" : level === "error" ? "Failed" : "Running";
    result.appendChild(pill);
    if (item.accepted) {
      const mark = document.createElement("span");
      mark.className = "muted";
      mark.style.marginLeft = "6px";
      mark.style.fontSize = "0.76rem";
      mark.textContent = "reviewed";
      result.appendChild(mark);
    }

    const lasso = document.createElement("td");
    const metrics = item.metrics || {};
    const score = document.createElement("span");
    score.className = "score";
    score.textContent = metrics.lasso_diff_score !== undefined ? metrics.lasso_diff_score : "-";
    const levelTag = document.createElement("small");
    levelTag.textContent = metrics.lasso_diff_level ? ` · ${metrics.lasso_diff_level}` : "";
    score.appendChild(levelTag);
    lasso.appendChild(score);

    const background = document.createElement("td");
    background.className = "bg-cell";
    background.textContent = bgSummary(item);

    const action = document.createElement("td");
    action.className = "row-open";
    const open = document.createElement("button");
    open.type = "button";
    open.className = "ghost small";
    open.textContent = "Open";
    open.addEventListener("click", () => openViewer(item.id));
    action.appendChild(open);

    tr.append(order, file, result, lasso, background, action);
    body.appendChild(tr);
  }
}

function renderInspector() {
  const viewer = state.viewer;
  if (!viewer || !viewer.item) return;
  const item = viewer.item;
  const metrics = item.metrics || {};
  const level = levelOf(item);

  el("viewer-title").textContent = item.name;
  const sub = [
    `Order ${item.order}`,
    item.source_rel || null,
    item.mask_source ? `mask ${item.mask_source}` : null,
    item.accepted ? "marked clean" : null,
  ]
    .filter(Boolean)
    .join(" · ");
  el("viewer-sub").textContent = sub;
  el("full-link").href = artifact(item, "stage.png") || "#";

  const risk = el("risk");
  risk.className = `risk ${level}`;
  const titles = { ok: "Looks clean", warn: "Check this one", error: "Likely problem" };
  const summaries = {
    ok: "No alerts from the automatic checks. Confirm the product edge by eye.",
    warn: "The automatic checks flagged something. Use the scrubber or zoom in.",
    error: "The automatic checks found a likely removal mistake. Fix it before accepting.",
  };
  risk.innerHTML = "";
  const strong = document.createElement("strong");
  strong.textContent = titles[level] || titles.warn;
  const note = document.createElement("p");
  note.textContent = item.error || (level === "ok" ? summaries.ok : firstAlert(item) || summaries[level]);
  risk.append(strong, note);

  const lasso = el("m-lasso");
  lasso.textContent = metrics.lasso_diff_score !== undefined ? `${metrics.lasso_diff_score}` : "-";
  lasso.className = metrics.lasso_diff_level === "high" || metrics.lasso_diff_level === "medium" ? "error" : metrics.lasso_diff_level === "low" ? "warn" : "ok";
  const lassoSmall = document.createElement("small");
  lassoSmall.textContent = metrics.lasso_diff_level ? ` · ${metrics.lasso_diff_level}` : "";
  lasso.appendChild(lassoSmall);

  const product = el("m-product");
  product.textContent = metrics.product_delta_max !== undefined ? `max ${metrics.product_delta_max}` : "-";
  product.className = metrics.product_delta_max > 3 ? "error" : "ok";

  const bg = el("m-bg");
  bg.textContent = metrics.background_local_std !== undefined ? `${metrics.background_local_std}` : "-";
  bg.className = bgSummary(item) === "even" ? "ok" : bgSummary(item) === "uneven" ? "warn" : "error";

  const seam = el("m-seam");
  seam.textContent = metrics.seam_delta !== undefined ? `${metrics.seam_delta}` : "-";
  seam.className = metrics.seam_delta > 5 ? "warn" : "ok";

  const cov = el("m-cov");
  cov.textContent = metrics.product_coverage !== undefined ? `${Math.round(metrics.product_coverage * 1000) / 10}%` : "-";

  el("m-mask").textContent = item.mask_source || "-";

  const alertList = el("alert-detail");
  alertList.innerHTML = "";
  const alerts = (item.assessment && item.assessment.alerts) || [];
  if (!alerts.length) {
    const li = document.createElement("li");
    li.className = "muted";
    li.textContent = "No alerts.";
    alertList.appendChild(li);
  }
  for (const alert of alerts) {
    const li = document.createElement("li");
    const sev = document.createElement("span");
    sev.className = `sev ${alert.severity}`;
    sev.textContent = alert.severity;
    const p = document.createElement("p");
    p.textContent = alert.message;
    li.append(sev, p);
    alertList.appendChild(li);
  }

  el("raw-metrics").textContent = JSON.stringify(
    { metrics, hard_gate: item.hard_gate, edits: item.edits, lasso_info: item.lasso_info },
    null,
    2
  );

  el("apply").disabled = !viewer.dirty || viewer.applying;
  el("undo").disabled = !viewer.history.length;
  el("clear").disabled = !viewer.history.length;
  el("reset").disabled = !viewer.history.length;
  el("accept").textContent = item.accepted ? "Unmark clean" : "Mark clean";

  const idx = state.items.findIndex((candidate) => candidate.id === item.id);
  el("pager-label").textContent = idx >= 0 ? `${idx + 1} / ${state.items.length}` : "";
  el("prev").disabled = idx <= 0;
  el("next").disabled = idx < 0 || idx >= state.items.length - 1;

  if (!viewer.dirty && !viewer.applying) {
    el("edit-status").textContent = viewer.statusNote || "In sync with the automatic result.";
  }
}

/* ---------------------------------------------------------------- viewer */

function openViewer(itemId) {
  const item = state.items.find((candidate) => candidate.id === itemId);
  if (!item) return;
  const edits = item.edits || { strokes: [], regions: [] };
  const strokes = [...(edits.strokes || [])];
  const regions = [...(edits.regions || [])];
  const history = [
    ...strokes.map((value) => ({ kind: "stroke", value })),
    ...regions.map((value) => ({ kind: "region", value })),
  ];
  state.viewer = {
    id: item.id,
    jobId: state.job ? state.job.id : null,
    item,
    view: "result",
    tool: "look",
    brush: Number(el("brush").value) || 26,
    strokes,
    regions,
    history,
    overlayStrokes: [],
    overlayRegions: [],
    draft: null,
    drawing: false,
    dirty: false,
    applying: false,
    wipe: 50,
    statusNote: "",
  };
  const dialog = el("viewer");
  if (typeof dialog.showModal === "function" && !dialog.open) dialog.showModal();
  el("wipe").value = "50";
  el("stage").style.setProperty("--wipe", "50%");
  renderInspector();
  updateStage();
  renderTools();
}

function closeViewer() {
  const dialog = el("viewer");
  if (dialog.open) dialog.close();
  state.viewer = null;
}

function currentItem() {
  if (!state.viewer) return null;
  const fresh = state.items.find((item) => item.id === state.viewer.id);
  if (fresh) state.viewer.item = fresh;
  return state.viewer.item;
}

function updateStage() {
  const viewer = state.viewer;
  if (!viewer) return;
  const item = currentItem();
  const base = el("img-base");
  const orig = el("img-orig");
  const overlay = el("img-overlay");
  const stage = el("stage");
  const hint = el("stage-hint");

  stage.className = "stage-canvas";
  stage.classList.add(`view-${viewer.view}`);
  if (viewer.tool === "look") stage.classList.add("tool-look");
  stage.classList.toggle("wiping", viewer.view === "wipe");

  const stagePreview = artifact(item, "stage-preview.jpg") || artifact(item, "original-preview.jpg");
  const originalPreview = artifact(item, "original-preview.jpg");

  overlay.classList.add("hidden");
  orig.classList.add("hidden");

  if (viewer.view === "diff") {
    if (artifact(item, "diff-preview.jpg")) base.src = artifact(item, "diff-preview.jpg");
    else base.removeAttribute("src");
    hint.textContent = "Red is changed. Confirm nothing inside the product outline moved.";
  } else if (viewer.view === "masks") {
    if (artifact(item, "masks-preview.jpg")) base.src = artifact(item, "masks-preview.jpg");
    else base.removeAttribute("src");
    hint.textContent = "Product in orange, removed area in blue.";
  } else if (viewer.view === "outline") {
    if (stagePreview) base.src = stagePreview;
    else base.removeAttribute("src");
    overlay.src = artifact(item, "outline.png");
    overlay.classList.remove("hidden");
    hint.textContent = "Green line is the protected outline. Red marks changed pixels inside it.";
  } else if (viewer.view === "wipe") {
    if (stagePreview) base.src = stagePreview;
    else base.removeAttribute("src");
    if (originalPreview) orig.src = originalPreview;
    else orig.removeAttribute("src");
    orig.classList.remove("hidden");
    hint.textContent = "Drag across the image to compare the original with the result.";
  } else {
    if (stagePreview) base.src = stagePreview;
    else base.removeAttribute("src");
    hint.textContent = "Result uses the matched paper background.";
  }

  el("wipe-handle").classList.toggle("hidden", viewer.view !== "wipe");
  applyWipe(viewer.wipe);
  base.onload = () => {
    resizeCanvas();
    drawCanvas();
  };
  if (base.complete) {
    resizeCanvas();
    drawCanvas();
  }
  drawCanvas();
}

function toolHint(tool) {
  if (tool === "remove") return "Paint over leftover background. The diff lasso will warn if you cut into the product.";
  if (tool === "protect") return "Paint to put product pixels back where the mask ate them.";
  if (tool === "lasso") return "Draw a loop around a tough patch. The engine re-segments only inside it.";
  return "Look mode does not change the image.";
}

function renderTools() {
  const viewer = state.viewer;
  if (!viewer) return;
  document.querySelectorAll(".tool").forEach((button) => {
    const on = button.dataset.tool === viewer.tool;
    button.classList.toggle("selected", on);
    button.setAttribute("aria-pressed", String(on));
  });
  document.querySelectorAll(".seg").forEach((button) => {
    const on = button.dataset.view === viewer.view;
    button.classList.toggle("selected", on);
    button.setAttribute("aria-selected", String(on));
  });
  el("tool-hint").textContent = toolHint(viewer.tool);
  el("brush-out").textContent = String(viewer.brush);
}

function setView(view) {
  if (!state.viewer) return;
  state.viewer.view = view;
  updateStage();
  renderTools();
}

/* Drive the wipe reveal from JS as well as the CSS var so it works even if the
   custom property fails to inherit, and so the divider + base clip stay in
   lockstep with the range input and stage drag. */
function applyWipe(value) {
  const pct = `${clamp(Number(value), 0, 100)}%`;
  if (state.viewer) state.viewer.wipe = parseFloat(pct);
  el("wipe").value = parseFloat(pct);
  el("stage").style.setProperty("--wipe", pct);
  const base = el("img-base");
  if (!base) return;
  const wiping = state.viewer && state.viewer.view === "wipe";
  base.style.clipPath = wiping ? `inset(0 0 0 ${pct})` : "";
  base.style.webkitClipPath = wiping ? `inset(0 0 0 ${pct})` : "";
}

function setTool(tool) {
  if (!state.viewer) return;
  state.viewer.tool = tool;
  if (state.viewer.view !== "result" && tool !== "look") {
    state.viewer.view = "result";
    updateStage();
  }
  renderTools();
  const stage = el("stage");
  stage.classList.toggle("tool-look", tool === "look");
}

/* --------------------------------------------------------------- drawing */

function stageRect() {
  return el("img-base").getBoundingClientRect();
}

function resizeCanvas() {
  const canvas = el("paint");
  const rect = stageRect();
  const dpr = window.devicePixelRatio || 1;
  if (rect.width < 2 || rect.height < 2) return;
  canvas.width = Math.round(rect.width * dpr);
  canvas.height = Math.round(rect.height * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

function drawStroke(ctx, stroke, rect) {
  if (!stroke || !stroke.points || !stroke.points.length) return;
  const min = Math.min(rect.width, rect.height);
  const radius = clamp(stroke.radius || 0.02, 0.001, 0.5) * min;
  ctx.save();
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.lineWidth = Math.max(2, radius * 2);
  ctx.strokeStyle = stroke.mode === "protect" ? "rgba(44, 110, 196, 0.3)" : "rgba(196, 66, 38, 0.34)";
  ctx.fillStyle = ctx.strokeStyle;
  ctx.beginPath();
  stroke.points.forEach((point, index) => {
    const x = point[0] * rect.width;
    const y = point[1] * rect.height;
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
  for (const point of stroke.points) {
    ctx.beginPath();
    ctx.arc(point[0] * rect.width, point[1] * rect.height, radius, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.restore();
}

function drawRegion(ctx, region, rect, draft) {
  const points = region.points || region;
  if (!points || points.length < 2) return;
  ctx.save();
  ctx.setLineDash([6, 4]);
  ctx.lineWidth = draft ? 2.5 : 2;
  ctx.strokeStyle = "rgba(176, 77, 24, 0.95)";
  ctx.fillStyle = "rgba(176, 77, 24, 0.12)";
  ctx.beginPath();
  points.forEach((point, index) => {
    const x = point[0] * rect.width;
    const y = point[1] * rect.height;
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  if (points.length >= 3) {
    ctx.closePath();
    ctx.fill();
  }
  ctx.stroke();
  ctx.restore();
}

function drawCanvas() {
  const viewer = state.viewer;
  if (!viewer) return;
  const canvas = el("paint");
  const rect = stageRect();
  const ctx = canvas.getContext("2d");
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const dpr = window.devicePixelRatio || 1;
  if (rect.width < 2 || rect.height < 2) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  for (const stroke of viewer.overlayStrokes) drawStroke(ctx, stroke, rect);
  for (const region of viewer.overlayRegions) drawRegion(ctx, region, rect, false);
  if (viewer.draft && viewer.draft.kind === "stroke") drawStroke(ctx, viewer.draft.stroke, rect);
  if (viewer.draft && viewer.draft.kind === "region") drawRegion(ctx, viewer.draft.points, rect, true);
}

function toNorm(event) {
  const rect = stageRect();
  return [
    clamp((event.clientX - rect.left) / rect.width, 0, 1),
    clamp((event.clientY - rect.top) / rect.height, 0, 1),
  ];
}

function brushRadiusNorm() {
  const rect = stageRect();
  const min = Math.max(1, Math.min(rect.width, rect.height));
  return clamp((state.viewer.brush || 26) / min, 0.001, 0.5);
}

function onPointerDown(event) {
  const viewer = state.viewer;
  if (!viewer || viewer.view !== "result" || viewer.tool === "look") return;
  if (event.button !== undefined && event.button !== 0) return;
  event.preventDefault();
  el("paint").setPointerCapture(event.pointerId);
  viewer.drawing = true;
  const point = toNorm(event);
  if (viewer.tool === "lasso") {
    viewer.draft = { kind: "region", points: [point] };
  } else {
    viewer.draft = {
      kind: "stroke",
      stroke: { mode: viewer.tool, radius: brushRadiusNorm(), points: [point] },
    };
  }
  drawCanvas();
}

function onPointerMove(event) {
  const viewer = state.viewer;
  if (!viewer || !viewer.drawing || !viewer.draft) return;
  event.preventDefault();
  const point = toNorm(event);
  if (viewer.draft.kind === "region") {
    const last = viewer.draft.points[viewer.draft.points.length - 1];
    if (Math.hypot(point[0] - last[0], point[1] - last[1]) > 0.004) viewer.draft.points.push(point);
  } else {
    const points = viewer.draft.stroke.points;
    const last = points[points.length - 1];
    if (Math.hypot(point[0] - last[0], point[1] - last[1]) > 0.003) points.push(point);
  }
  drawCanvas();
}

function onPointerUp(event) {
  const viewer = state.viewer;
  if (!viewer || !viewer.drawing) return;
  viewer.drawing = false;
  const draft = viewer.draft;
  viewer.draft = null;
  if (!draft) return;
  if (draft.kind === "region") {
    if (draft.points.length >= 3) {
      const region = { points: draft.points };
      viewer.regions.push(region);
      viewer.overlayRegions.push(region);
      viewer.history.push({ kind: "region", value: region });
      markDirty();
    }
  } else {
    const stroke = draft.stroke;
    if (stroke.points.length) {
      viewer.strokes.push(stroke);
      viewer.overlayStrokes.push(stroke);
      viewer.history.push({ kind: "stroke", value: stroke });
      markDirty();
    }
  }
  drawCanvas();
}

function markDirty() {
  const viewer = state.viewer;
  if (!viewer) return;
  viewer.dirty = true;
  viewer.statusNote = "";
  el("apply").disabled = false;
  el("apply").classList.add("primary");
  el("edit-status").textContent = "Edits ready. Apply to rebuild the image.";
  el("undo").disabled = !viewer.history.length;
  el("clear").disabled = !viewer.history.length;
  el("reset").disabled = !viewer.history.length;
}

async function applyEdits() {
  const viewer = state.viewer;
  if (!viewer || viewer.applying) return;
  viewer.applying = true;
  el("apply").disabled = true;
  el("edit-status").textContent = "Applying. Smart lasso regions take longer while the model runs.";
  try {
    const item = await api(`/api/jobs/${viewer.jobId}/items/${viewer.id}/edit`, {
      method: "POST",
      body: { strokes: viewer.strokes, regions: viewer.regions },
    });
    const edits = item.edits || { strokes: [], regions: [] };
    viewer.strokes = [...(edits.strokes || [])];
    viewer.regions = [...(edits.regions || [])];
    viewer.overlayStrokes = [];
    viewer.overlayRegions = [];
    viewer.history = [
      ...viewer.strokes.map((value) => ({ kind: "stroke", value })),
      ...viewer.regions.map((value) => ({ kind: "region", value })),
    ];
    viewer.dirty = false;
    viewer.item = item;
    upsertItem(item);
    viewer.statusNote = `Applied. Diff lasso ${item.metrics?.lasso_diff_score ?? "-"} (${item.metrics?.lasso_diff_level || "none"}).`;
    renderInspector();
    renderTable();
    updateStage();
    el("edit-status").textContent = viewer.statusNote;
  } catch (error) {
    el("edit-status").textContent = `Could not apply: ${error.message}`;
    el("apply").disabled = false;
  } finally {
    viewer.applying = false;
    if (viewer) el("apply").disabled = !viewer.dirty;
  }
}

async function resetEdits() {
  const viewer = state.viewer;
  if (!viewer) return;
  el("edit-status").textContent = "Resetting to the automatic mask.";
  try {
    const item = await api(`/api/jobs/${viewer.jobId}/items/${viewer.id}/reset`, { method: "POST" });
    viewer.strokes = [];
    viewer.regions = [];
    viewer.overlayStrokes = [];
    viewer.overlayRegions = [];
    viewer.history = [];
    viewer.dirty = false;
    viewer.item = item;
    upsertItem(item);
    viewer.statusNote = "Reset to the automatic result.";
    renderInspector();
    renderTable();
    updateStage();
    el("edit-status").textContent = viewer.statusNote;
  } catch (error) {
    el("edit-status").textContent = `Reset failed: ${error.message}`;
  }
}

async function undoEdit() {
  const viewer = state.viewer;
  if (!viewer || !viewer.history.length) return;
  const last = viewer.history.pop();
  if (last.kind === "stroke") {
    const index = viewer.strokes.indexOf(last.value);
    if (index >= 0) viewer.strokes.splice(index, 1);
    const overlay = viewer.overlayStrokes.indexOf(last.value);
    if (overlay >= 0) viewer.overlayStrokes.splice(overlay, 1);
  } else {
    const index = viewer.regions.indexOf(last.value);
    if (index >= 0) viewer.regions.splice(index, 1);
    const overlay = viewer.overlayRegions.indexOf(last.value);
    if (overlay >= 0) viewer.overlayRegions.splice(overlay, 1);
  }
  viewer.dirty = true;
  drawCanvas();
  await applyEdits();
}

async function toggleAccept() {
  const viewer = state.viewer;
  if (!viewer) return;
  const next = !viewer.item.accepted;
  try {
    const item = await api(`/api/jobs/${viewer.jobId}/items/${viewer.id}/accept`, {
      method: "POST",
      body: { accepted: next },
    });
    viewer.item = item;
    upsertItem(item);
    renderInspector();
    renderTable();
    el("edit-status").textContent = next ? "Marked clean." : "Marked as not reviewed.";
  } catch (error) {
    el("edit-status").textContent = `Could not update: ${error.message}`;
  }
}

function navigate(delta) {
  if (!state.viewer) return;
  const idx = state.items.findIndex((item) => item.id === state.viewer.id);
  const next = idx + delta;
  if (next < 0 || next >= state.items.length) return;
  openViewer(state.items[next].id);
}

/* ---------------------------------------------------------------- events */

function bind() {
  el("batch-form").addEventListener("submit", startBatch);
  document.querySelectorAll("[data-pick]").forEach((button) => {
    button.addEventListener("click", () => pickFolder(button.dataset.pick));
  });
  document.querySelectorAll(".filters .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      state.filter = chip.dataset.filter;
      renderTable();
    });
  });
  el("cancel").addEventListener("click", async () => {
    if (!state.job) return;
    try {
      state.job = await api(`/api/jobs/${state.job.id}/cancel`, { method: "POST" });
      renderProgress();
    } catch (error) {
      el("status").textContent = `Cancel failed: ${error.message}`;
    }
  });
  el("recent-refresh").addEventListener("click", loadRecent);
  el("theme-toggle").addEventListener("click", () => {
    const current = document.documentElement.dataset.theme || "auto";
    const next = current === "auto" ? "light" : current === "light" ? "dark" : "auto";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("bgremover.theme", next);
    el("theme-toggle").textContent = next === "auto" ? "Theme" : next === "light" ? "Light" : "Dark";
  });

  el("viewer-close").addEventListener("click", closeViewer);
  el("viewer").addEventListener("close", () => {
    state.viewer = null;
  });
  el("viewer").addEventListener("click", (event) => {
    if (event.target === el("viewer")) closeViewer();
  });
  document.querySelectorAll(".seg").forEach((button) => {
    button.addEventListener("click", () => setView(button.dataset.view));
  });
  document.querySelectorAll(".tool").forEach((button) => {
    button.addEventListener("click", () => setTool(button.dataset.tool));
  });
  el("paint").addEventListener("pointerdown", onPointerDown);
  el("paint").addEventListener("pointermove", onPointerMove);
  el("paint").addEventListener("pointerup", onPointerUp);
  el("paint").addEventListener("pointercancel", onPointerUp);
  el("brush").addEventListener("input", () => {
    if (!state.viewer) return;
    state.viewer.brush = Number(el("brush").value);
    el("brush-out").textContent = String(state.viewer.brush);
    drawCanvas();
  });
  el("apply").addEventListener("click", applyEdits);
  el("reset").addEventListener("click", resetEdits);
  el("clear").addEventListener("click", resetEdits);
  el("undo").addEventListener("click", undoEdit);
  el("accept").addEventListener("click", toggleAccept);
  el("prev").addEventListener("click", () => navigate(-1));
  el("next").addEventListener("click", () => navigate(1));
  el("wipe").addEventListener("input", () => {
    if (!state.viewer) return;
    applyWipe(el("wipe").value);
  });

  el("stage").addEventListener("pointerdown", (event) => {
    if (!state.viewer || state.viewer.view !== "wipe") return;
    if (event.target === el("wipe")) return;
    const rect = stageRect();
    const update = (clientX) => {
      applyWipe(((clientX - rect.left) / rect.width) * 100);
    };
    update(event.clientX);
    const move = (moveEvent) => update(moveEvent.clientX);
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  });

  window.addEventListener("resize", () => {
    if (state.viewer) {
      resizeCanvas();
      drawCanvas();
    }
  });

  document.addEventListener("keydown", (event) => {
    const open = el("viewer").open;
    if (!open) return;
    if (event.key === "Escape") {
      closeViewer();
      return;
    }
    const target = event.target;
    if (target && ["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName)) return;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      navigate(-1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      navigate(1);
    } else if (["1", "2", "3", "4"].includes(event.key)) {
      const tools = ["look", "remove", "protect", "lasso"];
      setTool(tools[Number(event.key) - 1]);
    } else if (event.key === "b") {
      setView(state.viewer && state.viewer.view === "wipe" ? "result" : "wipe");
    } else if (event.key === "u") {
      undoEdit();
    } else if (event.key === "[") {
      adjustBrush(-6);
    } else if (event.key === "]") {
      adjustBrush(6);
    }
  });

  const savedTheme = localStorage.getItem("bgremover.theme");
  if (savedTheme) {
    document.documentElement.dataset.theme = savedTheme;
    el("theme-toggle").textContent = savedTheme === "auto" ? "Theme" : savedTheme === "light" ? "Light" : "Dark";
  }
}

function adjustBrush(delta) {
  const input = el("brush");
  const next = clamp(Number(input.value) + delta, Number(input.min), Number(input.max));
  input.value = String(next);
  input.dispatchEvent(new Event("input"));
}

async function boot() {
  bind();
  restoreForm();
  await loadInfo();
  await loadRecent();
  const params = new URLSearchParams(window.location.search);
  const deepJob = params.get("job");
  if (deepJob) {
    await openJob(deepJob);
    const deepItem = params.get("item");
    if (deepItem) openViewer(deepItem);
  }
  state.recentTimer = setInterval(() => {
    if (document.visibilityState === "visible") loadRecent();
  }, 8000);
}

boot();
