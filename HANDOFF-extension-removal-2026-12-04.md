# Handoff — extension add/remove automation + external cleanup (2026-12-04)

Status: **stopped on request** because automated Chrome open/close was disruptive.
Do **not** run any automated Chrome launch/close while the user is working.

Saved at: 2026-12-04 15:59 local
Project root: `C:\Users\SwedeMom\AppData\Local\PhotoPipeline`

---

## TL;DR

- **Server 9–5 scheduling is working.** `PhotoPipeline-Start` (09:00, repeats every 30 min until 17:00) and `PhotoPipeline-Stop` (17:00) exist. Servers are live on 8787/8788 right now.
- **The extension is still installed** (`maeiemmcdcedfojnhmijogijckbfhpgf`, installed from `...\PhotoPipeline\extension`). It will NOT disappear overnight yet.
- The broken `PhotoPipeline-ExtensionRemove` scheduled task was **deleted** so it cannot pop/close Chrome at 17:00. `server-hours.ps1 -Action schedule` no longer recreates it.
- A clean removal mechanism exists but is **not yet proven on the real profile**: `chrome-extension.ps1` plus the extension's own `remove.html` / `remove.js` (self-uninstall via `chrome.management.uninstallSelf`).
- **Do not commit blindly:** another agent is editing the repo concurrently. See “Git state” below.

---

## What the user asked for

1. Make add/remove of the unpacked Chrome extension programmatic.
2. Remove project traces outside the main folder (Explorer Home recents, startup entries, etc.).
3. Stop servers overnight; run 09:00–17:00.
4. Push to remote.

(1) is the unfinished part. Manual add/remove is acceptable to the user. The key want:
**after closing/logging off, the extension should be gone the next time Chrome opens.**

---

## What works

### Chrome extension add/status
`chrome-extension.ps1` (root):

```powershell
.\chrome-extension.ps1 -Action status
.\chrome-extension.ps1 -Action add -Force
```

- `status` reads the Default profile's `Secure Preferences` (no Chrome disruption).
- `add` uses CDP `Extensions.loadUnpacked` (Chrome 158 no longer honors `--load-extension`).
- Add/Remove close Chrome, do the work, then relaunch Chrome (unless `-LeaveClosed` / `-NoRestart`).
- Add was validated with a temp profile. `status` verified on the real profile.
- Default path: `.\extension` (installed). Use `-ExtensionPath .\kit\extension` for the kit copy.

### Server hours
`server-hours.ps1` (root):

```powershell
.\server-hours.ps1 -Action status
.\server-hours.ps1 -Action start
.\server-hours.ps1 -Action stop
.\server-hours.ps1 -Action schedule      # Start/Stop only
.\server-hours.ps1 -Action unschedule
```

- Starts main FastAPI (8787) and HTTPS capture proxy (8788) with the venv Python.
- Stop kills uvicorn/capture plus the old `start-server.ps1` / `start-capture-https.ps1` wrappers.
- Verified stop → start end-to-end. Live now.

### External cleanup (done)
Moved to `backups\external-cleanup-20261204-153924\`:
- Startup: `PhotoPipeline-server.vbs`, `PhotoPipeline-capture-https.vbs`, `PhotoPipeline-hotkey.vbs`
- Desktop: `Batch Imaging.lnk`
- 15 project recent items (`PhotoPipeline.lnk`, `server.lnk`, lightness `IMG_*.lnk`, …)
- `%USERPROFILE%\.rembg` (168 MB u2net cache)

Also:
- `HKCU\...\Explorer`: `ShowRecent=0`, `ShowFrequent=0`, `Advanced\Start_TrackDocs=0`
- Stopped the hotkey watcher process.
- No project certs found. No project Start Menu shortcuts. No project firewall rule found.

Revert recents later:
```powershell
Set-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer ShowRecent 1
Set-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer ShowFrequent 1
Set-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced' Start_TrackDocs 1
```

Still outside the folder on purpose:
- Chrome's unpacked-extension registration (that is what `chrome-extension.ps1` manages).
- opencode config/auth under `%USERPROFILE%` (needed to run the agent).
- Scheduled tasks `PhotoPipeline-Start` / `PhotoPipeline-Stop` (required for 9–5).

---

## Extension removal — what was tried and what failed

### 1. CDP `Extensions.loadUnpacked` / `uninstall`
- `loadUnpacked` works (validated temp + used by `add`).
- **`uninstall` does not work for the auto-loaded unpacked extension.** `Extensions.getExtensions` does not list it in a debug-launched Chrome (headless or windowed), and `uninstall` by id returns:
  `Uninstall failed. Reason: could not find extension.`
- Therefore `chrome-extension.ps1 -Action remove` is currently **broken**. Do not trust it.

### 2. Headless Chrome on the real profile
- Headless did not expose CDP reliably with the real profile and did not load the unpacked extension.
- Not a viable removal path.

### 3. Chrome policy (`ExtensionSettings` → `installation_mode: removed`)
- Correct Chrome mechanism, but writing `HKCU\Software\Policies\Google\Chrome\ExtensionSettings\...` returns **Access denied** (needs elevation/admin).
- Not used.

### 4. Rename the installed `extension` folder
- Tested: renaming while Chrome is closed, launching Chrome, then restoring.
- Chrome keeps the `Secure Preferences` entry (no error/removal), so this only hides the extension while the folder is absent. It comes back when the folder returns.
- Also Chrome may keep files open while running, so it needs Chrome closed.
- Not chosen.

### 5. Editing `Secure Preferences` directly
- Risk: Chrome MACs protected prefs (`protection.macs.extensions.settings`). A bad edit can cause Chrome to discard protected settings (potentially all extension settings).
- Not attempted. A backup exists at `%LOCALAPPDATA%\Temp\opencode\SecurePreferences.before-folder-test` (temp, may be cleaned).

### 6. Self-uninstall page — **validated in a temp profile, not yet on the real profile**
Files added:
- `kit\extension\remove.html`
- `kit\extension\remove.js`
- copies currently also in the installed `extension\remove.html` / `remove.js`

`remove.js` calls:
```js
chrome.management.uninstallSelf({ showConfirmDialog: false }, ...)
```

Validated in a temp profile via CDP:
1. `Extensions.loadUnpacked` the kit extension.
2. `Target.createTarget` → `chrome-extension://<id>/remove.html`.
3. After ~5 s, `Extensions.getExtensions` returned empty → self-uninstall worked **without** the `management` permission.

