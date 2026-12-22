import argparse
import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CAT = Path(r"C:\Users\SwedeMom\Pictures\Lightroom\new catalog may26\new catalog may26.lrcat")
CAT_DATA = Path(str(CAT) + "-data")
LOG_PATH = ROOT / "out" / "logs" / "catalog_watch.jsonl"
CAP_DIR = ROOT / "out" / "catalog_capture"


def now_iso():
    return datetime.now().isoformat(timespec="milliseconds")


def read_targets():
    stems = []
    p = ROOT / "paths.txt"
    if p.exists():
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                stems.append(Path(line).stem)
    return stems


def snapshot_data_dir():
    snap = {}
    if not CAT_DATA.is_dir():
        return snap
    for p in CAT_DATA.iterdir():
        try:
            st = p.stat()
            snap[p.name] = (st.st_size, int(st.st_mtime * 1000))
        except OSError:
            pass
    return snap


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--interval", type=float, default=0.4)
    args = ap.parse_args()

    CAP_DIR.mkdir(parents=True, exist_ok=True)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    targets = read_targets()
    if not targets:
        raise SystemExit("no target stems in paths.txt")
    last_row = {}
    saved_text_hashes = {}
    data_snap = snapshot_data_dir()
    errs = 0
    deadline = time.time() + args.seconds
    print(f"[catalog-watch] watching {len(targets)} stems for {args.seconds}s", flush=True)

    with LOG_PATH.open("a", encoding="utf-8") as log:
        while time.time() < deadline:
            ts = now_iso()
            # database row snapshots for target stems
            try:
                con = sqlite3.connect(f"file:{CAT}?mode=ro", uri=True, timeout=1)
                cur = con.cursor()
                placeholders = ",".join("?" for _ in targets)
                q = f"""select f.baseName, d.hasAIMasks, d.aiEditStatus, d.aiUpdateRequiredStatus,
                               d.maskTypeStatus, d.pixelMasksComputedOnProxy, d.hasBigData,
                               d.hasDevelopAdjustments, d.hasDevelopAdjustmentsEx, d.hasMasks,
                               d.hasSettings1, d.hasSettings2, length(d.text), d.text
                        from Adobe_images i
                        join AgLibraryFile f on i.rootFile=f.id_local
                        left join Adobe_imageDevelopSettings d on d.image=i.id_local
                        where f.baseName in ({placeholders})"""
                for row in cur.execute(q, targets):
                    stem = row[0]
                    flags = {
                        "hasAIMasks": row[1],
                        "aiEditStatus": row[2],
                        "aiUpdateRequiredStatus": row[3],
                        "maskTypeStatus": row[4],
                        "pixelMasksComputedOnProxy": row[5],
                        "hasBigData": row[6],
                        "hasDevelopAdjustments": row[7],
                        "hasDevelopAdjustmentsEx": row[8],
                        "hasMasks": row[9],
                        "hasSettings1": row[10],
                        "hasSettings2": row[11],
                        "textLen": row[12],
                    }
                    text = row[13] or ""
                    sig = json.dumps(flags, sort_keys=True)
                    has_interesting = (
                        flags["hasAIMasks"] not in (0, None)
                        or flags["hasMasks"] not in (0, None)
                        or flags["pixelMasksComputedOnProxy"] not in (0, None)
                        or "MaskGroupBasedCorrections" in text
                        or "CorrectionMasks" in text
                    )
                    if last_row.get(stem) != sig or has_interesting:
                        entry = {"ts": ts, "stem": stem, "flags": flags,
                                 "interesting": has_interesting}
                        log.write(json.dumps(entry) + "\n")
                        log.flush()
                        last_row[stem] = sig
                    if has_interesting and text:
                        h = hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:12]
                        if saved_text_hashes.get(stem) != h:
                            saved_text_hashes[stem] = h
                            dst = CAP_DIR / f"{stem}_{h}.txt"
                            dst.write_text(text, encoding="utf-8", errors="ignore")
                con.close()
            except Exception as exc:  # noqa: BLE001
                errs += 1
                if errs <= 5:
                    log.write(json.dumps({"ts": ts, "watch_error": str(exc)}) + "\n")
                    log.flush()

            # sidecar file changes
            snap = snapshot_data_dir()
            for name, meta in snap.items():
                if name not in data_snap:
                    log.write(json.dumps({"ts": ts, "data_new": name, "size": meta[0], "mtime_ms": meta[1]}) + "\n")
                elif data_snap[name] != meta:
                    log.write(json.dumps({"ts": ts, "data_modified": name, "size": meta[0], "mtime_ms": meta[1]}) + "\n")
            for name in data_snap:
                if name not in snap:
                    log.write(json.dumps({"ts": ts, "data_removed": name}) + "\n")
            data_snap = snap
            log.flush()
            time.sleep(args.interval)
    print(f"[catalog-watch] done errs={errs}", flush=True)


if __name__ == "__main__":
    main()
