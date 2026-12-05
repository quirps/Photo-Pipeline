#!/usr/bin/env python3
"""Strict, customer-facing QC judge for staged product photos.

Bar: a buyer on an eBay listing must not notice the edit. Judges at listing
size (not pixel-peep), returns a 0-100 cleanliness score, and adds hard metric
signals for the failure a small full-frame view hides: mask under-coverage and
translucency.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "kit" / "server" if (ROOT / "kit" / "server").is_dir() else ROOT / "server"))
import judge as J  # noqa: E402
import stage  # noqa: E402

MAX_DIM = 1100
DEFAULT_MODELS = ("openrouter-alt", "deepseek")
PASS_SCORE = 85
REVIEW_SCORE = 70
GAP_FAIL = 0.15
TRANSLUCENT_FAIL = 0.05


def _read(path: Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray:
    img = cv2.imread(str(path), flags)
    if img is None:
        raise RuntimeError(f"cannot read {path}")
    return img


def _b64(img: np.ndarray) -> str:
    h, w = img.shape[:2]
    longest = max(h, w)
    if longest > MAX_DIM:
        s = MAX_DIM / longest
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise RuntimeError("jpeg encode failed")
    return base64.b64encode(buf).decode("ascii")


def _label(img: np.ndarray, text: str) -> np.ndarray:
    out = img.copy()
    cv2.rectangle(out, (0, 0), (out.shape[1], 26), (20, 20, 20), -1)
    cv2.putText(out, text, (6, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
    return out


def _pair(orig: np.ndarray, result: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    h, w = orig.shape[:2]
    x0, y0, x1, y1 = box
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, x1), min(h, y1)
    if x1 <= x0 or y1 <= y0:
        x0, y0, x1, y1 = 0, 0, w, h
    a = _label(orig[y0:y1, x0:x1], "ORIGINAL")
    b = _label(result[y0:y1, x0:x1], "RESULT")
    width = max(a.shape[1], b.shape[1])
    if a.shape[1] != width:
        a = cv2.copyMakeBorder(a, 0, 0, 0, width - a.shape[1], cv2.BORDER_CONSTANT, value=(0, 0, 0))
    if b.shape[1] != width:
        b = cv2.copyMakeBorder(b, 0, 0, 0, width - b.shape[1], cv2.BORDER_CONSTANT, value=(0, 0, 0))
    sep = np.full((4, width, 3), 255, np.uint8)
    sheet = np.vstack([a, sep, b])
    if sheet.shape[1] > 1000:
        s = 1000 / sheet.shape[1]
        sheet = cv2.resize(sheet, (1000, int(sheet.shape[0] * s)), interpolation=cv2.INTER_AREA)
    return sheet


def _regions(product: np.ndarray) -> list[tuple[int, int, int, int]]:
    ys, xs = np.where(product > 127)
    h, w = product.shape[:2]
    if xs.size == 0:
        return [(0, 0, w, h)]
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    mx, my = int(bw * 0.20) + 6, int(bh * 0.08) + 6
    return [
        (x0 - mx, y0 - my, x0 + int(bw * 0.45), y1 + my),
        (x1 - int(bw * 0.45), y0 - my, x1 + mx, y1 + my),
        (x0 - mx, y1 - int(bh * 0.40), x1 + mx, y1 + my),
    ]


def metrics(item_dir: Path) -> dict[str, Any]:
    orig = _read(item_dir / "original.JPG")
    result = _read(item_dir / "stage.png")
    cutout = _read(item_dir / "cutout.png", cv2.IMREAD_UNCHANGED)
    product = _read(item_dir / "product.png", cv2.IMREAD_GRAYSCALE)
    alpha = (cutout > 0).astype(np.float32) if cutout.ndim == 2 else cutout[:, :, 3].astype(np.float32) / 255.0
    h, w = product.shape[:2]
    if orig.shape[:2] != (h, w):
        orig = cv2.resize(orig, (w, h), interpolation=cv2.INTER_AREA)
    if result.shape[:2] != (h, w):
        result = cv2.resize(result, (w, h), interpolation=cv2.INTER_AREA)

    p = product > 127
    field = stage._paper_field(orig, stage._border_seed(orig))
    dev = stage._deviation_candidate(orig, field) > 0
    band = cv2.dilate(product, stage._ellipse(16)) > 0
    gap = dev & band & ~p
    mask_gap = float(gap.sum() / max(int(p.sum()), 1))

    inner = cv2.erode(product, stage._ellipse(3)) > 0
    translucency = float((alpha[inner] < 0.98).mean()) if inner.any() else 0.0

    sat = cv2.cvtColor(orig, cv2.COLOR_BGR2HSV)[:, :, 1]
    changed = np.max(np.abs(result.astype(np.int16) - orig.astype(np.int16)), axis=2) > 24
    colored_out = (sat > 70) & ~p
    total_colored = int(colored_out.sum())
    color_loss = float((colored_out & changed).sum() / total_colored) if total_colored else 0.0

    hard_fail = mask_gap > GAP_FAIL or translucency > TRANSLUCENT_FAIL
    return {
        "mask_gap": round(mask_gap, 4),
        "translucency": round(translucency, 4),
        "color_loss": round(color_loss, 4),
        "hard_fail": bool(hard_fail),
    }


def _prompt(m: dict[str, Any]) -> str:
    return (
        "You are QC for a product listing on eBay. Judge the RESULT (image 2) the way a buyer sees "
        "the listing: a clean, believable product photo on an even background.\n"
        "Images: 1 original, 2 result, then three zoomed boundary regions (ORIGINAL on top, RESULT "
        "below; left, right, bottom). The zooms are diagnostic: a defect only matters if a normal "
        "buyer would notice it at listing size (~800-1000 px), not at 3x zoom.\n"
        "Score 0-100: 100 = indistinguishable from a clean studio photo; 90 = essentially clean; "
        "80 = noticeable on close look; 60 = obvious; below 50 = broken.\n"
        "Cap the score below 70 if ANY of these is visible at listing size:\n"
        "- product clipped, shaved, missing, or a part erased (legs, hair, fur, drawstrings, tags)\n"
        "- product translucent/ghosted, or background showing through it\n"
        "- visible leftover shadow, dark smudge, or shadow band near the product\n"
        "- halo, fringe, ghost outline, or a hard seam at the edge\n"
        "- background not one continuous even field: band, horizon, gradient, table/wall edge\n"
        "- leftover rack, hanger, tape, prop, dust, or a second object\n"
        "- jagged/aliased silhouette that is visible at listing size\n"
        f"Advisory metrics (not proof by themselves): {json.dumps(m)}\n"
        'Return JSON only: {"score": <0-100>, "verdict":"pass|fail|review", '
        '"defects":[{"where":"...","what":"..."}], "reasons":["short evidence"]}. '
        "pass only if score >= 85; review for 70-84; fail below 70."
    )


def _ask(profile: str, prompt: str, encoded: list[str]) -> dict[str, Any]:
    cfg = J.profile_config(profile)
    if not cfg.get("ready"):
        return {"status": "not_configured", "profile": profile, "reason": cfg.get("reason")}
    timeout = int(__import__("os").environ.get("PIPELINE_JUDGE_TIMEOUT", "120"))
    try:
        if cfg["provider"] == "gemini":
            raw, _ = J._call_gemini(cfg, prompt, encoded, timeout)
        elif cfg["provider"] == "deepseek":
            raw, _ = J._call_openai_compatible(
                cfg, prompt, encoded, timeout, thinking=cfg.get("thinking", "disabled")
            )
        elif cfg["provider"] == "ollama":
            raw, _ = J._call_ollama(cfg, prompt, encoded, timeout)
        else:
            raw, _ = J._call_openai_compatible(cfg, prompt, encoded, timeout)
        parsed = J._extract_json(raw)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "profile": profile, "error": str(exc)}
    verdict = str(parsed.get("verdict", "")).strip().lower()
    if verdict not in ("pass", "fail", "review"):
        verdict = "review"
    score: int | None
    try:
        score = max(0, min(100, int(round(float(parsed.get("score"))))))
    except (TypeError, ValueError):
        score = None
    return {
        "status": "ok",
        "profile": profile,
        "verdict": verdict,
        "score": score,
        "defects": parsed.get("defects") or [],
        "reasons": (parsed.get("reasons") or [])[:6],
    }


def _verdict(score: int | None, model_verdicts: list[str], hard: bool) -> str:
    if hard:
        return "fail"
    if score is None:
        if any(v == "fail" for v in model_verdicts):
            return "fail"
        if any(v == "review" for v in model_verdicts) or not model_verdicts:
            return "review"
        return "pass"
    if score < REVIEW_SCORE:
        return "fail"
    if score < PASS_SCORE:
        return "review"
    if any(v == "fail" for v in model_verdicts):
        return "fail"
    return "pass"


def judge_item(item_dir: str | Path, models: tuple[str, ...] = DEFAULT_MODELS) -> dict[str, Any]:
    directory = Path(item_dir)
    try:
        orig = _read(directory / "original.JPG")
        result = _read(directory / "stage.png")
        product = _read(directory / "product.png", cv2.IMREAD_GRAYSCALE)
        m = metrics(directory)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "id": directory.name, "error": str(exc)}

    encoded = [_b64(orig), _b64(result)]
    for box in _regions(product):
        encoded.append(_b64(_pair(orig, result, box)))

    prompt = _prompt(m)
    says = {name: _ask(name, prompt, encoded) for name in models}
    ok = [s for s in says.values() if s.get("status") == "ok"]
    scores = [s["score"] for s in ok if isinstance(s.get("score"), int)]
    score = min(scores) if scores else None
    verdict = _verdict(score, [s.get("verdict", "") for s in ok], bool(m.get("hard_fail")))

    defects: list[dict[str, Any]] = []
    for name, s in says.items():
        for d in s.get("defects") or []:
            defects.append({"model": name, **d} if isinstance(d, dict) else {"model": name, "what": str(d)})
    return {
        "id": directory.name,
        "status": "ok",
        "verdict": verdict,
        "score": score,
        "metrics": m,
        "models": says,
        "defects": defects[:12],
    }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Strict customer-facing QC judge.")
    ap.add_argument("--input", required=True)
    ap.add_argument("--models", default=",".join(DEFAULT_MODELS))
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    models = tuple(x.strip() for x in args.models.split(",") if x.strip())
    base = Path(args.input)
    dirs = sorted(d for d in base.iterdir() if d.is_dir() and (d / "stage.png").is_file())
    rows = []
    for d in dirs:
        r = judge_item(d, models)
        rows.append(r)
        mt = r.get("metrics", {})
        print(
            f"{d.name}: {r.get('verdict')} score={r.get('score')} gap={mt.get('mask_gap')} "
            f"transl={mt.get('translucency')} color_loss={mt.get('color_loss')}",
            flush=True,
        )
    if args.out:
        Path(args.out).write_text(json.dumps({"items": rows}, indent=2), encoding="utf-8")
    passed = sum(1 for r in rows if r.get("verdict") == "pass")
    failed = sum(1 for r in rows if r.get("verdict") == "fail")
    review = sum(1 for r in rows if r.get("verdict") == "review")
    print(f"[strict] pass={passed} fail={failed} review={review} / {len(rows)}")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
