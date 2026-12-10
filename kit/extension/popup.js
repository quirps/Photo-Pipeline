const $ = (id) => document.getElementById(id);

function send(message) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(message, (response) => {
      if (chrome.runtime.lastError) {
        resolve({ ok: false, error: chrome.runtime.lastError.message });
        return;
      }
      resolve(response || { ok: false, error: "No response from the background worker." });
    });
  });
}

function setMessage(text, tone) {
  const element = $("message");
  element.textContent = text || "";
  element.className = tone || "";
}

async function loadStatus() {
  const response = await send({ type: "pipeline:status" });
  if (!response.ok) {
    setMessage(response.error, "bad");
    return;
  }
  const status = response.status;
  $("active").textContent = status.active || "none";
  $("approved").textContent = String(status.approved || 0);
  $("staged").textContent = String(status.staged || 0) + " staged";
  if (!$("barcode").value) $("barcode").placeholder = status.active ? "Use " + status.active : "Scan an item first";
}

async function refreshCount() {
  const barcode = $("barcode").value.trim();
  if (!barcode) return;
  const response = await send({ type: "pipeline:manifest", barcode });
  if (!response.ok) {
    setMessage(response.error, "bad");
    return;
  }
  $("approved").textContent = String(response.manifest.count || 0);
}

$("fill").addEventListener("click", async () => {
  const button = $("fill");
  button.disabled = true;
  setMessage("Fetching approved images...", "");
  const barcode = $("barcode").value.trim();
  const response = await send({ type: "pipeline:fill", barcode });
  button.disabled = false;
  if (!response.ok) {
    setMessage(response.error, "bad");
    return;
  }
  const result = response.result || {};
  if (!result.ok) {
    setMessage(result.error || "Fill cancelled.", result.cancelled ? "" : "bad");
    return;
  }
  const verb = result.replaced ? "Replaced with" : "Added";
  let text = verb + " " + result.added + " image" + (result.added === 1 ? "" : "s") + ". Now " + result.total + "/7.";
  if (result.dropped) text += " " + result.dropped + " did not fit.";
  text += " Review and submit on the company site.";
  setMessage(text, "ok");
  refreshCount();
});

$("inject").addEventListener("click", async () => {
  const button = $("inject");
  button.disabled = true;
  setMessage("Activating targeting on the active tab...", "");
  const response = await send({ type: "pipeline:inject" });
  button.disabled = false;
  if (!response.ok) {
    setMessage(response.error, "bad");
    return;
  }
  setMessage("Targeting active on this tab. Click a part card.", "ok");
});

$("barcode").addEventListener("change", refreshCount);
$("barcode").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    $("fill").click();
  }
});

$("remove").addEventListener("click", () => {
  if (!chrome.management || typeof chrome.management.uninstallSelf !== "function") {
    setMessage("Could not remove: chrome.management is unavailable.", "bad");
    return;
  }
  const button = $("remove");
  button.disabled = true;
  chrome.management.uninstallSelf({ showConfirmDialog: false }, () => {
    const error = chrome.runtime.lastError;
    if (error) {
      button.disabled = false;
      setMessage("Could not remove: " + error.message, "bad");
      return;
    }
    setMessage("Extension removed. You can close this popup.", "ok");
  });
});

loadStatus().then(refreshCount);
setInterval(loadStatus, 4000);
