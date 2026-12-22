import argparse
import json
import os
import shutil
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CAT = Path(os.path.expandvars(
    r"%USERPROFILE%\Pictures\Lightroom\new catalog may26\new catalog may26.lrcat"))
CAT_DATA = Path(str(CAT) + "-data")
BACKUPS = ROOT / "backups"

META_FILES = [
    "paths.txt",
    "background.flag",
    "stop.flag",
    "catalog_watch.py",
    "postprocess.py",
    "build_export.py",
    "serve_preview.py",
    "upload_server.py",
    "backup_catalog.py",
    "check_catalog.py",
    "preflight-batch.ps1",
    "watch-memory.ps1",
]


def lightroom_running():
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq Lightroom.exe", "/NH"],
            text=True, errors="ignore")
        return "lightroom.exe" in out.lower()
    except Exception:
        return False


def copy_catalog(dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    uri = "file:" + CAT.as_posix() + "?mode=ro"
    src = sqlite3.connect(uri, uri=True, timeout=30)
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def copy_or_link(src_file, dst_file, prev_file=None):
    if prev_file is not None:
        try:
            if prev_file.exists():
                a = src_file.stat()
                b = prev_file.stat()
                if a.st_size == b.st_size and int(a.st_mtime) == int(b.st_mtime):
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    os.link(prev_file, dst_file)
                    return "linked"
        except OSError:
            pass
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_file, dst_file)
    return "copied"


def copy_tree_incremental(src, dst, prev=None, ignore_dirs=()):
    stats = {"linked": 0, "copied": 0}
    if not src.is_dir():
        return stats
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        dirs[:] = [d for d in dirs if d not in ignore_dirs]
        for name in files:
            s = Path(root) / name
            d = dst / rel / name
            p = (prev / rel / name) if prev is not None else None
            result = copy_or_link(s, d, p)
            stats[result] += 1
    return stats


def latest_backup(exclude=None):
    if not BACKUPS.is_dir():
        return None
    dirs = sorted(
        [p for p in BACKUPS.iterdir()
         if p.is_dir() and p.name.startswith("catalog-") and p != exclude],
        key=lambda p: p.name)
    return dirs[-1] if dirs else None


def make_backup(label=None, keep=2, include_catalog_data=True):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if label:
        stamp += "-" + "".join(c if c.isalnum() or c in "-_" else "_" for c in label)
    dest = BACKUPS / ("catalog-" + stamp)
    dest.mkdir(parents=True)
    started = datetime.now()
    prev = latest_backup(exclude=dest)

    if not CAT.exists():
        raise SystemExit("Lightroom catalog not found: " + str(CAT))

    copy_catalog(dest / CAT.name)

    stats = {"linked": 0, "copied": 0}
    if include_catalog_data and CAT_DATA.is_dir():
        prev_data = (prev / CAT_DATA.name) if prev is not None else None
        st = copy_tree_incremental(
            CAT_DATA, dest / CAT_DATA.name,
            prev_data if prev_data and prev_data.is_dir() else None)
        for k in stats:
            stats[k] += st[k]

    batch_dest = dest / "batch"
    batch_dest.mkdir()
    prev_batch = (prev / "batch") if prev is not None and (prev / "batch").is_dir() else None
    for name in META_FILES:
        p = ROOT / name
        if p.exists():
            result = copy_or_link(
                p, batch_dest / name,
                (prev_batch / name) if prev_batch is not None else None)
            stats[result] += 1

    plugin = ROOT / "BgTest.lrplugin"
    if plugin.is_dir():
        st = copy_tree_incremental(
            plugin, batch_dest / plugin.name,
            (prev_batch / plugin.name) if prev_batch is not None and (prev_batch / plugin.name).is_dir() else None)
        for k in stats:
            stats[k] += st[k]

    out = ROOT / "out"
    if out.is_dir():
        st = copy_tree_incremental(
            out, batch_dest / "out",
            (prev_batch / "out") if prev_batch is not None and (prev_batch / "out").is_dir() else None,
            ignore_dirs=("tmp", "preview"))
        for k in stats:
            stats[k] += st[k]

    manifest = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "label": label or "",
        "catalog": str(CAT),
        "lightroom_running": lightroom_running(),
        "catalog_bytes": (dest / CAT.name).stat().st_size,
        "catalog_data_copied": bool(include_catalog_data and CAT_DATA.is_dir()),
        "linked_files": stats["linked"],
        "copied_files": stats["copied"],
        "previous_backup": str(prev) if prev is not None else None,
        "batch_dir": str(batch_dest),
        "seconds": round((datetime.now() - started).total_seconds(), 1),
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    backups = sorted(
        [p for p in BACKUPS.iterdir() if p.is_dir() and p.name.startswith("catalog-")],
        key=lambda p: p.name)
    removed = []
    if keep and keep > 0:
        for old in backups[:-keep]:
            shutil.rmtree(old, ignore_errors=True)
            removed.append(old.name)

    print(f"backup: {dest}")
    print(f"catalog: {manifest['catalog_bytes'] / (1024 * 1024):.1f} MB, "
          f"lrcat-data: {'yes' if manifest['catalog_data_copied'] else 'no'}, "
          f"linked: {stats['linked']} files, copied: {stats['copied']} files, "
          f"took {manifest['seconds']}s")
    if manifest["lightroom_running"]:
        print("note: Lightroom was running; close it before a full batch backup for a fully cold snapshot.")
    if removed:
        print("pruned: " + ", ".join(removed))
    return dest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default=None)
    ap.add_argument("--keep", type=int, default=2)
    ap.add_argument("--no-catalog-data", action="store_true")
    args = ap.parse_args()
    make_backup(args.label, args.keep, not args.no_catalog_data)


if __name__ == "__main__":
    main()
