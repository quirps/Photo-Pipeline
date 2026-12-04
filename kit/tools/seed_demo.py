#!/usr/bin/env python3
"""Seed a demo batch that exercises the review and verify states."""

import json
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import stage as S  # noqa: E402
from cleanup import make_diff  # noqa: E402

SOURCES = {
    "box": ROOT / "cleanup" / "20261120_1625_IMG_0117",
    "wide": ROOT / "cleanup" / "20261120_1625_IMG_0119",
    "close": ROOT / "cleanup" / "20261120_1625_IMG_0114",
    "cable": ROOT / "cleanup" / "20261120_1625_IMG_0115",
}
DEMO = ROOT / "demo" / "cleanup"
STORAGE = ROOT / "demo" / "storage"


def save_png(path: Path, image: np.ndarray) -> None:
    if not cv2.imwrite(str(path), image):
        raise RuntimeError(f"cannot write {path}")


def save_preview(path: Path, image: np.ndarray, size: int = 1600, quality: int = 86) -> None:
    height, width = image.shape[:2]
    scale = min(1.0, size / max(height, width))
    if scale < 1.0:
        image = cv2.resize(
            image, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA
        )
    if image.ndim == 3 and image.shape[2] == 4:
        image = cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    ok, buffer = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError(f"cannot encode {path}")
    path.write_bytes(buffer.tobytes())


