#!/usr/bin/env python3
"""Watch removable disks, copy photos, auto-lighten to an absolute target, keep timestamps."""

import argparse
import ctypes
import json
import os
import shutil
import sys
import time
from ctypes import wintypes as wt
from datetime import datetime, timezone

try:
    import numpy as np
    from PIL import Image
except ImportError:
    sys.stderr.write(
        "Missing dependency. Install Pillow and NumPy first:\n"
        "  pip install -r \"%s\"\n" % os.path.join(os.path.dirname(os.path.abspath(__file__)), "requirements.txt")
    )
    raise SystemExit(1)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULT_CONFIG = {
    "target_luma": 0.97,
    "metric": "p90",
    "mode": "absolute",
    "max_lighten": 0.5,
    "max_darken": 0.3,
    "copy_originals": True,
    "output_format": "same",
    "jpeg_quality": 95,
    "include_ext": [".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"],
    "removable_drive_types": [2],
    "extra_drive_letters": [],
    "source_subdir": "DCIM",
    "process_existing": False,
    "poll_seconds": 4,
    "incoming_dir": "incoming",
    "output_dir": "output",
    "state_file": "state/processed.json",
    "log_dir": "logs",
    "skip_hidden": True,
    "metric_maxdim": 1024,
}

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4
DRIVE_CDROM = 5
DRIVE_RAMDISK = 6
DRIVE_NAMES = {2: "removable", 3: "fixed", 4: "network", 5: "cdrom", 6: "ramdisk"}

SKIP_DIRS = {"system volume information", "$recycle.bin", "recycler", "lost+found"}

_k32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
if _k32 is not None:
    _k32.GetLogicalDriveStringsW.argtypes = [wt.DWORD, wt.LPWSTR]
    _k32.GetLogicalDriveStringsW.restype = wt.DWORD
    _k32.GetDriveTypeW.argtypes = [wt.LPCWSTR]
    _k32.GetDriveTypeW.restype = wt.UINT
    _k32.GetVolumeInformationW.argtypes = [
        wt.LPCWSTR, wt.LPWSTR, wt.DWORD,
        ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD),
        wt.LPWSTR, wt.DWORD,
    ]
    _k32.GetVolumeInformationW.restype = wt.BOOL
    _k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    _k32.CreateFileW.restype = wt.HANDLE
    _k32.SetFileTime.argtypes = [wt.HANDLE, ctypes.POINTER(wt.FILETIME), ctypes.POINTER(wt.FILETIME), ctypes.POINTER(wt.FILETIME)]
    _k32.SetFileTime.restype = wt.BOOL
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _k32.CloseHandle.restype = wt.BOOL

FILE_WRITE_ATTRIBUTES = 0x0100
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3


def load_config(path):
    cfg = dict(DEFAULT_CONFIG)
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8-sig") as fh:
            cfg.update(json.load(fh))
    return cfg


def save_default_config(path):
    if not os.path.isfile(path):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(DEFAULT_CONFIG, fh, indent=2)
            fh.write("\n")


def sanitize(name):
    keep = [c if (c.isalnum() or c in "-_.") else "_" for c in name]
    return ("".join(keep).strip("._") or "volume")[:64]


def resolve(cfg, key):
    p = cfg[key]
    if not os.path.isabs(p):
        p = os.path.join(APP_DIR, p)
    return p


def list_drive_letters():
    if _k32 is None:
        return []
    buf = ctypes.create_unicode_buffer(1024)
    n = _k32.GetLogicalDriveStringsW(len(buf), buf)
    if not n:
        return []
    return [s for s in buf[:n].split("\x00") if s]


def get_drive_type(root):
    if _k32 is None:
        return 0
    return _k32.GetDriveTypeW(root)


def get_volume_info(root):
    if _k32 is None:
        return "", 0
    label = ctypes.create_unicode_buffer(261)
    fsname = ctypes.create_unicode_buffer(261)
    serial = wt.DWORD()
    maxlen = wt.DWORD()
    flags = wt.DWORD()
    ok = _k32.GetVolumeInformationW(root, label, 261, ctypes.byref(serial), ctypes.byref(maxlen),
                                    ctypes.byref(flags), fsname, 261)
    if not ok:
        return "", 0
    return label.value, serial.value


