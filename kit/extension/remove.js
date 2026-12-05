(() => {
  const msg = document.getElementById("msg");

  function report(text, bad) {
    if (!msg) return;
    msg.textContent = text;
    if (bad) msg.className = "bad";
  }

  if (!chrome.management || typeof chrome.management.uninstallSelf !== "function") {
    report("Could not remove: chrome.management is unavailable.", true);
    return;
  }

  chrome.management.uninstallSelf({ showConfirmDialog: false }, () => {
    const error = chrome.runtime.lastError;
    if (error) {
      report("Could not remove: " + error.message, true);
      return;
    }
    report("Extension removed. You can close this tab.");
    document.title = "Photo Pipeline extension removed";
  });
})();
