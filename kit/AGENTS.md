# Photo Pipeline source kit

This folder is the local source/installer kit (v0.3.0). The canonical session map is one level up:

**Read `..\AGENTS.md` first.**

**Push after every commit.** Run `git push origin main` immediately after committing; never leave commits unpushed.

Quick facts:
- Installed app: `%LOCALAPPDATA%\PhotoPipeline`
- Update: run `RUN-UPDATE.cmd` here, or `deploy\update.ps1`
- Do not run the install-root `update.ps1`; use this folder's `deploy\update.ps1`
- `server\` here is source; `..\server\` is the running installed copy
- New in 0.3.0: `server\partmeta.py` (station title/reference cache), `server\static\intake.js` (ordered part board), `fixtures\simulate\` (mock camera frames), `POST /api/simulate`, frame move/completed endpoints
- Dev tests: `tools\test_api.py`, `tools\test_judge.py`; install `tools\requirements-dev.txt` (current Starlette needs `httpx2`, not just `httpx`)
- `models\u2net\u2net.onnx` is the offline rembg model (~176 MB)
- `pipeline-relay.apk` and `server\static\pipeline-relay.apk` are still the **0.2.2** build (SHA-256 `DC4AECDC…CBA045C`); its Java/Gradle source is not in this kit
- The USB `I:\` holds a 2026-11-25 v0.3.0 snapshot (merged here on 2026-11-27); its second partition `J:` is empty

Opencode is at `..\opencode\opencode.exe`; auth/config stay under `%USERPROFILE%`. Never print, copy, or commit API keys.