def volume_key_for(root, letter=""):
    label, serial = get_volume_info(root)
    if label or serial:
        return sanitize(f"{label}_{serial:08X}" if serial else label)
    return sanitize(letter.strip(":\\/") or os.path.basename(root.rstrip("\\/")) or "volume")


def _filetime(ns):
    ticks = ns // 100 + 116444736000000000
    return wt.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)


def _set_win_times(path, ctime_ns, atime_ns, mtime_ns):
    if _k32 is None:
        return
    handle = _k32.CreateFileW(path, FILE_WRITE_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE,
                              None, OPEN_EXISTING, 0, None)
    if handle is None or handle == wt.HANDLE(-1).value:
        return
    try:
        fc = _filetime(ctime_ns)
        fa = _filetime(atime_ns)
        fm = _filetime(mtime_ns)
        _k32.SetFileTime(handle, ctypes.byref(fc), ctypes.byref(fa), ctypes.byref(fm))
    finally:
        _k32.CloseHandle(handle)


def apply_timestamps(dst, src_stat):
    try:
        os.utime(dst, ns=(src_stat.st_atime_ns, src_stat.st_mtime_ns))
    except Exception:
        try:
            os.utime(dst, (src_stat.st_atime, src_stat.st_mtime))
        except Exception:
            pass
    try:
        _set_win_times(dst, src_stat.st_ctime_ns, src_stat.st_atime_ns, src_stat.st_mtime_ns)
    except Exception:
        pass


def luma(arr):
    return 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]


def lab_lightness(arr):
    lin = np.where(arr <= 0.04045, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)
    y = lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722
    fy = np.where(y > 0.008856, np.cbrt(y), 7.787 * y + 16.0 / 116.0)
    return 116.0 * fy - 16.0


def saturation(arr):
    mx = arr.max(axis=-1)
    mn = arr.min(axis=-1)
    return (mx - mn) / np.maximum(mx, 1e-6)


def compute_metrics(arr):
    l = luma(arr)
    idx = np.clip((l * 255.0).round().astype(np.int32), 0, 255)
    hist = np.bincount(idx.ravel(), minlength=256)
    mode_v = (float(np.argmax(hist)) + 0.5) / 255.0
    return {
        "mean": float(l.mean()),
        "min": float(l.min()),
        "max": float(l.max()),
        "p50": float(np.percentile(l, 50)),
        "p90": float(np.percentile(l, 90)),
        "p95": float(np.percentile(l, 95)),
        "p99": float(np.percentile(l, 99)),
        "mode": mode_v,
        "lab_l_median": float(np.median(lab_lightness(arr))),
        "sat_mean": float(saturation(arr).mean()),
    }


def thumb_array(rgb, maxdim):
    th = rgb.copy()
    th.thumbnail((maxdim, maxdim), Image.LANCZOS)
    return np.asarray(th, np.float32) / 255.0


def compute_delta(pre, cfg):
    val = float(pre.get(cfg["metric"], pre["p90"]))
    target = float(cfg["target_luma"])
    lift = target - val
    if cfg["mode"] == "lighten":
        lift = max(0.0, lift)
    lift = min(max(lift, -float(cfg["max_darken"])), float(cfg["max_lighten"]))
    return int(round(lift * 255.0)), lift


def clipping_fraction(arr, delta):
    scaled = arr * 255.0 + delta
    return float(np.mean((scaled < 0.0) | (scaled > 255.0)))


def out_extension(src, cfg):
    src_ext = os.path.splitext(src)[1]
    fmt = cfg["output_format"]
    if fmt == "same":
        return src_ext if src_ext else ".jpg"
    return {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}.get(fmt, src_ext or ".jpg")


def pil_format(ext):
    ext = ext.lower()
    return {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
            ".tif": "TIFF", ".tiff": "TIFF", ".bmp": "BMP"}.get(ext, "JPEG")


def flatten_alpha(rgb, alpha):
    bg = Image.new("RGB", rgb.size, (255, 255, 255))
    bg.paste(rgb, mask=alpha)
    return bg


