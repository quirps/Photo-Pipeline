"""Reference-free judge for background-removal runs.

Usage:
    python bgremover/tools/judge.py <out-root-or-job-dir>

Reads each item dir (original.JPG, stage.png, product.png, result.json),
scores how well the background was removed relative to the original, writes
judge.json + judge_sheet.png next to the job.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ELL = lambda r: cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (max(3, int(r) * 2 + 1),) * 2)


def _grad(img: np.ndarray) -> np.ndarray:
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    return cv2.magnitude(gx, gy)


def _load(path: Path, gray: bool = False):
    return cv2.imread(str(path), cv2.IMREAD_GRAYSCALE if gray else cv2.IMREAD_COLOR)


def _load_rgba(path: Path):
    img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if img is not None and img.ndim == 3 and img.shape[2] == 4:
        return img
    return None


def judge_cutout(item_id: str, orig: np.ndarray, cutout: np.ndarray, obj: np.ndarray) -> dict:
    h, w = obj.shape
    alpha = cutout[:, :, 3].astype(np.float32) / 255.0
    img = cutout[:, :, :3]
    eroded = cv2.erode(obj.astype(np.uint8), ELL(3)).astype(bool)
    if not eroded.any():
        eroded = obj
    object_opacity = float(alpha[eroded].mean())
    outside = ~cv2.dilate(obj.astype(np.uint8), ELL(2)).astype(bool)
    bg_alpha = float(alpha[outside].mean()) if outside.any() else 0.0
    bg_opaque = float((alpha[outside] > 0.2).mean()) if outside.any() else 0.0
    ring = cv2.dilate(obj.astype(np.uint8), ELL(8)).astype(bool) & ~cv2.dilate(obj.astype(np.uint8), ELL(2)).astype(bool)
    halo = float(alpha[ring].mean()) if ring.any() else 0.0

    sat = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 1]
    L = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.float32)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    m = cv2.blur(gray, (9, 9)); sq = cv2.blur(gray * gray, (9, 9))
    tex = np.sqrt(np.clip(sq - m * m, 0, None))
    inner = obj & ~cv2.erode(obj.astype(np.uint8), ELL(max(3, int(min(h, w) * 0.012)))).astype(bool)
    deep = cv2.erode(obj.astype(np.uint8), ELL(max(5, int(min(h, w) * 0.03)))).astype(bool)
    ref = float(np.percentile(L[deep], 60)) if deep.any() else 200.0
    shadow_in = float((inner & (sat < 55) & (tex < 7) & (alpha > 0.85) & (L < ref - 12)).sum() / max(1, inner.sum()))
    sat_orig = cv2.cvtColor(orig, cv2.COLOR_BGR2HSV)[:, :, 1]
    open_area = ~cv2.dilate(obj.astype(np.uint8), ELL(3)).astype(bool)
    color_loss = float(((sat_orig > 70) & (alpha < 0.12) & open_area).mean())

    score = 100.0
    tags: list[str] = []
    reasons: list[str] = []
    if object_opacity < 0.92:
        score -= min(50, (0.92 - object_opacity) * 200); reasons.append(f"object translucent ({object_opacity:.2f})"); tags.append("object_translucent")
    if bg_alpha > 0.02:
        score -= min(25, bg_alpha * 200); reasons.append(f"bg alpha {bg_alpha:.3f}"); tags.append("bg_not_transparent")
    if bg_opaque > 0.01:
        score -= min(25, bg_opaque * 300); reasons.append(f"bg opaque {bg_opaque*100:.2f}%"); tags.append("leftover")
    if halo > 0.06:
        score -= min(25, (halo - 0.06) * 300); reasons.append(f"alpha halo {halo:.3f}"); tags.append("halo")
    if shadow_in > 0.02:
        score -= min(30, shadow_in * 300); reasons.append(f"shadow in mask {shadow_in*100:.1f}%"); tags.append("shadow_in_mask")
    if color_loss > 0.001:
        score -= min(45, color_loss / 0.002 * 15); reasons.append(f"object lost {color_loss*100:.2f}%"); tags.append("object_lost")
    score = max(0.0, round(score, 1))
    verdict = "pass" if score >= 85 and not ({"object_lost", "leftover", "object_translucent"} & set(tags)) else ("warn" if score >= 65 else "fail")
    return {
        "id": item_id, "score": score, "verdict": verdict, "tags": sorted(set(tags)), "reasons": reasons,
        "metrics": {
            "object_opacity": round(object_opacity, 3), "bg_alpha": round(bg_alpha, 4),
            "bg_opaque": round(bg_opaque, 4), "halo": round(halo, 4),
            "shadow_in_mask": round(shadow_in, 4), "color_loss": round(color_loss, 4),
            "coverage": round(float(obj.mean()), 3),
        },
    }


def judge_item(item_dir: Path) -> dict | None:
    orig = _load(item_dir / "original.JPG")
    after = _load(item_dir / "stage.png")
    product = _load(item_dir / "product.png", gray=True)
    if orig is None or after is None or product is None:
        return None
    h, w = orig.shape[:2]
    if product.shape != (h, w):
        product = cv2.resize(product, (w, h), interpolation=cv2.INTER_NEAREST)
    obj = product > 127
    frame = h * w
    if not obj.any():
        return {"id": item_dir.name, "score": 0, "verdict": "fail", "reasons": ["empty mask"]}

    cutout = _load_rgba(item_dir / "cutout.png")
    if cutout is not None:
        return judge_cutout(item_dir.name, orig, cutout, obj)

    eroded = cv2.erode(obj.astype(np.uint8), ELL(3)).astype(bool)
    if not eroded.any():
        eroded = obj

    diff = np.abs(orig.astype(np.int16) - after.astype(np.int16)).max(axis=2)
    object_delta = float(diff[eroded].mean())

    lab = cv2.cvtColor(after, cv2.COLOR_BGR2LAB)
    L_after = lab[:, :, 0].astype(np.float32)
    sat = cv2.cvtColor(after, cv2.COLOR_BGR2HSV)[:, :, 1]
    L_orig = cv2.cvtColor(orig, cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.float32)
    sat_orig = cv2.cvtColor(orig, cv2.COLOR_BGR2HSV)[:, :, 1]
    outside = ~cv2.dilate(obj.astype(np.uint8), ELL(2)).astype(bool)
    bg = L_after[outside]
    bg_med = float(np.median(bg)) if bg.size else 255.0
    p1, p99 = (float(np.percentile(bg, 1)), float(np.percentile(bg, 99))) if bg.size else (0, 0)
    bg_range = p99 - p1
    bg_dark = float((bg < bg_med - 25).mean()) if bg.size else 0.0

    ring = cv2.dilate(obj.astype(np.uint8), ELL(4)).astype(bool) & ~obj
    far = ~cv2.dilate(obj.astype(np.uint8), ELL(40)).astype(bool)
    halo = 0.0
    if ring.any() and far.any():
        halo = float(L_after[far].mean() - L_after[ring].mean())

    nonbg = outside & ((np.abs(L_after - bg_med) > 25) | (sat > 60))
    n, lab_c, stats, _ = cv2.connectedComponentsWithStats(nonbg.astype(np.uint8), 8)
    leftover = 0.0
    for i in range(1, n):
        a = stats[i, cv2.CC_STAT_AREA] / frame
        if a >= 0.0004:
            leftover += a

    gO, gA = _grad(orig), _grad(after)
    boundary = cv2.dilate(obj.astype(np.uint8), ELL(2)).astype(bool) & ~cv2.erode(obj.astype(np.uint8), ELL(2)).astype(bool)
    edge_ratio = float(gA[boundary].mean() / (gO[boundary].mean() + 1e-6)) if boundary.any() else 1.0

    inner = obj & ~cv2.erode(obj.astype(np.uint8), ELL(max(3, int(min(h, w) * 0.012)))).astype(bool)
    gray = cv2.cvtColor(after, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = 9
    mean = cv2.blur(gray, (k, k))
    sq = cv2.blur(gray * gray, (k, k))
    tex = np.sqrt(np.clip(sq - mean * mean, 0, None))
    # Reference the object's own bright surface, not the paper: a contact shadow
    # is dark relative to the object and low-saturation/smooth. Pale object
    # surfaces (white fur belly) must not count.
    deep = cv2.erode(obj.astype(np.uint8), ELL(max(5, int(min(h, w) * 0.03)))).astype(bool)
    ref_vals = L_after[deep] if deep.any() else L_after[obj]
    obj_ref = float(np.percentile(ref_vals, 60)) if ref_vals.size else bg_med
    shadow_mask = inner & (sat < 55) & (tex < 7) & (L_after < obj_ref - 12)
    shadow_in = float(shadow_mask.sum() / max(1, inner.sum()))

    # Independent of the run's mask: colored object pixels in BEFORE that became
    # paper in AFTER (and are outside the mask) mean the mask missed object.
    open_area = ~cv2.dilate(obj.astype(np.uint8), ELL(3)).astype(bool)
    paper_after = (np.abs(L_after - bg_med) < 12) & (sat < 35)
    color_loss = float(((sat_orig > 70) & paper_after & open_area).mean())

    score = 100.0
    reasons: list[str] = []
    tags: list[str] = []
    if object_delta > 2:
        score -= min(45, object_delta * 8); reasons.append(f"object changed ({object_delta:.1f})"); tags.append("object_edit")
    if bg_range > 45:
        score -= 10; reasons.append(f"background range {bg_range:.0f}"); tags.append("bg_uneven")
    if bg_dark > 0.004:
        score -= min(25, bg_dark / 0.02 * 20); reasons.append(f"dark bg {bg_dark*100:.2f}%"); tags.append("leftover")
    if leftover > 0.0008:
        score -= min(25, leftover / 0.004 * 15); reasons.append(f"leftover blobs {leftover*100:.2f}%"); tags.append("leftover")
    if halo > 4:
        score -= min(25, halo * 2); reasons.append(f"halo {halo:.1f}L"); tags.append("halo")
    if shadow_in > 0.02:
        score -= min(30, shadow_in * 300); reasons.append(f"shadow in mask {shadow_in*100:.1f}%"); tags.append("shadow_in_mask")
    if color_loss > 0.001:
        score -= min(45, color_loss / 0.002 * 15); reasons.append(f"object lost {color_loss*100:.2f}%"); tags.append("object_lost")
    if edge_ratio < 0.75:
        score -= 18; reasons.append(f"soft/clipped edge (x{edge_ratio:.2f})"); tags.append("soft_edge")
    score = max(0.0, round(score, 1))

    verdict = "pass" if score >= 85 and not ({"object_edit", "leftover", "object_lost"} & set(tags)) else ("warn" if score >= 65 else "fail")
    return {
        "id": item_dir.name,
        "score": score,
        "verdict": verdict,
        "tags": sorted(set(tags)),
        "reasons": reasons,
        "metrics": {
            "object_delta": round(object_delta, 2),
            "bg_median": round(bg_med, 1),
            "bg_range": round(bg_range, 1),
            "bg_dark": round(bg_dark, 4),
            "halo": round(halo, 2),
            "leftover": round(leftover, 4),
            "shadow_in_mask": round(shadow_in, 4),
            "color_loss": round(color_loss, 4),
            "edge_ratio": round(edge_ratio, 2),
            "coverage": round(float(obj.mean()), 3),
        },
    }


def latest_job(root: Path) -> Path:
    if (root / ".bgremover").is_dir():
        jobs = sorted((root / ".bgremover").iterdir(), key=lambda p: p.stat().st_mtime)
        return jobs[-1]
    return root


def _after_view(d: Path):
    cut = _load_rgba(d / "cutout.png")
    if cut is not None:
        a = cut[:, :, 3:4].astype(np.float32) / 255.0
        rgb = cut[:, :, :3].astype(np.float32)
        h, w = a.shape[:2]
        grid = (np.indices((h, w)).sum(0) // 16) % 2
        checker = np.where(grid[..., None] == 0, 240, 210).astype(np.float32)
        return np.clip(rgb * a + checker * (1 - a), 0, 255).astype(np.uint8)
    return _load(d / "stage.png")


def contact_sheet(job: Path, results: list[dict], out: Path) -> None:
    cells = []
    for r in results:
        d = job / r["id"]
        before = _load(d / "original.JPG")
        after = _after_view(d)
        if before is None or after is None:
            continue
        size = 360
        b = cv2.resize(before, (size, size))
        a = cv2.resize(after, (size, size))
        pair = np.hstack([b, a])
        color = {"pass": (60, 180, 60), "warn": (0, 190, 240), "fail": (40, 40, 220)}[r["verdict"]]
        cv2.rectangle(pair, (0, 0), (size * 2, 30), (25, 25, 25), -1)
        label = f"{r['id']}  {r['score']:.0f} {r['verdict'].upper()}  {'/'.join(r['tags'])}"
        cv2.putText(pair, label[:60], (6, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
        cv2.putText(pair, "BEFORE", (6, 54), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.putText(pair, "AFTER", (size + 6, 54), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2, cv2.LINE_AA)
        cells.append(pair)
    if not cells:
        return
    if len(cells) % 2:
        cells.append(np.zeros_like(cells[0]))
    rows = [np.hstack(cells[i:i + 2]) for i in range(0, len(cells), 2)]
    grid = np.vstack(rows)
    cv2.imwrite(str(out), grid)


def main() -> None:
    arg = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("photos/12-1-Test/test-1600-rembg")
    job = latest_job(arg)
    items = [d for d in sorted(job.iterdir()) if d.is_dir() and (d / "result.json").is_file()]
    results = [r for d in items if (r := judge_item(d)) is not None]
    summary = {
        "job": str(job),
        "count": len(results),
        "pass": sum(r["verdict"] == "pass" for r in results),
        "warn": sum(r["verdict"] == "warn" for r in results),
        "fail": sum(r["verdict"] == "fail" for r in results),
        "min_score": min((r["score"] for r in results), default=0),
        "items": results,
    }
    (job / "judge.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    contact_sheet(job, results, job / "judge_sheet.png")
    print(json.dumps({k: summary[k] for k in ("job", "count", "pass", "warn", "fail", "min_score")}, indent=2))
    for r in results:
        print(f"  {r['id']:22s} {r['score']:5.1f} {r['verdict']:5s} {','.join(r['tags']):40s} {'; '.join(r['reasons'])}")
    print("sheet:", job / "judge_sheet.png")


if __name__ == "__main__":
    main()
