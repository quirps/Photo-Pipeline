# Enabling the AI background-removal check on the home PC

The stage service (`kit/tools/stage_service.py`) can ask a **vision model**, just
before washing, whether replacing the background is even safe — and if so, which
regions are product that must be kept. This is the "don't erase the shirt around
the tag" layer, on top of the deterministic paper gate in `stage.py`.

The model call runs on the **home PC** (where the phone sends photos for
staging), so the key must be present there. Prefer **OpenRouter → Gemini 2.5
Lite** (multimodal). DeepSeek is text-only and cannot see the image, so it is
only a weak fallback.

## 1. Find the OpenRouter key on the home PC

The key looks like `sk-or-v1-...`. It may live in another repo or an
"openrouter" folder under one of the main folders. Search for it:

```powershell
# likely key files
Get-ChildItem -Path $env:USERPROFILE, $env:LOCALAPPDATA, "$env:USERPROFILE\Documents", "$env:USERPROFILE\Desktop" `
  -Recurse -File -Include *.json,*.txt,*.env,*.md,*.ps1,*.bat,*.cmd -ErrorAction SilentlyContinue |
  Select-String -Pattern 'sk-or-v1-[A-Za-z0-9_\-]+' -List |
  Select-Object Path, Line

# folders literally named openrouter
Get-ChildItem -Path $env:USERPROFILE, $env:LOCALAPPDATA -Recurse -Directory -Filter '*openrouter*' `
  -ErrorAction SilentlyContinue | Select-Object FullName

# opencode auth (judge.py also reads this automatically)
$auth = "$env:USERPROFILE\.local\share\opencode\auth.json"
if (Test-Path $auth) { Select-String -Path $auth -Pattern 'sk-or-v1-' | Select-Object -First 1 }
```

Do **not** commit the key anywhere.

## 2. Point the stage service at it

Set these in the session before starting the service (or bake them into a local
launcher that is not committed):

```bat
set PIPELINE_OPENROUTER_API_KEY=sk-or-v1-...      REM the key you found
set PIPELINE_STAGE_AI_PROFILE=openrouter
set PIPELINE_OPENROUTER_MODEL=google/gemini-2.5-flash-lite
set STAGE_TOKEN=<same token the phone uses>
```

If the key is already in `%USERPROFILE%\.local\share\opencode\auth.json`,
`PIPELINE_OPENROUTER_API_KEY` can be omitted — `judge.py` reads it via
`_local_key("openrouter")`.

## 3. Verify the profile is ready

```bat
cd C:\PhotoPipeline
git pull
venv\Scripts\python -c "import sys; sys.path.insert(0,'kit/server'); import judge; c=judge.profile_config('openrouter'); print({k:c.get(k) for k in ('name','model','ready','reason')})"
```

Expect `ready: True`. If it says not ready, the key wasn't found (or
`PIPELINE_OPENROUTER_API_KEY` isn't set).

## 4. Run the stage service with the AI check on

```bat
venv\Scripts\python kit\tools\stage_service.py --host 0.0.0.0 --port 8789 --token %STAGE_TOKEN%
```

- `/health` reports `ai: {enabled, profile}`.
- Each `/stage` logs a line like
  `ai=ok remove=True regions=0 reason=...` (or `ai=skipped` if no key).
- `--no-ai` disables the check just for that run; `PIPELINE_STAGE_AI=0` does too.

Behaviour when the AI runs:

- `remove_background=false` (e.g. a tag on a shirt, a colored surface): the
  service skips the wash and returns a gentle `light` pass — the real background
  is kept.
- `remove_background=true`: the wash runs, but any `keep_regions` boxes are
  forced into the product mask so those pixels are copied from the original.
- If the model is unreachable, the deterministic paper gate in `stage.py` still
  protects product (non-paper backdrops are never rebuilt).

## Optional: pass item info to the model

`/stage` also accepts optional form fields `part`, `title`, `condition`,
`description`. They are appended to the prompt so the model "knows the item."
The capture app does not send them yet; the vision check already works from the
image alone. Wiring the item's title/condition from the station is a later step.
