"""Score a bgremover batch against the original frames.

Primary (semantic) check: inside the opaque product the cutout RGB must be
pixel-identical to the source. This catches recolouring, channel swaps and any
edit that touches the object. Secondary checks quantify the failure modes that
still matter: white product holes, leftover dark linear props (rails/bars), and
residual cast shadow on a uniform paper backdrop.

Usage:
    python -m bgremover.tools.eval_batch --out .ai/harness/bgremover-biref/release
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import cv2
import numpy as np

ORIGINAL_GLOBS = ("original.*",)


def find_original(item_dir: Path) -> Path | None:
    for pattern in ORIGINAL_GLOBS:
        for path in item_dir.glob(pattern):
            if path.suffix.lower() != ".png" and path.suffix.lower() != ".json":
                return path
    return None


def fill_holes(mask: np.ndarray) -> np.ndarray:
    height, width = mask.shape
    flood = mask.copy()
    ff = np.zeros((height + 2, width + 2), np.uint8)
    cv2.floodFill(flood, ff, (0, 0), 255)
    holes = cv2.bitwise_not(flood)
    return cv2.bitwise_or(mask, holes)


def lab_of(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lightness = lab[:, :, 0]
    da = lab[:, :, 1] - 128.0
    db = lab[:, :, 2] - 128.0
    chroma = np.sqrt(da * da + db * db)
    return lightness, chroma


def find_state(out_dir: Path, state: str | None) -> Path:
    if state:
        return Path(state)
    base = out_dir / ".bgremover"
    jobs = sorted([d for d in base.iterdir() if d.is_dir()], key=lambda p: p.name)
    if not jobs:
        raise SystemExit(f"no job state under {base}")
    return jobs[-1]


def eval_item(item_dir: Path) -> dict:
    original_path = find_original(item_dir)
    cutout_path = item_dir / "cutout.png"
    product_path = item_dir / "product.png"
    stage_path = item_dir / "stage.png"
    if original_path is None or not cutout_path.is_file():
        return {"name": item_dir.name, "error": "missing original or cutout"}

    original = cv2.imread(str(original_path), cv2.IMREAD_COLOR)
    cut = cv2.imread(str(cutout_path), cv2.IMREAD_UNCHANGED)
    if original is None or cut is None or cut.ndim != 3 or cut.shape[2] != 4:
        return {"name": item_dir.name, "error": "unreadable original/cutout"}

    height, width = cut.shape[:2]
    original = cv2.resize(original, (width, height), interpolation=cv2.INTER_AREA)
    product = cv2.imread(str(product_path), cv2.IMREAD_GRAYSCALE)
    if product is None:
        product = (cut[:, :, 3] >= 128).astype(np.uint8) * 255
    product = cv2.resize(product, (width, height), interpolation=cv2.INTER_NEAREST)
    product_bin = (product >= 128).astype(np.uint8)

    alpha = cut[:, :, 3]
    rgb = cut[:, :, :3]
    opaque = alpha >= 250
    original_l, original_c = lab_of(original)

    identity = {"id_mae": 0.0, "id_max": 0, "id_frac_gt8": 0.0, "id_pixels": int(opaque.sum())}
    if opaque.any():
        delta = np.abs(rgb.astype(np.int16) - original.astype(np.int16)).max(axis=2)
        identity["id_mae"] = round(float(delta[opaque].mean()), 3)
        identity["id_max"] = int(delta[opaque].max())
        identity["id_frac_gt8"] = round(float((delta[opaque] > 8).mean()), 6)

    filled = fill_holes(product_bin.astype(np.uint8) * 255) > 0
    holes = filled & (product_bin == 0)
    bright_hole = holes & (original_l > 150) & (original_c < 25)
    white_hole = float(bright_hole.sum()) / max(1, int(product_bin.sum()))

    dark = (alpha >= 128) & (original_l < 55) & (original_c < 18)
    kernel_w = max(15, int(width * 0.03)) | 1
    horizontal = cv2.morphologyEx(
        dark.astype(np.uint8) * 255,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_w, 3)),
    )
    rail_px = int((horizontal > 0).sum())

    result_json = item_dir / "result.json"
    uniform = None
    if result_json.is_file():
        try:
            meta = json.loads(result_json.read_text(encoding="utf-8"))
            uniform = (meta.get("background") or {}).get("uniform")
        except Exception:
            uniform = None

    shadow_frac = None
    if stage_path.is_file() and uniform:
        stage = cv2.imread(str(stage_path), cv2.IMREAD_COLOR)
        if stage is not None:
            stage = cv2.resize(stage, (width, height), interpolation=cv2.INTER_AREA)
            stage_l, _ = lab_of(stage)
            outside = product_bin == 0
            border = np.zeros_like(outside)
            band = max(8, int(min(height, width) * 0.05))
            border[:band, :] = True
            border[-band:, :] = True
            border[:, :band] = True
            border[:, -band:] = True
            reference = border & outside
            if reference.any():
                paper = float(np.median(stage_l[reference]))
                residual = outside & (stage_l < paper - 10.0)
                shadow_frac = float(residual.sum()) / max(1, int(outside.sum()))

    identity_pass = (
        identity["id_pixels"] > 0
        and identity["id_max"] <= 10
        and identity["id_mae"] <= 2.0
        and identity["id_frac_gt8"] <= 0.002
    )
    return {
        "name": item_dir.name,
        "id_mae": identity["id_mae"],
        "id_max": identity["id_max"],
        "id_frac_gt8": identity["id_frac_gt8"],
        "id_pixels": identity["id_pixels"],
        "identity_pass": identity_pass,
        "white_hole_frac": round(white_hole, 6),
        "rail_px": rail_px,
        "shadow_frac": None if shadow_frac is None else round(shadow_frac, 6),
        "uniform": uniform,
        "mask_coverage": round(float(product_bin.mean()), 6),
        "error": None,
    }


def summarise(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r.get("error")]
    identity_pass = all(r["identity_pass"] for r in ok) if ok else False
    quality = 0.0
    if ok:
        parts = []
        for r in ok:
            parts.append(r["white_hole_frac"] * 100.0)
            parts.append(r["rail_px"] / max(1, r["id_pixels"]) * 100.0)
            if r["shadow_frac"] is not None:
                parts.append(r["shadow_frac"] * 100.0)
        quality = float(np.mean(parts))
    return {
        "items": len(rows),
        "errors": sum(1 for r in rows if r.get("error")),
        "identity_pass": identity_pass,
        "identity_fail_items": [r["name"] for r in ok if not r["identity_pass"]],
        "quality_score_lower_is_better": round(quality, 4),
        "mean_white_hole_frac": round(float(np.mean([r["white_hole_frac"] for r in ok])), 6) if ok else None,
        "total_rail_px": int(sum(r["rail_px"] for r in ok)),
        "mean_shadow_frac": round(float(np.mean([r["shadow_frac"] for r in ok if r["shadow_frac"] is not None])), 6) if any(r["shadow_frac"] is not None for r in ok) else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="batch output folder")
    parser.add_argument("--state", default=None, help="explicit job state folder")
    parser.add_argument("--label", default=None)
    args = parser.parse_args()

    out_dir = Path(args.out).resolve()
    state = find_state(out_dir, args.state)
    rows = [eval_item(item) for item in sorted(state.iterdir()) if item.is_dir()]
    summary = summarise(rows)
    summary["label"] = args.label or out_dir.name
    summary["state"] = str(state)

    report_dir = out_dir / "eval"
    report_dir.mkdir(parents=True, exist_ok=True)
    with (report_dir / "eval.csv").open("w", newline="", encoding="utf-8") as handle:
        fields = [
            "name", "identity_pass", "id_mae", "id_max", "id_frac_gt8", "id_pixels",
            "white_hole_frac", "rail_px", "shadow_frac", "uniform", "mask_coverage", "error",
        ]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key) for key in fields})
    (report_dir / "eval.json").write_text(
        json.dumps({"summary": summary, "items": rows}, indent=2), encoding="utf-8"
    )

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