def atomic_save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.replace(tmp, path)


class RunLog:
    def __init__(self, cfg, dry_run):
        self.dir = resolve(cfg, "log_dir")
        os.makedirs(self.dir, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        self.path = os.path.join(self.dir, f"lightness-{stamp}.jsonl")
        self.dry_run = dry_run
        self.records = []

    def write(self, record):
        record["logged_at"] = datetime.now(timezone.utc).isoformat()
        record["dry_run"] = self.dry_run
        self.records.append(record)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def summary(self):
        done = [r for r in self.records if r.get("status") in ("ok", "dry-run")]
        if not done:
            print("No images processed.")
            return
        lifts = [r["lift"] for r in done if r.get("lift") is not None]
        ins = [r["metrics_in"]["p90"] for r in done]
        outs = [r["metrics_out"]["p90"] for r in done]
        clipped = [r.get("clipped_pct", 0.0) for r in done]
        statuses = {}
        for r in self.records:
            statuses[r["status"]] = statuses.get(r["status"], 0) + 1
        print("\n--- summary ---")
        print("statuses:", ", ".join(f"{k}={v}" for k, v in sorted(statuses.items())))
        if lifts:
            print(f"p90 in  median={np.median(ins):.4f}  out median={np.median(outs):.4f}")
            print(f"lift    median={np.median(lifts):+.4f}  range=[{min(lifts):+.3f}, {max(lifts):+.3f}]")
            print(f"clipping>5%: {sum(1 for c in clipped if c > 0.05)}/{len(clipped)}")
        print("log:", self.path)


def process_file(src, rel, vol, cfg, state, log, dry_run, drive_letter):
    base = {"drive": drive_letter, "volume": vol, "relpath": rel.replace(os.sep, "/"), "src": src}
    try:
        st = os.stat(src)
    except OSError as exc:
        log.write({**base, "status": "error", "error": f"stat failed: {exc}"})
        print(f"  ERROR stat {src}: {exc}")
        return "error"

    rec = state.setdefault("volumes", {}).setdefault(vol, {})
    prev = rec.get(base["relpath"])
    if prev and prev.get("size") == st.st_size and prev.get("mtime_ns") == st.st_mtime_ns:
        return "skip"

    try:
        im = Image.open(src)
        icc = im.info.get("icc_profile")
        exif = im.info.get("exif")
        alpha = None
        if im.mode in ("RGBA", "LA"):
            alpha = im.getchannel("A")
        rgb = im.convert("RGB")
    except Exception as exc:
        log.write({**base, "status": "error", "error": f"decode failed: {exc}"})
        print(f"  ERROR decode {src}: {exc}")
        return "error"

    try:
        pre = compute_metrics(thumb_array(rgb, cfg["metric_maxdim"]))
        delta, lift = compute_delta(pre, cfg)

        if dry_run:
            log.write({**base, "status": "dry-run", "lift": round(lift, 5), "delta": delta,
                       "metrics_in": pre, "metrics_out": pre, "clipped_pct": 0.0,
                       "size": st.st_size})
            print(f"  DRY {rel}  p90={pre['p90']:.4f} -> lift={lift:+.4f}")
            return "dry"

        incoming_root = resolve(cfg, "incoming_dir")
        output_root = resolve(cfg, "output_dir")
        incoming_path = os.path.join(incoming_root, vol, rel)
        out_ext = out_extension(src, cfg)
        out_rel = os.path.splitext(rel)[0] + out_ext
        output_path = os.path.join(output_root, vol, out_rel)

        if cfg["copy_originals"]:
            os.makedirs(os.path.dirname(incoming_path), exist_ok=True)
            shutil.copy2(src, incoming_path)
            apply_timestamps(incoming_path, st)

        lut = [min(255, max(0, i + delta)) for i in range(256)]
        out_img = rgb.point(lut * 3)
        if alpha is not None:
            if pil_format(out_ext) == "JPEG":
                out_img = flatten_alpha(out_img, alpha)
            else:
                out_img.putalpha(alpha)

        post = compute_metrics(thumb_array(out_img if out_img.mode == "RGB" else out_img.convert("RGB"),
                                           cfg["metric_maxdim"]))
        clipped = clipping_fraction(thumb_array(rgb, cfg["metric_maxdim"]), delta)

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        fmt = pil_format(out_ext)
        kwargs = {}
        if fmt == "JPEG":
            kwargs.update(quality=int(cfg["jpeg_quality"]), optimize=True)
        if icc:
            kwargs["icc_profile"] = icc
        if exif:
            kwargs["exif"] = exif
        try:
            out_img.save(output_path, fmt, **kwargs)
        except (TypeError, ValueError):
            kwargs.pop("exif", None)
            out_img.save(output_path, fmt, **kwargs)
        apply_timestamps(output_path, st)

        rec[base["relpath"]] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns,
                                "output": out_rel.replace(os.sep, "/")}
        atomic_save_json(resolve(cfg, "state_file"), state)

        log.write({**base, "status": "ok", "lift": round(lift, 5), "delta": delta,
                   "metrics_in": pre, "metrics_out": post, "clipped_pct": round(clipped, 5),
                   "size": st.st_size, "incoming": incoming_path, "output": output_path})
        print(f"  OK  {rel}  p90 {pre['p90']:.4f} -> {post['p90']:.4f}  lift={lift:+.3f}")
        return "ok"
    except Exception as exc:
        log.write({**base, "status": "error", "error": f"process failed: {exc}"})
        print(f"  ERROR {src}: {exc}")
        return "error"


