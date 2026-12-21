#!/usr/bin/env python
"""Clear item-mask evaluation for staging outputs.

No item metadata is required. The evaluator builds a robust item mask from the
u2net base mask plus independent paper-residual evidence (colour, tone, texture,
edges, shadows excluded), then measures objective product damage:

  * erased_pct      product pixels that turned into paper-like background
  * erased_cc_pct   the same, only contiguous components above a size floor
  * detail_loss_pct local detail (print/text/folds) that collapsed
  * item_pass       no obvious item-mask damage flags

The evaluation is intentionally conservative about what counts as product:
smooth neutral shadows and paper grain are not product, so removing or
smoothing them does not count as item damage.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(r"C:\Users\Joe\Documents\Playground\photo-pipeline")

T_CHROMA = 10.0
T_SAT = 42.0
T_DARK_L = 40.0
T_EDGE = 30.0
T_TEXTURE_MIN = 3.0
T_GROW_DIST_PCT = 6.0
T_GROW_MAX_FRAC = 0.20
T_SHADOW_DL_MAX = 35.0


def _ellipse(k: int) -> np.ndarray:
    k = max(1, int(k))
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))


def _load_orig(path: Path, max_dim: int = 900) -> np.ndarray | None:
    img = cv2.imread(str(path))
    if img is None:
        return None
    h, w = img.shape[:2]
    m = max(h, w)
    if m > max_dim:
        s = max_dim / float(m)
        img = cv2.resize(img, (int(round(w * s)), int(round(h * s))), interpolation=cv2.INTER_AREA)
    return img


def _paper_field(image: np.ndarray, base: np.ndarray) -> np.ndarray:
    h, w = image.shape[:2]
    short = float(min(h, w))
    outer = ~(cv2.dilate(base, _ellipse(max(5, int(round(short * 0.03))))) > 0)
    weight = outer.astype(np.float32)
    if float(weight.sum()) < 100.0:
        weight = np.ones((h, w), np.float32)
    sigma = max(8.0, short * 0.10)
    num = cv2.GaussianBlur(image.astype(np.float32) * weight[:, :, None], (0, 0), sigma)
    den = cv2.GaussianBlur(weight, (0, 0), sigma)[:, :, None]
    return (num / np.maximum(den, 1e-3)).astype(np.float32)


def _signals(image: np.ndarray, base_mask: np.ndarray) -> dict:
    h, w = image.shape[:2]
    short = float(min(h, w))
    base = (base_mask > 0).astype(np.uint8) * 255
    field = _paper_field(image, base)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_f = cv2.cvtColor(np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.float32)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    hp = np.abs(gray - cv2.GaussianBlur(gray, (0, 0), 1.2))
    k = max(5, (min(h, w) // 110) | 1)
    mean = cv2.blur(gray, (k, k))
    sq = cv2.blur(gray * gray, (k, k))
    texture = np.sqrt(np.clip(sq - mean * mean, 0, None))
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)

    d_l = lab_f[:, :, 0] - lab[:, :, 0]
    chroma = np.sqrt((lab[:, :, 1] - lab_f[:, :, 1]) ** 2 + (lab[:, :, 2] - lab_f[:, :, 2]) ** 2)
    sat = hsv[:, :, 1]

    outer = ~(cv2.dilate(base, _ellipse(max(5, int(round(short * 0.03))))) > 0)
    if outer.any():
        paper_tex_med = float(np.median(texture[outer]))
        paper_tex_p90 = float(np.percentile(texture[outer], 90))
    else:
        paper_tex_med, paper_tex_p90 = 1.0, 2.0
    tex_thr = max(T_TEXTURE_MIN, paper_tex_p90 * 3.0)
    tex_shadow = max(3.0, paper_tex_p90 * 2.0)

    shadow_like = (
        (d_l > 2.0)
        & (d_l < T_SHADOW_DL_MAX)
        & (sat < 35.0)
        & (chroma < 12.0)
        & (texture < tex_shadow)
        & (edge < 22.0)
    )
    evidence = (
        (d_l > T_DARK_L)
        | (chroma > T_CHROMA)
        | (sat > T_SAT)
        | ((d_l > 8.0) & (texture > tex_thr))
        | ((d_l > 10.0) & (edge > T_EDGE))
    ) & (~shadow_like)
    return {
        "base": base,
        "field": field,
        "lab_f": lab_f,
        "lab": lab,
        "d_l": d_l,
        "chroma": chroma,
        "sat": sat,
        "hp": hp,
        "texture": texture,
        "edge": edge,
        "paper_tex_med": paper_tex_med,
        "paper_tex_p90": paper_tex_p90,
        "tex_shadow": tex_shadow,
        "shadow_like": shadow_like,
        "evidence": evidence,
    }


def build_robust_mask(image: np.ndarray, base_mask: np.ndarray) -> tuple[np.ndarray, dict]:
    """Grow the base mask into connected non-paper product evidence."""
    h, w = image.shape[:2]
    short = float(min(h, w))
    frame = float(h * w)
    sg = _signals(image, base_mask)
    base = sg["base"]
    allowed = (sg["evidence"] | (base > 0)).astype(np.uint8) * 255
    grown = base.copy()
    max_iters = max(2, int(round(short * T_GROW_DIST_PCT / 100.0 / 3.0)))
    cap = int(frame * T_GROW_MAX_FRAC)
    base_area = int((base > 0).sum())
    kernel = _ellipse(3)
    for _ in range(max_iters):
        nxt = cv2.bitwise_and(cv2.dilate(grown, kernel), allowed)
        if int((nxt > 0).sum()) <= int((grown > 0).sum()):
            grown = nxt
            break
        if int((nxt > 0).sum()) - base_area > cap:
            break
        grown = nxt
    robust = np.maximum(base, grown)
    robust = cv2.morphologyEx(robust, cv2.MORPH_CLOSE, _ellipse(5))
    inv = (robust == 0).astype(np.uint8)
    n_cc, labels, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=8)
    for i in range(1, n_cc):
        x, y, ww, hh, area = stats[i]
        touches = x == 0 or y == 0 or x + ww >= w or y + hh >= h
        if not touches and area <= 0.005 * frame:
            robust[labels == i] = 255
    added = int((robust > 0).sum()) - base_area
    info = {
        "base_cov": round(float((base > 0).mean()), 4),
        "robust_cov": round(float((robust > 0).mean()), 4),
        "grown_pixels": int(max(0, added)),
        "grown_fraction": round(float(max(0, added)) / frame, 4),
        "disagreement_pct": round(100.0 * float(((robust > 0) ^ (base > 0)).sum()) / max(1, int((robust > 0).sum())), 2),
        "paper_texture_p90": round(sg["paper_tex_p90"], 3),
    }
    return (robust > 0).astype(np.uint8) * 255, info, sg


def _cc_stats(mask_bool: np.ndarray, denom_px: int, min_cc: int) -> tuple[float, int, float]:
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask_bool.astype(np.uint8), connectivity=8)
    if n <= 1:
        return 0.0, 0, 0.0
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.float64)
    big = areas[areas >= min_cc]
    return float(areas.max()) / denom_px * 100.0, int(big.size), float(big.sum()) / denom_px * 100.0


def evaluate_item_mask(orig: np.ndarray, result: np.ndarray, base_mask: np.ndarray) -> dict:
    h, w = orig.shape[:2]
    if result.shape[:2] != (h, w):
        result = cv2.resize(result, (w, h), interpolation=cv2.INTER_AREA)
    if base_mask.shape[:2] != (h, w):
        base_mask = cv2.resize(base_mask, (w, h), interpolation=cv2.INTER_NEAREST)
    robust, minfo, sg = build_robust_mask(orig, base_mask)
    rb = robust > 0
    inner = cv2.erode(robust, _ellipse(3)) > 0
    if not inner.any():
        inner = rb

    lab_r = cv2.cvtColor(result, cv2.COLOR_BGR2LAB).astype(np.float32)
    hsv_r = cv2.cvtColor(result, cv2.COLOR_BGR2HSV)
    gray_r = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY).astype(np.float32)
    hp_r = np.abs(gray_r - cv2.GaussianBlur(gray_r, (0, 0), 1.2))
    k = max(5, (min(h, w) // 110) | 1)
    mean_r = cv2.blur(gray_r, (k, k))
    sq_r = cv2.blur(gray_r * gray_r, (k, k))
    tex_r = np.sqrt(np.clip(sq_r - mean_r * mean_r, 0, None))
    diff = cv2.absdiff(orig, result).max(axis=2).astype(np.float32)

    lab_f = sg["lab_f"]
    d_l_r = lab_f[:, :, 0] - lab_r[:, :, 0]
    ch_r = np.sqrt((lab_r[:, :, 1] - lab_f[:, :, 1]) ** 2 + (lab_r[:, :, 2] - lab_f[:, :, 2]) ** 2)
    sat_r = hsv_r[:, :, 1]
    paper_tex_p90 = sg["paper_tex_p90"]
    tex_paper = max(2.5, paper_tex_p90 * 2.2)

    product = inner & sg["evidence"]
    if not product.any():
        product = inner
    paper_like_r = (
        (np.abs(d_l_r) < 9.0)
        & (ch_r < 6.0)
        & (sat_r < 24.0)
        & (tex_r < tex_paper)
    )
    erased = product & paper_like_r & (diff > 20.0)

    detail_o = product & (sg["hp"] > 6.0)
    detail_lost = detail_o & (hp_r < sg["hp"] * 0.45) & (diff > 18.0)
    strong_change = product & (diff > 25.0)

    item_px = max(1, int(product.sum()))
    erased_frac = float(erased.sum()) / item_px
    detail_px = max(1, int(detail_o.sum()))
    detail_loss_frac = float(detail_lost.sum()) / detail_px if detail_px > 0 else 0.0
    strong_frac = float(strong_change.sum()) / item_px
    altered_frac = float((product & (diff > 12.0)).sum()) / item_px

    min_cc = max(40, int(item_px * 0.001))
    erased_max_cc, erased_big_n, erased_big_pct = _cc_stats(erased, item_px, min_cc)
    detail_max_cc, detail_big_n, detail_big_pct = _cc_stats(detail_lost, item_px, min_cc)
    strong_max_cc, strong_big_n, strong_big_pct = _cc_stats(strong_change, item_px, min_cc)

    flags = []
    # Calibrated on the 50 human labels: detail collapse is the strongest
    # obvious-damage signal; a large erased area is the second.
    if detail_loss_frac * 100.0 >= 0.17:
        flags.append("item_detail_lost")
    if erased_frac * 100.0 >= 3.0:
        flags.append("item_erased")
    score = round(detail_loss_frac * 100.0 * 2.0 + erased_frac * 100.0 * 3.0 + strong_big_pct * 0.25, 3)
    return {
        "ok": True,
        "robust_cov": minfo["robust_cov"],
        "base_cov": minfo["base_cov"],
        "grown_fraction": minfo["grown_fraction"],
        "mask_disagreement_pct": minfo["disagreement_pct"],
        "paper_texture_p90": minfo["paper_texture_p90"],
        "product_px": int(item_px),
        "altered_item_pct": round(altered_frac * 100.0, 3),
        "erased_pct": round(erased_frac * 100.0, 3),
        "detail_loss_pct": round(detail_loss_frac * 100.0, 3),
        "strong_change_pct": round(strong_frac * 100.0, 3),
        "erased_max_cc_pct": round(erased_max_cc, 3),
        "erased_large_cc_n": erased_big_n,
        "erased_large_cc_pct": round(erased_big_pct, 3),
        "detail_lost_max_cc_pct": round(detail_max_cc, 3),
        "detail_lost_large_cc_n": detail_big_n,
        "detail_lost_large_cc_pct": round(detail_big_pct, 3),
        "strong_max_cc_pct": round(strong_max_cc, 3),
        "strong_large_cc_n": strong_big_n,
        "strong_large_cc_pct": round(strong_big_pct, 3),
        "score": score,
        "item_pass": not flags,
        "flags": flags,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", default=str(ROOT / "validation" / "gcp-50" / "manifest.json"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--reviews", default=str(ROOT / "validation" / "gcp-50" / "report" / "reviews.json"))
    ap.add_argument("--only", default="")
    ap.add_argument("--json", default="")
    ap.add_argument("--show", default="", help="comma list of ids to print in detail")
    args = ap.parse_args()

    mpath = Path(args.manifest)
    man = json.loads(mpath.read_text(encoding="utf-8"))
    rows = [r for r in man.get("images", []) if str(r.get("id") or "").strip()]
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        cand = ROOT / "validation" / "gcp-50" / args.out
        out_dir = cand if cand.exists() else ROOT / "validation" / "gcp-150" / args.out
    reviews = {}
    rp = Path(args.reviews)
    if rp.is_file():
        reviews = json.loads(rp.read_text(encoding="utf-8")).get("cases", {})
    only = {x.strip() for x in args.only.split(",") if x.strip()} if args.only else None
    show = {x.strip() for x in args.show.split(",") if x.strip()}

    results = []
    for r in rows:
        cid = str(r["id"])
        if only and cid not in only:
            continue
        res_path = out_dir / f"{cid}.png"
        if not res_path.is_file():
            continue
        orig = _load_orig((mpath.parent / str(r.get("file") or "")).resolve())
        result = cv2.imread(str(res_path))
        mask_path = out_dir / f"{cid}.mask.png"
        mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE) if mask_path.is_file() else None
        if orig is None or result is None or mask is None:
            results.append({"id": cid, "ok": False, "error": "missing orig/result/mask"})
            continue
        ev = evaluate_item_mask(orig, result, mask)
        ev["id"] = cid
        ev["group"] = r.get("group", "")
        ev["human"] = (reviews.get(cid) or {}).get("verdict", "") or "untagged"
        results.append(ev)

    for lab in ("fail", "maybe", "pass", "untagged"):
        sel = [x for x in results if x.get("ok") and x.get("human") == lab]
        if not sel:
            continue
        ep = sum(1 for x in sel if x.get("item_pass"))
        print(f"{lab:9s} n={len(sel):2d} item_pass={ep:2d} item_fail={len(sel)-ep:2d}")
        for x in sel:
            mistake = (lab == "fail" and x.get("item_pass")) or (lab == "pass" and not x.get("item_pass"))
            if mistake or x["id"] in show:
                tag = "MISTAKE " if mistake else "CASE    "
                print(f"  {tag}{x['id']:28s} pass={x.get('item_pass')} flags={','.join(x.get('flags') or []) or '-':18s} erased_cc={x.get('erased_large_cc_pct')} erase={x.get('erased_pct')} detail={x.get('detail_loss_pct')} strong_cc={x.get('strong_large_cc_pct')} cov={x.get('robust_cov')}")
    if show:
        for x in results:
            if x.get("ok") and x["id"] in show and not ((x.get("human") in ("fail", "pass")) and x.get("item_pass") != (x.get("human") == "pass")):
                print(f"  SHOW    {x['id']:28s} pass={x['item_pass']} flags={','.join(x['flags']) or '-':18s} erased_cc={x['erased_large_cc_pct']} erase={x['erased_pct']} detail={x['detail_loss_pct']} strong_cc={x['strong_large_cc_pct']} cov={x['robust_cov']}")
    fails = [x for x in results if x.get("ok") and not x.get("item_pass")]
    print(f"total={len(results)} item_fail={len(fails)}")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"saved {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
