# Optional Chrome overlay

Recent Chrome builds no longer honor the `--load-extension` command line flag. The installed batch page has its own retake queue, so this extension is optional.

To load it by hand:

1. Open `chrome://extensions`.
2. Enable Developer mode.
3. Choose Load unpacked and select this folder.
4. Open http://127.0.0.1:8787/.

The panel shows server status, frame count, and retake count. `Ctrl+Shift+Y` toggles it. Remove it from `chrome://extensions`. The uninstall hotkey does not touch extensions you load by hand.
