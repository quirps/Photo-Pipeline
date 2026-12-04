import argparse
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from cleanup import CleanupError, cleanup_image
from judge import config as judge_config
from judge import judge_item
from stage import stage_image

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
PREVIEW_DIM = 1600


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path: Path, data: dict) -> None:
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    for _ in range(8):
        try:
            os.replace(temp, path)
            return
        except OSError:
            time.sleep(0.1)
    temp.unlink(missing_ok=True)
    raise OSError(f"could not write {path}")


def save_png(path: Path, image) -> None:
    if not cv2.imwrite(str(path), image):
        raise OSError(f"could not write {path}")


def save_preview(path: Path, image, max_dim: int = PREVIEW_DIM, quality: int = 88) -> None:
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest > max_dim:
        scale = max_dim / longest
        image = cv2.resize(
            image,
            (int(width * scale), int(height * scale)),
            interpolation=cv2.INTER_AREA,
        )
    if not cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, quality]):
        raise OSError(f"could not write {path}")


def unique_id(stem: str, used: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "item"
    base = base[:60]
    if base not in used:
        used.add(base)
        return base
    index = 2
    while f"{base}-{index}" in used:
        index += 1
    item = f"{base}-{index}"
    used.add(item)
    return item


def find_mask(folder: Path | None, stem: str) -> Path | None:
    if folder is None:
        return None
    for ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
        candidate = folder / (stem + ext)
        if candidate.is_file():
            return candidate
    return None


def collect_images(input_dir: Path) -> list[Path]:
    return sorted(
        path
        for path in input_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_EXTS
    )


def save_result(item_dir: Path, result: dict) -> None:
    save_png(item_dir / "original.png", result["original"])
    save_png(item_dir / "cleaned.png", result["cleaned"])
    save_png(item_dir / "diff.png", result["diff"])
    save_png(item_dir / "masks.png", result["masks"])
    save_png(item_dir / "outline.png", result["outline"])
    save_png(item_dir / "lasso_diff.png", result["lasso_diff"])
    save_preview(item_dir / "original-preview.jpg", result["original"])
    save_preview(item_dir / "cleaned-preview.jpg", result["cleaned"])
    save_preview(item_dir / "diff-preview.jpg", result["diff"])
    save_preview(item_dir / "masks-preview.jpg", result["masks"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Run cleanup over a folder of photos.")
    parser.add_argument("--input", required=True, help="Folder of photos.")
    parser.add_argument("--out", default=None, help="Output folder. Defaults to PIPELINE_CLEANUP_ROOT or ROOT/cleanup.")
    parser.add_argument("--masks", default=None, help="Optional folder of object masks named <stem>.png.")
    parser.add_argument("--defects", default=None, help="Optional folder of defect masks named <stem>.png.")
    parser.add_argument("--limit", type=int, default=0, help="Process at most N photos.")
    parser.add_argument("--backend", choices=["auto", "rembg", "grabcut"], default="auto")
    parser.add_argument("--object-dilate", type=int, default=4)
    parser.add_argument("--feather", type=float, default=2.0)
    parser.add_argument("--defect-min", type=float, default=20.0)
    parser.add_argument("--defect-max", type=float, default=80.0)
    parser.add_argument("--defect-scale", type=int, default=9)
    parser.add_argument("--inpaint", choices=["telea", "ns"], default="telea")
    parser.add_argument("--inpaint-radius", type=int, default=3)
    parser.add_argument("--judge", choices=["auto", "rule", "llm"], default="auto")
    parser.add_argument(
        "--mode",
        choices=["defect", "stage"],
        default="defect",
        help="defect: speck cleanup. stage: closed-geometry product staging with uniform background.",
    )
    args = parser.parse_args()

    input_dir = Path(args.input).expanduser().resolve()
    if not input_dir.is_dir():
        parser.error(f"input folder not found: {input_dir}")

    masks_dir = Path(args.masks).expanduser().resolve() if args.masks else None
    defects_dir = Path(args.defects).expanduser().resolve() if args.defects else None
    if masks_dir is not None and not masks_dir.is_dir():
        parser.error(f"mask folder not found: {masks_dir}")
    if defects_dir is not None and not defects_dir.is_dir():
        parser.error(f"defect folder not found: {defects_dir}")

    out_root = (
        Path(args.out).expanduser().resolve()
        if args.out
        else Path(
            os.environ.get("PIPELINE_CLEANUP_ROOT", str(ROOT / "cleanup"))
        ).expanduser().resolve()
    )
    out_root.mkdir(parents=True, exist_ok=True)

    paths = collect_images(input_dir)
    if args.limit > 0:
        paths = paths[: args.limit]
    if not paths:
        print(f"[batch] no images found in {input_dir}")
        return 2

    cfg = judge_config()
    judge_mode = args.judge
    if judge_mode == "auto":
        judge_mode = "llm" if cfg["ready"] else "rule"
    if judge_mode == "llm" and not cfg["ready"]:
        print(f"[batch] LLM judge not configured: {cfg['reason']}")
        print("[batch] Falling back to rule checks.")
        judge_mode = "rule"

    print(f"[batch] input  {input_dir}")
    print(f"[batch] output {out_root}")
    print(f"[batch] photos {len(paths)}")
    if judge_mode == "llm":
        print(f"[batch] judge  llm ({cfg['provider']} / {cfg['model']})")
    else:
        print("[batch] judge  rule only")
    if args.backend in ("auto", "rembg") and masks_dir is None:
        print("[batch] first rembg run may download U2Net and take a minute")

    used: set[str] = set()
    summary = {
        "created": now(),
        "input": str(input_dir),
        "out": str(out_root),
        "total": len(paths),
        "pass": 0,
        "fail": 0,
        "no_defects": 0,
        "errors": 0,
        "llm_pass": 0,
        "llm_fail": 0,
        "llm_review": 0,
        "llm_error": 0,
        "items": [],
    }
    started = time.time()

    for index, path in enumerate(paths, 1):
        item_id = unique_id(path.stem, used)
        item_dir = out_root / item_id
        if item_dir.exists():
            shutil.rmtree(item_dir)
        item_dir.mkdir(parents=True)

        try:
            image = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if image is None:
                raise CleanupError("cannot decode image")

            if args.mode == "stage":
                result = stage_image(
                    image,
                    mask_path=find_mask(masks_dir, path.stem),
                    backend=args.backend,
                    dilate=args.object_dilate,
                    feather=max(0.8, float(args.feather)),
                )
            else:
                result = cleanup_image(
                    image,
                    mask_path=find_mask(masks_dir, path.stem),
                    defect_path=find_mask(defects_dir, path.stem),
                    backend=args.backend,
                    object_dilate=args.object_dilate,
                    feather=args.feather,
                    defect_min=args.defect_min,
                    defect_max=args.defect_max,
                    defect_scale=args.defect_scale,
                    inpaint_method=args.inpaint,
                    inpaint_radius=args.inpaint_radius,
                )
            save_result(item_dir, result)

            data = {
                "id": item_id,
                "stem": path.stem,
                "input": str(path),
                "created": now(),
                "mask_source": result["mask_source"],
                "mode": args.mode,
                "defect_info": result.get("defect_info", {}),
                "stage_info": result.get("lasso_info", {}),
                "params": result["params"],
                "metrics": result["metrics"],
                "rule": result["rule"],
                "artifacts": [
                    "original.png",
                    "cleaned.png",
                    "diff.png",
                    "masks.png",
                    "outline.png",
                    "lasso_diff.png",
                    "original-preview.jpg",
                    "cleaned-preview.jpg",
                    "diff-preview.jpg",
                    "masks-preview.jpg",
                ],
            }
            atomic_json(item_dir / "result.json", data)

            if judge_mode == "llm":
                print(f"[{index}/{len(paths)}] {path.name} judging with {cfg['provider']} ...")
                data["llm_judge"] = judge_item(item_dir)
                atomic_json(item_dir / "result.json", data)

            verdict = data["rule"]["verdict"]
            if verdict == "pass":
                summary["pass"] += 1
            elif verdict == "no_defects":
                summary["no_defects"] += 1
            else:
                summary["fail"] += 1

            llm = data.get("llm_judge") or {}
            llm_verdict = llm.get("verdict", "-")
            if llm.get("status") == "ok":
                if llm_verdict == "pass":
                    summary["llm_pass"] += 1
                elif llm_verdict == "fail":
                    summary["llm_fail"] += 1
                else:
                    summary["llm_review"] += 1
            elif llm.get("status") == "error":
                summary["llm_error"] += 1

            summary["items"].append(
                {
                    "id": item_id,
                    "stem": path.stem,
                    "rule": verdict,
                    "llm": llm_verdict if llm.get("status") == "ok" else llm.get("status"),
                }
            )
            metrics = data["metrics"]
            if args.mode == "stage":
                print(
                    f"[{index}/{len(paths)}] {path.name} rule={verdict} llm={llm_verdict} "
                    f"product={metrics['product_coverage'] * 100:.1f}% "
                    f"removed={metrics['removed_fraction'] * 100:.1f}% "
                    f"bg_std={metrics['background_local_std']} mask={data['mask_source']}"
                )
            else:
                print(
                    f"[{index}/{len(paths)}] {path.name} rule={verdict} llm={llm_verdict} "
                    f"changed={metrics['changed_fraction'] * 100:.2f}% "
                    f"defects={metrics['defect_pixels']} mask={data['mask_source']}"
                )
        except Exception as exc:
            data = {
                "id": item_id,
                "stem": path.stem,
                "input": str(path),
                "created": now(),
                "error": str(exc),
            }
            atomic_json(item_dir / "result.json", data)
            summary["errors"] += 1
            summary["items"].append({"id": item_id, "stem": path.stem, "error": str(exc)})
            print(f"[{index}/{len(paths)}] {path.name} ERROR {exc}")

    summary["elapsed_seconds"] = round(time.time() - started, 1)
    atomic_json(out_root / "summary.json", summary)

    print(
        f"[batch] done pass={summary['pass']} fail={summary['fail']} "
        f"no_defects={summary['no_defects']} errors={summary['errors']} "
        f"in {summary['elapsed_seconds']}s"
    )
    if judge_mode == "llm":
        print(
            f"[batch] llm pass={summary['llm_pass']} fail={summary['llm_fail']} "
            f"review={summary['llm_review']} error={summary['llm_error']}"
        )
    print(f"[batch] results {out_root}")
    print("[batch] review  http://127.0.0.1:8787/review")
    return 0 if summary["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
