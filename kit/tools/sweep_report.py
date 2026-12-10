#!/usr/bin/env python3
"""Audit the live pipeline for bad states. Read-only. No rembg.

I4 (cleaned matches its raw) is checked with the authoritative
``result.json`` ``product_delta_max`` when present. We only escalate a
whole-image dHash when the cleaned preview matches a DIFFERENT frame's raw
far better than its own (the actual wrong-image signature). A wash that
rebuilds the background legitimately changes the whole-image dHash, so a raw
dHash distance > 20 alone is NOT a problem.
"""
import collections
import json
import os
import urllib.request

import cv2

BASE = os.environ.get("PIPELINE_SERVER_URL", "http://127.0.0.1:8787")
ROOT = os.environ.get("PIPELINE_ROOT", ".")
STORAGE = os.path.join(ROOT, "storage")
CLEANUP = os.path.join(ROOT, "cleanup")
WRONG_IMAGE_MATCH = 8  # dHash <= this means "same image"


def get(path):
    return json.load(urllib.request.urlopen(BASE + path, timeout=15))


def dhash(path):
    img = cv2.imread(path)
    if img is None:
        return None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, (9, 8))
    diff = gray[:, 1:] > gray[:, :-1]
    return "".join("1" if b else "0" for b in diff.flatten())


def hamming(a, b):
    return sum(c1 != c2 for c1, c2 in zip(a, b)) if a and b else 99


def main():
    items = get("/api/items")["items"]
    referenced = set()
    problems = []
    frames = []  # (barcode, frameId, name, stageId, status)
    for it in items:
        bc = it["barcode"]
        list_frames = it.get("frames", [])
        if len(list_frames) > 7:
            problems.append((bc, "-", f"over capacity: {len(list_frames)}/7 cannot relay"))
        for f in list_frames:
            stage = f.get("stage") or {}
            sid = str(stage.get("id") or "")
            if sid:
                referenced.add(sid)
            status = stage.get("status")
            if status in ("queued", "running"):
                problems.append((bc, f["frameId"], f"stuck stage {status}"))
            directory = os.path.join(CLEANUP, sid)
            if status == "done":
                for art in ("cleaned.png", "cleaned-preview.jpg", "result.json"):
                    if not os.path.isfile(os.path.join(directory, art)):
                        problems.append((bc, f["frameId"], f"missing artifact {art}"))
            frames.append((bc, f["frameId"], f.get("name") or "", sid, status))

    # I4: derive identity from result.json product_delta when available.
    underived = []
    raws, cleans = {}, {}
    for bc, fid, name, sid, status in frames:
        key = (bc, fid)
        raw = os.path.join(STORAGE, name)
        preview = os.path.join(CLEANUP, sid, "cleaned-preview.jpg")
        result = os.path.join(CLEANUP, sid, "result.json")
        product_delta = None
        if os.path.isfile(result):
            try:
                metrics = (json.load(open(result, encoding="utf-8")).get("metrics") or {})
                product_delta = metrics.get("product_delta_max")
            except (OSError, ValueError):
                product_delta = None
        if os.path.isfile(raw) and os.path.isfile(preview):
            raws[key] = dhash(raw)
            cleans[key] = dhash(preview)
        if status == "done" and product_delta is not None and int(product_delta) > 3:
            problems.append((bc, fid, f"product altered product_delta_max={product_delta}"))
        if status == "done" and product_delta is None and key in raws and key in cleans:
            underived.append((bc, fid))

    # Wrong-image signature: a cleaned preview that matches another frame's raw
    # much better than its own (only meaningful when identity was not measured).
    for bc, fid in underived:
        key = (bc, fid)
        own = hamming(cleans[key], raws[key])
        best_other = min(
            (hamming(cleans[key], other), other_key)
            for other_key, other in raws.items()
            if other_key != key
        ) if len(raws) > 1 else (99, None)
        if best_other[0] <= WRONG_IMAGE_MATCH and own > best_other[0]:
            problems.append(
                (bc, fid, f"cleaned matches another frame better (own={own}, other={best_other[0]})")
            )

    # Shared stage id (I1).
    shared = collections.defaultdict(list)
    for bc, fid, name, sid, status in frames:
        if sid:
            shared[sid].append((bc, fid))
    for sid, refs in shared.items():
        if len(refs) > 1:
            problems.append(("SHARED", sid, f"shared stage dir by {refs}"))

    # Orphan cleanup dirs (A4).
    orphan = 0
    if os.path.isdir(CLEANUP):
        orphan = sum(
            1
            for name in os.listdir(CLEANUP)
            if os.path.isdir(os.path.join(CLEANUP, name)) and name not in referenced
        )

    print(f"items={len(items)} frames={len(frames)} problems={len(problems)} orphan_cleanup_dirs={orphan}")
    for bc, fid, msg in problems:
        print(f"  [{bc}/{fid}] {msg}")
    out = os.path.join(ROOT, "data", "sweep_report.csv")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("barcode,frame,problem\n")
        for bc, fid, msg in problems:
            fh.write(f'"{bc}","{fid}","{msg}"\n')
    print("wrote", out)


if __name__ == "__main__":
    main()