Real-profile attempt:
- Launched Chrome (closed first) with `chrome-extension://maeiemmcdcedfojnhmijogijckbfhpgf/remove.html`, waited, closed Chrome.
- `status` still reported installed → the command-line `chrome-extension://` navigation did **not** trigger removal. Possible reasons:
  - Chrome may not open a `chrome-extension://` URL passed on the command line / forwarded to an existing instance.
  - The page may not have loaded (first attempt predated copying `remove.html` into the installed folder; the second attempt still failed).
- **Next test should be manual with the user watching:** paste the URL into Chrome's address bar and check the page text/console. No automation needed.

---

## Critical guardrails

- **Do not schedule anything that launches or closes Chrome.** The user cannot work while browsers open/close. The `PhotoPipeline-ExtensionRemove` task was deleted for this reason.
- If automation is revisited, prefer one of:
  - Trigger self-uninstall **only in an already-running Chrome** (open a tab, never launch a new browser), at a time the user chooses; or
  - Manual removal via `chrome://extensions` → Remove; or
  - Enterprise policy (requires admin) with `installation_mode: removed`.
- Do not edit `Secure Preferences` or force device policy without explicit approval.
- Another opencode/agent process is editing the repo concurrently. Verify file state before committing.

---

## Git state (important)

- Last pushed commit: `22955ad` — “Session-scoped staging, richer capture/stage pipeline, extension and server tooling”.
- Working tree is **dirty** and includes concurrent edits by another agent.
- Uncommitted (as of this handoff):
  - Modified: `AGENTS.md`, `chrome-extension.ps1`, `glass-notes.md`, `handoff.md`,
    `kit/server/app.py`, `kit/server/batch.py`, `kit/server/stage.py`,
    `kit/server/static/stage.html`, `server-hours.ps1`
  - New: `handoff-android-camera.md`, `kit/extension/remove.html`, `kit/extension/remove.js`
- Do **not** `git add -A` / commit until the concurrent editor is done and the diff is reviewed.
- `remove.html` / `remove.js` are not committed or pushed.

---

## Files of interest

- `chrome-extension.ps1` — add/status (works); remove (CDP, broken); `-LeaveClosed`, `-Headless` flags added.
- `server-hours.ps1` — 9–5 start/stop + `schedule`/`unschedule`; no longer registers extension removal.
- `kit\extension\remove.html`, `kit\extension\remove.js` — self-uninstall page.
- `extension\remove.html`, `extension\remove.js` — installed copies (ignored by git).
- `HANDOFF-extension-removal-2026-12-04.md` — this file.

---

## Recommended next steps (when safe)

1. **Manual check (no automation):** in Chrome, open
   `chrome-extension://maeiemmcdcedfojnhmijogijckbfhpgf/remove.html`
   and confirm the page says “Extension removed”. If it does, removal is proven and can be done manually anytime.
2. If that works and automation is still wanted, change `chrome-extension.ps1 -Action remove` to open that URL **only in an existing Chrome** (no launch if Chrome is closed, no forced close), or run it manually at logoff.
3. If it does not work, fall back to `chrome://extensions` → Photo Pipeline Filler → Remove (manual is acceptable per the user).
4. To re-add later: `chrome-extension.ps1 -Action add -Force` (loads `.\extension` and relaunches Chrome), or `chrome://extensions` → Load unpacked.
5. Revisit policy-based removal only if admin/elevation is available and the “managed” indicator is acceptable.
