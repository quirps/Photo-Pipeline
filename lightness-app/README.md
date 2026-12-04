# Lightness Dump

Watches for removable disks. When one is plugged in it:

1. Copies the photos off the disk into `incoming\<volume>\...` (originals, timestamp-preserved).
2. Auto-lightens each one to an **absolute** brightness target.
3. Writes the lightened copies into `output\<volume>\...` with the **original timestamps**.
4. Logs a per-image record (before/after metrics, lift applied) to `logs\lightness-YYYYMMDD.jsonl`.

This is standalone (only needs Pillow + NumPy) so it can be copied to other PCs later.

## What "lightness" means here

Reverse-engineered from `C:\Users\SwedeMom\Documents\LightnessTest` (Unlightened.JPG -> Lightened.png):

- The edit is a **global additive lift**: `out = clip(in_sRGB + c)`, same offset on R/G/B.
  Additive fit MAE ≈ 0.008 vs multiplicative ≈ 0.029; saturated pixels confirm a common per-channel offset.
- Measured offset `c ≈ 0.11`, which is exactly "raise the black/output level" (a curves lift / exposure+blacks).
- Effect on the white background (dominant tone): median luma **0.857 -> 0.971**, p99 **0.881 -> 0.990**.

So an absolute target on the measured **p90 luma** reproduces the example:
`lift = target − p90`, applied to every channel, clipped to [0,1].

## Requirements

- Windows (drive detection uses `kernel32`).
- Python 3.9+ with `pillow` and `numpy`:
  `pip install -r requirements.txt`
- On this machine the PhotoPipeline venv already has them; `run-lightness.cmd` prefers it automatically.

## Usage

```
run-lightness.cmd --list-drives          # show drives / types / labels / serials
run-lightness.cmd --watch                # background: react to plug-in (the main mode)
run-lightness.cmd                        # one-shot: process removable drives already present
run-lightness.cmd --drive E:             # one-shot: process a specific drive
run-lightness.cmd --source "D:\DCIM"     # one-shot: process any folder
run-lightness.cmd --source "..." --dry-run   # measure + log only, write nothing
```

Measure the example before/after without writing:

```
run-lightness.cmd --source "C:\Users\SwedeMom\Documents\LightnessTest" --dry-run
```

## How a disk is processed

- Source root = `<drive>\DCIM` if it exists, else the drive root (`source_subdir`).
- Files matching `include_ext` are discovered recursively.
- Volume id = label + serial (from `GetVolumeInformationW`), e.g. `EOS_DIGITAL_1A2B3C4D`.
- A file is skipped if the same `volume + relpath` was already processed with the same size + mtime,
  so re-plugging a disk only copies/lightens new/changed photos.

## Timestamps

- Originals are copied with `shutil.copy2` (mtime/atime kept).
- Outputs get `os.utime` (atime/mtime in ns) plus Windows `SetFileTime` for **creation time**,
  so created / modified / accessed all match the source.

## Output and logs

- `incoming\<volume>\<relpath>` – untouched originals.
- `output\<volume>\<relpath>` – lightened copies (same format by default; JPEG stays JPEG, EXIF/ICC kept).
- `logs\lightness-YYYYMMDD.jsonl` – one JSON object per image with:
  `metrics_in`, `metrics_out`, `lift`, `delta`, `clipped_pct`, `status`, paths.
- A console summary prints median p90 before/after, median lift, and how many images clip >5%.

## Configuration (`config.json`)

| Key | Default | Meaning |
|---|---|---|
| `target_luma` | `0.97` | Absolute target for the chosen metric (sRGB luma 0..1). |
| `metric` | `p90` | Bright-background measure used to drive the lift (`p50`,`p90`,`p95`,`mean`,`mode`). |
| `mode` | `absolute` | `absolute` = hit target both ways; `lighten` = only raise. |
| `max_lighten` / `max_darken` | `0.5` / `0.3` | Clamp on the signed lift. |
| `copy_originals` | `true` | Keep a timestamp-preserved copy in `incoming`. |
| `output_format` | `same` | `same`,`jpeg`,`png`,`webp`. |
| `jpeg_quality` | `95` | JPEG re-encode quality. |
| `include_ext` | see file | Which extensions count as photos (RAW not included). |
| `removable_drive_types` | `[2]` | Windows drive types to treat as removable (2=removable). |
| `extra_drive_letters` | `[]` | Force-process specific letters even if type is fixed (USB SSDs). |
| `source_subdir` | `DCIM` | Subfolder to scan if present; else whole drive. |
| `process_existing` | `false` | In `--watch`, process disks already plugged in at launch. |
| `poll_seconds` | `4` | Watcher poll interval. |
| `incoming_dir` / `output_dir` / `state_file` / `log_dir` | relative | Resolved against the app folder. Absolute paths allowed. |
| `metric_maxdim` | `1024` | Downscale max dimension for metric sampling (fast). |

CLI flags override config: `--target`, `--metric`, `--only-lighten`, `--format`, `--quality`, `--no-copy`.

## Run on startup (optional)

`watch-startup.vbs` launches `run-lightness.cmd --watch` hidden. To auto-start at login:

1. Press `Win+R`, enter `shell:startup`.
2. Put a shortcut to `watch-startup.vbs` in that folder.

The app does not install anything into startup by itself.

## Notes

- Absolute mode will also slightly darken an image that is already brighter than the target. Use
  `--only-lighten` (config `mode: "lighten"`) if you want to ever only brighten.
- A large lift can clip bright specular highlights; the log's `clipped_pct` reports it per image.
- RAW (CR2/CR3/NEF/...) is not decoded; convert to JPEG first or add a raw plugin.