def discover_images(root, cfg):
    exts = {e.lower() for e in cfg["include_ext"]}
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        if cfg.get("skip_hidden", True):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in SKIP_DIRS]
        for name in filenames:
            if cfg.get("skip_hidden", True) and name.startswith("."):
                continue
            if os.path.splitext(name)[1].lower() in exts:
                found.append(os.path.join(dirpath, name))
    found.sort(key=lambda p: p.lower())
    return found


def process_tree(scan_root, vol, cfg, state, log, dry_run, drive_letter=""):
    if not os.path.isdir(scan_root):
        print(f"  skip (not ready): {scan_root}")
        return {}
    try:
        files = discover_images(scan_root, cfg)
    except OSError as exc:
        print(f"  skip (unreadable): {scan_root}: {exc}")
        return {}
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {scan_root} -> '{vol}' ({len(files)} image files)")
    counts = {}
    for path in files:
        rel = os.path.relpath(path, scan_root)
        status = process_file(path, rel, vol, cfg, state, log, dry_run, drive_letter)
        counts[status] = counts.get(status, 0) + 1
    return counts


def scan_root_for(drive_root, cfg):
    sub = cfg.get("source_subdir")
    if sub:
        cand = os.path.join(drive_root, sub)
        if os.path.isdir(cand):
            return cand
    return drive_root


def process_drive(letter, cfg, state, log, dry_run):
    root = letter if letter.endswith("\\") else letter + "\\"
    vol = volume_key_for(root, letter)
    scan = scan_root_for(root, cfg)
    return process_tree(scan, vol, cfg, state, log, dry_run, drive_letter=letter)


def removable_letters(cfg):
    wanted = set(cfg.get("removable_drive_types", [DRIVE_REMOVABLE]))
    extras = {e.strip().upper().rstrip("\\")[:2] for e in cfg.get("extra_drive_letters", [])}
    out = []
    for root in list_drive_letters():
        letter = root.rstrip("\\")
        dtype = get_drive_type(root)
        if dtype in wanted or letter in extras:
            out.append(root)
    return out


def load_state(path):
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            pass
    return {"volumes": {}}


def ready_signature(root):
    letter = root.rstrip("\\")
    if not os.path.isdir(root):
        return None
    label, serial = get_volume_info(root)
    return (letter, serial, label)


def current_ready(cfg):
    ready = {}
    for root in removable_letters(cfg):
        sig = ready_signature(root)
        if sig is not None:
            ready[root] = sig
    return ready


