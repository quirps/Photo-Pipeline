# Optional Chrome overlay

Recent Chrome builds no longer honor the `--load-extension` command line flag. The installed batch page has its own retake queue, so this extension is optional.

To load it by hand:

1. Open `chrome://extensions`.
2. Enable Developer mode.
3. Choose Load unpacked and select this folder.
4. Open http://127.0.0.1:8787/.

The panel shows server status, frame count, and retake count. `Ctrl+Shift+Y` toggles it. Remove it from `chrome://extensions`. The uninstall hotkey does not touch extensions you load by hand.

## Feedback and slot order

The content scripts also act as a feedback sensor. `notify.js` reads every company
`.ai-agent-row-flag` notification, classifies it (lighting/background/focus/color/framing/
duplicate/label/request/brightness), and posts it to `POST /api/feedback` with the part,
slot, order snapshot, frame/stage id when known, raw text, image hash, and any auto-fix
result. Brightness auto-fixes are logged as a separate `auto-fix` event.

`background.js` tags injected thumbnails with `data-pp-frame-id`, keeps a page map of
image hash → frame id, and posts the current order to `POST /api/items/{barcode}/slots`
after add, remove, edit, or restore. A replacement stays in its old slot; new photos append.
Notifications store the order snapshot at the moment they appear, so later slot shifts cannot
misattribute feedback.

Reload the unpacked extension after updating; it now needs the `storage` permission and is
version `0.6.7`. The local server must be running on `http://127.0.0.1:8787`.