def lasso_from_outline(directory: Path, shape: tuple[int, int]) -> np.ndarray:
    outline = cv2.imread(str(directory / "outline.png"), cv2.IMREAD_UNCHANGED)
    if outline is None:
        raise RuntimeError("outline.png missing; run the stage batch first")
    if outline.shape[1] != shape[1] or outline.shape[0] != shape[0]:
        outline = cv2.resize(outline, (shape[1], shape[0]), interpolation=cv2.INTER_NEAREST)
    alpha = outline[:, :, 3]
    contours, _ = cv2.findContours(
        (alpha > 0).astype(np.uint8) * 255, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    lasso = np.zeros(shape, np.uint8)
    cv2.drawContours(lasso, contours, -1, 255, thickness=cv2.FILLED)
    return lasso


def erase(clean: np.ndarray, mask: np.ndarray, rect: tuple[int, int, int, int], amount: int) -> None:
    x, y, w, h = rect
    patch = clean[y:y + h, x:x + w]
    patch[:] = np.clip(patch.astype(np.int16) - amount, 0, 255).astype(np.uint8)


def noise_patch(clean: np.ndarray, rect: tuple[int, int, int, int], amount: int) -> None:
    x, y, w, h = rect
    rng = np.random.default_rng(7)
    noise = rng.integers(-amount, amount + 1, size=(h, w, 3), dtype=np.int16)
    patch = clean[y:y + h, x:x + w].astype(np.int16) + noise
    clean[y:y + h, x:x + w] = np.clip(patch, 0, 255).astype(np.uint8)


def tape(img: np.ndarray, x: int, y: int, w: int, h: int) -> None:
    cv2.rectangle(img, (x, y), (x + w, y + h), (170, 105, 45), thickness=cv2.FILLED)


def pick_points(lasso: np.ndarray, count: int) -> list[tuple[int, int]]:
    edge = cv2.morphologyEx(lasso, cv2.MORPH_GRADIENT, np.ones((9, 9), np.uint8))
    ys, xs = np.nonzero(edge)
    rng = np.random.default_rng(3)
    picks = rng.choice(len(ys), size=min(count, len(ys)), replace=False)
    return [(int(xs[i]), int(ys[i])) for i in picks]


BASE_CACHE: dict[str, dict] = {}


def base_frames(base: str) -> dict:
    if base in BASE_CACHE:
        return BASE_CACHE[base]
    data = json.loads((SOURCES[base] / "result.json").read_text(encoding="utf-8"))
    image = cv2.imread(str(data.get("input") or ""))
    if image is None:
        raise RuntimeError(f"cannot read base source for {base}: {data.get('input')}")
    result = S.stage_image(image)
    BASE_CACHE[base] = result
    return result


def build(item_id: str, stem: str, base: str, created: datetime, mutate, llm: dict, note: str) -> dict:
    directory = DEMO / item_id
    directory.mkdir(parents=True, exist_ok=True)
    base_result = base_frames(base)
    original = base_result["original"].copy()
    cleaned = base_result["cleaned"].copy()
    lasso = base_result["lasso"].copy()
    product = base_result["product"].copy()
    context = {"original": original, "cleaned": cleaned, "lasso": lasso, "product": product}
    if mutate:
        mutate(context)
    original, cleaned = context["original"], context["cleaned"]
    lasso, product = context["lasso"], context["product"]
    diff = cv2.absdiff(original, cleaned)
    diff_gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
    removed = np.where((product == 0) & (diff_gray > 10), 255, 0).astype(np.uint8)
    metrics = S._metrics(original, cleaned, product, removed, lasso)
    rule = S.stage_rule(metrics)
    heat, _ = make_diff(original, cleaned)
    masks = S.make_stage_vis(original, product, removed, lasso)
    outline = S.make_lasso_outline(original.shape, lasso)
    lasso_diff = S.make_lasso_diff_vis(original.shape, S._lasso_diff_mask(diff, lasso))

    save_png(directory / "original.png", original)
    save_png(directory / "cleaned.png", cleaned)
    save_png(directory / "diff.png", heat)
    save_png(directory / "masks.png", masks)
    save_png(directory / "outline.png", outline)
    save_png(directory / "lasso_diff.png", lasso_diff)
    save_preview(directory / "original-preview.jpg", original)
    save_preview(directory / "cleaned-preview.jpg", cleaned)
    save_preview(directory / "diff-preview.jpg", heat)
    save_preview(directory / "masks-preview.jpg", masks)

    item = {
        "id": item_id,
        "stem": stem,
        "input": f"demo/{stem}.JPG",
        "created": created.isoformat(),
        "mode": "stage",
        "mask_source": "rembg",
        "stage_info": {
            "mode": "primary",
            "components": 1,
            "coverage": metrics["product_coverage"],
            "largest_candidate": metrics["product_coverage"],
            "lasso_coverage": round(float((lasso > 0).mean()), 6),
            "source": "rembg",
            "note": note,
        },
        "params": {
            "mode": "stage",
            "backend": "auto",
            "dilate": 2,
            "feather": 1.5,
            "spec": S.SPEC.strip(),
        },
        "metrics": metrics,
        "rule": rule,
        "llm_judge": llm,
    }
    (directory / "result.json").write_text(json.dumps(item, indent=2), encoding="utf-8")
    return item


def llm(verdict: str, reasons: list[str]) -> dict:
    return {
        "status": "ok",
        "profile": "deepseek",
        "provider": "deepseek",
        "model": "deepseek-flash",
        "verdict": verdict,
        "object_preserved": verdict == "pass",
        "defects_repaired": verdict == "pass",
        "new_artifacts": verdict == "fail",
        "reasons": reasons,
        "judged_at": datetime.now(timezone.utc).isoformat(),
    }


def main() -> int:
    if not SOURCES["box"].is_dir():
        print("stage batch missing; run tools/batch_test.py first", file=sys.stderr)
        return 1
    if DEMO.exists():
        shutil.rmtree(DEMO)
    DEMO.mkdir(parents=True)
    STORAGE.mkdir(parents=True, exist_ok=True)

    start = datetime.now(timezone.utc) - timedelta(hours=2)
    specs: list[tuple] = []

    def tiny(context):
        cleaned = context["cleaned"]
        product = context["product"]
        lasso = context["lasso"]
        ring = (cv2.dilate(product, S._ellipse(14)) > 0) & (product == 0) & (lasso > 0)
        ys, xs = np.nonzero(ring)
        rng = np.random.default_rng(3)
        picks = rng.choice(len(xs), size=min(60, len(xs)), replace=False)
        for pick in picks:
            x, y = int(xs[pick]), int(ys[pick])
            cv2.circle(cleaned, (x, y), 2, (200, 200, 200), thickness=-1)

    def visible(context):
        x, y, w, h = cv2.boundingRect((context["product"] > 0).astype(np.uint8))
        erase(context["cleaned"], context["lasso"], (x + w // 2 - 45, y + h // 2 - 30, 90, 60), 70)
        noise_patch(context["cleaned"], (x + w // 2 - 20, y + h // 2 - 15, 40, 30), 18)

    def clutter(context):
        h, w = context["cleaned"].shape[:2]
        tape(context["original"], int(w * 0.72), int(h * 0.62), 120, 26)
        tape(context["cleaned"], int(w * 0.72), int(h * 0.62), 120, 26)
        tape(context["cleaned"], int(w * 0.78), int(h * 0.30), 80, 22)
        cv2.rectangle(context["cleaned"], (0, int(h * 0.9)), (w, h), (150, 150, 150), thickness=cv2.FILLED)

    def wide_lasso(context):
        product = context["product"]
        wide = cv2.dilate(product, S._ellipse(55))
        context["cleaned"][wide > 0] = context["original"][wide > 0]
        context["lasso"] = cv2.dilate(context["lasso"], S._ellipse(55))
        context["product"] = wide

    def seam(context):
        h, w = context["cleaned"].shape[:2]
        split = int(w * 0.72)
        band = context["cleaned"][:, split:]
        context["cleaned"][:, split:] = np.clip(band.astype(np.int16) - 70, 0, 255).astype(np.uint8)

    specs.append(("DEMO-01-clean", "DEMO 01 clean box", "box", None, llm("pass", ["Clean pass, nothing to inspect."]), "Baseline pass."))
    specs.append(("DEMO-02-edge-blend", "DEMO 02 tiny lasso diff", "box", tiny, llm("pass", ["Tiny boundary blend only."]), "Small Lasso Threshold Diff."))
    specs.append(("DEMO-03-product-change", "DEMO 03 product changed", "box", visible, llm("fail", ["Port area looks altered inside the product."]), "Product pixels changed."))
    specs.append(("DEMO-04-clutter", "DEMO 04 leftover clutter", "wide", clutter, llm("fail", ["Blue tape and a shadow band remain."]), "Background clutter kept."))
    specs.append(("DEMO-05-wide-lasso", "DEMO 05 lasso too wide", "box", wide_lasso, llm("review", ["A prop sits inside the lasso."]), "Lasso includes a tape strip."))
    specs.append(("DEMO-06-judge-conflict", "DEMO 06 judge conflict", "cable", None, llm("fail", ["Cable reads as a second object.", "Tape fragments remain on the right."]), "Rule pass, model fail."))
    specs.append(("DEMO-07-seam", "DEMO 07 background seam", "wide", seam, llm("fail", ["Visible brightness step in the background."]), "Seam band."))
    specs.append(("DEMO-08-clean-close", "DEMO 08 clean close-up", "close", None, llm("pass", ["Clean close-up."]), "Baseline pass, small frame."))

    items = []
    for index, (item_id, stem, base, mutate, judge, note) in enumerate(specs):
        created = start + timedelta(minutes=index * 7)
        items.append(build(item_id, stem, base, created, mutate, judge, note))
        print(f"[seed] {stem}")

    pass_count = sum(1 for item in items if item["rule"]["verdict"] == "pass")
    fail_count = sum(1 for item in items if item["rule"]["verdict"] == "fail")
    llm_pass = sum(1 for item in items if item["llm_judge"]["verdict"] == "pass")
    llm_fail = sum(1 for item in items if item["llm_judge"]["verdict"] == "fail")
    summary = {
        "created": items[-1]["created"],
        "input": str(ROOT / "demo"),
        "out": str(DEMO),
        "total": len(items),
        "pass": pass_count,
        "fail": fail_count,
        "no_defects": 0,
        "errors": 0,
        "llm_pass": llm_pass,
        "llm_fail": llm_fail,
        "llm_review": len(items) - llm_pass - llm_fail,
        "llm_error": 0,
        "elapsed_seconds": 0,
        "items": [
            {"id": item["id"], "stem": item["stem"], "rule": item["rule"]["verdict"], "llm": item["llm_judge"]["verdict"]}
            for item in items
        ],
    }
    (DEMO / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    for name, source in (("demo-focus-sharp", "20261120_1625_IMG_0117"), ("demo-focus-soft", "20261120_1629_IMG_0045")):
        target = STORAGE / (name + ".JPG")
        if not target.exists():
            shutil.copyfile(ROOT / "photos" / (source + ".JPG"), target)

    print(f"[seed] wrote {len(items)} items to {DEMO}")
    print(f"[seed] rule pass={pass_count} fail={fail_count}; llm pass={llm_pass} fail={llm_fail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
