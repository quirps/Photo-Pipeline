// Pure pipeline-extension logic, unit-testable in Node.
//
// These helpers exist because the same mistakes kept reappearing in the
// DOM/chrome-bound code: relay state keyed by a bare frameId (frameIds restart
// at 0001 for every item), "everything I asked for" being marked as relayed
// when only some attached, and stale counts being trusted after a re-render.
// Keeping the decisions here lets kit/extension/tests exercise them directly.
//
// Loaded by the service worker via importScripts("pp-logic.js"); the
// module.exports shim lets Node require() it.
(function (root) {
  "use strict";

  // Frame ids are per-item ("0001"...), so always key pushed/relayed state by
  // barcode + frameId. Accepts a legacy bare frameId too, for old storage.
  function pushedKey(barcode, frameId) {
    return String(barcode || "") + "|" + String(frameId || "");
  }

  function _asSet(ids) {
    if (ids instanceof Set) return ids;
    return new Set(Array.from(ids || []));
  }

  function isPushed(ids, barcode, frameId) {
    const set = _asSet(ids);
    return set.has(pushedKey(barcode, frameId)) || set.has(String(frameId));
  }

  // Drop duplicate images that share identical bytes (same dataUrl) but have
  // different frameIds, so a card never gets the same photo twice.
  function dedupeByDataUrl(images) {
    const seen = new Set();
    const out = [];
    for (const entry of images || []) {
      if (!entry || !entry.dataUrl) continue;
      if (seen.has(entry.dataUrl)) continue;
      seen.add(entry.dataUrl);
      out.push(entry);
    }
    return out;
  }

  // How many new files fit on a card, and what to drop.
  function planAdditions(existingCount, incomingCount, max) {
    const cap = Math.max(0, Number(max) || 0);
    const existing = Math.max(0, Number(existingCount) || 0);
    const incoming = Math.max(0, Number(incomingCount) || 0);
    const available = Math.max(0, cap - existing);
    const toAdd = Math.min(available, incoming);
    return {
      available,
      toAdd,
      skipped: incoming - toAdd,
      full: available <= 0,
    };
  }

  // How many of the requested files actually attached: the model/thumb delta,
  // clamped to what we sent (never negative, never more than requested).
  function attachCount(before, after, requested) {
    const delta = (Number(after) || 0) - (Number(before) || 0);
    return Math.max(0, Math.min(Number(requested) || 0, delta));
  }

  // Map an attachment count back onto the entries that were sent, in order.
  function attachedEntries(requested, attached) {
    const list = Array.from(requested || []);
    const n = Math.max(0, Math.min(list.length, Number(attached) || 0));
    const entries = list.slice(0, n);
    return {
      entries,
      added: entries.length,
      frameIds: entries.map((entry) => entry && entry.frameId).filter(Boolean),
      ok: entries.length > 0,
    };
  }

  // Relayed ids come ONLY from what the page confirms it attached. Never fall
  // back to "everything we asked for"; that marks frames relayed that never
  // landed and hides a partial attach.
  function selectRelayedIds(attachedFrameIds) {
    return Array.from(attachedFrameIds || []).filter(Boolean).map(String);
  }

  // Frames that still need pushing for this barcode: not already pushed (per
  // barcode|frameId) and newer than `sinceMs` when given.
  function wantedFrames(staged, pushedIds, barcode, sinceMs) {
    const since = Number(sinceMs) || 0;
    return (staged || []).filter((image) => {
      if (!image || !image.frameId) return false;
      if (isPushed(pushedIds, barcode, image.frameId)) return false;
      if (since > 0) {
        const ms = Number(image.receivedMs) || 0;
        if (ms && ms < since) return false;
      }
      return true;
    });
  }

  // Seed `known` with already-present parts so the first mutation after a page
  // load does not treat every existing card as "new" (which would overwrite the
  // operator's active barcode).
  function parseNewestParts(currentParts, knownParts) {
    const known = new Set(Array.from(knownParts || []).map((p) => String(p).toLowerCase()));
    const parts = (currentParts || []).map((p) => String(p));
    const fresh = [];
    for (const part of parts) {
      const key = part.toLowerCase();
      if (!known.has(key)) fresh.push(part);
      known.add(key);
    }
    return {
      fresh,
      known: Array.from(known),
      newest: fresh.length ? fresh[fresh.length - 1] : "",
    };
  }

  const PP = {
    pushedKey,
    isPushed,
    dedupeByDataUrl,
    planAdditions,
    attachCount,
    attachedEntries,
    selectRelayedIds,
    wantedFrames,
    parseNewestParts,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = PP;
  }
  root.PP = PP;
})(typeof globalThis !== "undefined" ? globalThis : this);