def run_watch(cfg, dry_run):
    state_path = resolve(cfg, "state_file")
    state = load_state(state_path)
    log = RunLog(cfg, dry_run)
    seen = {}
    if cfg.get("process_existing"):
        initial = current_ready(cfg)
        for root, sig in initial.items():
            print(f"[{datetime.now().strftime('%H:%M:%S')}] existing drive: {root}")
            try:
                process_drive(root, cfg, state, log, dry_run)
            except Exception as exc:
                print(f"  ERROR processing {root}: {exc}")
        seen = initial
    else:
        seen = current_ready(cfg)
    print(f"Watching for removable drives every {cfg['poll_seconds']}s "
          f"(target p90={cfg['target_luma']}, mode={cfg['mode']}). Ctrl+C to stop.")
    try:
        while True:
            current = current_ready(cfg)
            for root, sig in current.items():
                if seen.get(root) != sig:
                    print(f"[{datetime.now().strftime('%H:%M:%S')}] plug-in/media detected: {root}")
                    try:
                        process_drive(root, cfg, state, log, dry_run)
                    except Exception as exc:
                        print(f"  ERROR processing {root}: {exc}")
            seen = current
            time.sleep(float(cfg["poll_seconds"]))
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        log.summary()


def run_once(cfg, dry_run, drives=None, sources=None):
    state_path = resolve(cfg, "state_file")
    state = load_state(state_path)
    log = RunLog(cfg, dry_run)

    if sources:
        for src in sources:
            src = os.path.abspath(src)
            vol = volume_key_for(os.path.splitdrive(src)[0] + "\\") if os.path.splitdrive(src)[0] else sanitize(os.path.basename(src))
            process_tree(src, vol, cfg, state, log, dry_run)
    if drives:
        for letter in drives:
            process_drive(letter, cfg, state, log, dry_run)
    if not sources and not drives:
        found = removable_letters(cfg)
        if not found:
            print("No removable drives present. Use --source PATH or --drive X: .")
        for root in found:
            process_drive(root, cfg, state, log, dry_run)
    log.summary()


def list_drives():
    for root in list_drive_letters():
        dtype = get_drive_type(root)
        label, serial = get_volume_info(root)
        print(f"{root}  type={dtype}({DRIVE_NAMES.get(dtype, '?')})  label='{label}'  serial={serial:08X}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Copy + auto-lighten photos from removable disks, preserving timestamps.")
    parser.add_argument("--watch", action="store_true", help="keep running and react to disks being plugged in")
    parser.add_argument("--source", action="append", help="process this folder once (repeatable)")
    parser.add_argument("--drive", action="append", help="process this drive once, e.g. E: (repeatable)")
    parser.add_argument("--dry-run", action="store_true", help="measure and log only; no files written")
    parser.add_argument("--list-drives", action="store_true", help="show detected drives and exit")
    parser.add_argument("--target", type=float, help="absolute target luma for the metric (default 0.97)")
    parser.add_argument("--metric", choices=["p50", "p90", "p95", "mean", "mode"], help="lightness metric")
    parser.add_argument("--only-lighten", action="store_true", help="never darken an already-bright image")
    parser.add_argument("--format", dest="output_format", choices=["same", "jpeg", "png", "webp"])
    parser.add_argument("--quality", type=int, help="JPEG quality for output (default 95)")
    parser.add_argument("--no-copy", action="store_true", help="do not keep a copy of originals")
    parser.add_argument("--config", help="path to config.json")
    args = parser.parse_args(argv)

    cfg_path = os.path.abspath(args.config) if args.config else DEFAULT_CONFIG_PATH
    save_default_config(cfg_path)
    cfg = load_config(cfg_path)

    if args.target is not None:
        cfg["target_luma"] = args.target
    if args.metric:
        cfg["metric"] = args.metric
    if args.only_lighten:
        cfg["mode"] = "lighten"
    if args.output_format:
        cfg["output_format"] = args.output_format
    if args.quality is not None:
        cfg["jpeg_quality"] = args.quality
    if args.no_copy:
        cfg["copy_originals"] = False

    if args.list_drives:
        list_drives()
        return 0

    if args.watch:
        run_watch(cfg, args.dry_run)
    else:
        run_once(cfg, args.dry_run, drives=args.drive, sources=args.source)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
