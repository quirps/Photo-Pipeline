# Phone-relayed staging (home PC washes, main server stores)

The phone is the only device that can reach **both** PCs, so it carries each
photo through the wash:

```
capture app ──(1) raw JPEG──▶ home stage service   (Tailscale 100.67.69.72:8789)
            ◀─(2) cleaned PNG──
            ──(3) cleaned PNG, prestaged=1──▶ main server (LAN 192.168.1.145:8787)
```

The home PC runs the CPU-heavy rembg wash once and returns the cleaned image;
the main server just stores it (no rembg, no git, no customer photos leaving
the machines). The Chrome extension/review still run on the main PC.

## Home PC (100.67.69.72) — via Termius

One-time:

```
cd C:\PhotoPipeline
git pull
venv\Scripts\python -m pip install -r kit\server\requirements.txt
venv\Scripts\python -m pip install -r kit\server\requirements-cleanup.txt
```

If rembg OOMs, add `set BGR_MODEL=u2net` before the command below.

Run the stage service (leave it running):

```
set STAGE_TOKEN=CHANGE-ME-LONG-RANDOM
venv\Scripts\python kit\tools\stage_service.py --host 0.0.0.0 --port 8789 --token %STAGE_TOKEN%
```

Health check from the phone (Tailscale) or any tailnet device:
`http://100.67.69.72:8789/health`

Build the new capture app (adds the stage hop) and serve it to the phone:

```
cd C:\PhotoPipeline\kit\capture-app
.\gradlew.bat assembleDebug
cd app\build\outputs\apk\debug
venv\Scripts\python -m http.server 8790
```

On the phone (same Tailscale), open `http://100.67.69.72:8790/app-debug.apk`
and install it over the old app (same package, versionCode 2).

## Phone — capture app Settings

- **Server URL:** `http://192.168.1.145:8787` (main server, same Wi-Fi)
- **Stage server (home PC):** `http://100.67.69.72:8789`
- **Stage token:** the same `STAGE_TOKEN` set on the home PC
- Save. Each new capture now goes home → cleaned → main server, arriving
  already `done`.

Leave **Stage server** blank to stage on the main PC instead (currently that
just queues, because the main server runs with `PIPELINE_STAGE_EXTERNAL=1`).

## Main PC

- Update + restart so `/upload` accepts `prestaged=1`:
  `kit\deploy\update.ps1` then start `start-server.ps1` (it sets
  `PIPELINE_STAGE_EXTERNAL=1`, which only affects non-relayed uploads).
- Relayed frames arrive `done/pass` with `cleaned.png`, previews, and
  `result.json` in `cleanup/<stageId>/`; review and fill as normal.

## Notes / gotchas

- The stage token must match on both sides; the service returns 401 otherwise.
- `stage_service.py` binds 0.0.0.0 and is reachable at the PC's Tailscale IP.
  If the phone can't connect, check Windows Firewall for port 8789 on the
  Tailscale interface.
- The home PC does not need the repo's data/storage — it just transforms images
  and returns them; nothing is stored there.
- Frames uploaded before setting the stage server (e.g. the queued `NNB5834`
  batch) stay `queued`; delete and re-shoot, or leave them.
