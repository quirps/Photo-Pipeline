(() => {
  const VERSION = "1.0.0";
  if (window.__ppStageBridge === VERSION) return;
  window.__ppStageBridge = VERSION;
  console.log("[PP-stage] relay bridge loaded", location.href);

  function post(payload) {
    window.postMessage(Object.assign({ source: "pp-stage" }, payload), "*");
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window) return;
    const data = event.data;
    if (!data || data.source !== "pp-stage") return;
    if (data.type === "ping") {
      post({ type: "ready" });
      return;
    }
    if (data.type === "context") {
      chrome.runtime.sendMessage(
        { type: "pipeline:stage-context", tabId: data.tabId },
        (response) => {
          const result = response || { ok: false, error: "no response" };
          post(Object.assign(
            { type: "context-result", requestId: data.requestId },
            result
          ));
        }
      );
      return;
    }
    if (data.type === "relay") {
      chrome.runtime.sendMessage(
        { type: "pipeline:stage-relay", barcode: data.barcode, frameIds: data.frameIds, tabId: data.tabId, session: data.session },
        (response) => {
          const result = response || { ok: false, error: "no response" };
          post(Object.assign(
            { type: "relay-result", requestId: data.requestId, barcode: data.barcode },
            result
          ));
        }
      );
      return;
    }
    if (data.type === "push-all") {
      chrome.runtime.sendMessage(
        { type: "pipeline:push-all-staged", tabId: data.tabId, allowBlocked: Boolean(data.allowBlocked) },
        (response) => {
          const result = response || { ok: false, error: "no response" };
          post(Object.assign({ type: "push-all-result", requestId: data.requestId }, result));
        }
      );
    }
  });

  post({ type: "ready" });
})();
