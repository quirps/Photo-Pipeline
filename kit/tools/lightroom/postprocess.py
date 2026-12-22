import csv
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(os.environ.get("LIGHTROOM_WORKDIR") or Path(__file__).resolve().parent)
ORIG_DIR = ROOT / "out" / "orig"
MASK_DIR = ROOT / "out" / "mask"
CUTOUT_DIR = ROOT / "out" / "cutout"
WHITE_DIR = ROOT / "out" / "white"
PREVIEW_OUT = ROOT / "out" / "preview"
JOB_ID = "lightroom-ai-preview"
PREVIEW_DIM = 1600

ARTIFACT_NAMES = [
    "product-auto.png",
    "product.png",
    "lasso.png",
    "stage.png",
    "cutout.png",
    "diff.png",
    "masks.png",
    "outline.png",
    "lasso-diff.png",
    "stage-preview.jpg",
    "original-preview.jpg",
    "diff-preview.jpg",
    "masks-preview.jpg",
]

# Lightroom renders the background mask as white-on-black, but tone mapping
# keeps the matte below pure white. Normalize using robust black/white points,
# then suppress residual low-alpha shadow at the bottom/corners.
WHITE_PCT = 99.0
BLACK_PCT = 2.0
ALPHA_FLOOR = 0.35


def find_by_stem(folder: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if not folder.exists():
        return found
    for p in sorted(folder.iterdir()):
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
            found[p.stem] = p
    return found


def make_alpha(mask_path: Path, size: tuple[int, int]) -> np.ndarray:
    mask = Image.open(mask_path).convert("L")
    if mask.size != size:
        mask = mask.resize(size, Image.Resampling.LANCZOS)
    g = np.asarray(mask, dtype=np.float32) / 255.0

    wht = float(np.percentile(g, WHITE_PCT))
    blk = float(np.percentile(g, BLACK_PCT))
    if wht - blk < 0.2:
        wht, blk = 0.85, 0.15

    subject = 1.0 - g
    alpha = np.clip((subject - (1.0 - wht)) / (wht - blk), 0.0, 1.0)
    alpha = np.clip((alpha - ALPHA_FLOOR) / (1.0 - ALPHA_FLOOR), 0.0, 1.0)
    return alpha


def resize_max(im: Image.Image, max_dim: int = PREVIEW_DIM) -> Image.Image:
    out = im.copy()
    out.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    return out


def make_cutout(orig_path: Path, mask_path: Path, dst_path: Path, white_path: Path) -> tuple[tuple[int, int], float]:
    orig = Image.open(orig_path).convert("RGB")
    alpha = make_alpha(mask_path, orig.size)

    rgba = np.empty((orig.size[1], orig.size[0], 4), dtype=np.uint8)
    rgba[..., :3] = np.asarray(orig, dtype=np.uint8)
    rgba[..., 3] = (alpha * 255.0 + 0.5).astype(np.uint8)

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(dst_path, optimize=True)

    white_path.parent.mkdir(parents=True, exist_ok=True)
    cut = Image.fromarray(rgba, mode="RGBA")
    bg = Image.new("RGBA", cut.size, (255, 255, 255, 255))
    comp = Image.alpha_composite(bg, cut).convert("RGB")
    comp.save(white_path, quality=95, subsampling=0)

    opaque = float((alpha >= 0.5).mean())
    return orig.size, opaque


def make_contact_sheet(items: list[tuple[str, Path]], dst: Path) -> None:
    if not items:
        return
    cols = 2
    rows = (len(items) + 1) // 2
    cell_w, cell_h = 730, 760
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    for i, (stem, path) in enumerate(items):
        im = Image.open(path).convert("RGB")
        im.thumbnail((700, 700), Image.Resampling.LANCZOS)
        x = (i % cols) * cell_w + (cell_w - im.width) // 2
        y = (i // cols) * cell_h + 10
        sheet.paste(im, (x, y))
        draw.text(((i % cols) * cell_w + 15, (i // cols) * cell_h + cell_h - 30), stem, fill=(0, 0, 0))
    sheet.save(dst, quality=92)


def write_preview_item(state_dir: Path, item_id: str, order: int, orig_path: Path, white_path: Path, cutout_path: Path, mask_path: Path) -> dict:
    item_dir = state_dir / item_id
    item_dir.mkdir(parents=True, exist_ok=True)

    orig = Image.open(orig_path).convert("RGB")
    white = Image.open(white_path).convert("RGB")
    mask = Image.open(mask_path).convert("L")
    if mask.size != orig.size:
        mask = mask.resize(orig.size, Image.Resampling.LANCZOS)

    orig_pv = resize_max(orig)
    white_pv = resize_max(white)
    pw, ph = orig_pv.size

    orig_pv.save(item_dir / "original-preview.jpg", quality=88)
    white_pv.save(item_dir / "stage-preview.jpg", quality=88)

    alpha_pv = make_alpha(mask_path, orig.size)
    alpha_img = Image.fromarray((alpha_pv * 255.0 + 0.5).astype(np.uint8), mode="L")
    if alpha_img.size != (pw, ph):
        alpha_img = alpha_img.resize((pw, ph), Image.Resampling.LANCZOS)
    a = np.asarray(alpha_img, dtype=np.float32) / 255.0

    # Masks tab: product in orange, removed area in blue.
    mask_rgb = np.zeros((ph, pw, 3), dtype=np.uint8)
    mask_rgb[..., 0] = np.clip(255 * a + 30 * (1 - a), 0, 255).astype(np.uint8)
    mask_rgb[..., 1] = np.clip(140 * a + 80 * (1 - a), 0, 255).astype(np.uint8)
    mask_rgb[..., 2] = np.clip(255 * (1 - a), 0, 255).astype(np.uint8)
    Image.fromarray(mask_rgb, mode="RGB").save(item_dir / "masks-preview.jpg", quality=88)

    # Diff tab: changed pixels in red over a dimmed original.
    og = np.asarray(orig_pv.convert("L"), dtype=np.int16)
    wg = np.asarray(white_pv.convert("L"), dtype=np.int16)
    changed = np.abs(og - wg) > 15
    dim = (og * 0.35).astype(np.uint8)
    diff_rgb = np.stack([dim, dim, dim], axis=-1)
    diff_rgb[changed] = (255, 40, 40)
    Image.fromarray(diff_rgb, mode="RGB").save(item_dir / "diff-preview.jpg", quality=88)

    # Outline tab: green product outline, red changed pixels inside the product.
    prod = a >= 0.5
    up = np.roll(prod, 1, axis=0)
    down = np.roll(prod, -1, axis=0)
    left = np.roll(prod, 1, axis=1)
    right = np.roll(prod, -1, axis=1)
    edge = prod & ~(up & down & left & right)
    changed_inside = changed & prod
    outline = np.zeros((ph, pw, 4), dtype=np.uint8)
    outline[edge] = (0, 255, 0, 255)
    outline[changed_inside] = (255, 0, 0, 255)
    Image.fromarray(outline, mode="RGBA").save(item_dir / "outline.png")

    meta = {
        "id": item_id,
        "order": order,
        "source": str(orig_path),
        "source_rel": orig_path.name,
        "source_mtime": orig_path.stat().st_mtime,
        "source_mtime_iso": datetime.fromtimestamp(orig_path.stat().st_mtime, timezone.utc).isoformat(),
        "output": str(white_path),
        "output_name": white_path.name,
        "output_mtime": white_path.stat().st_mtime,
        "status": "ok",
        "error": None,
        "mask_source": "lightroom-ai-background",
        "lasso_info": {},
        "background": {"mode": "white"},
        "params": {"backend": "lightroom-ai"},
        "metrics": {"lasso_diff_score": 0.0, "lasso_diff_level": "none"},
        "rule": {},
        "hard_gate": {},
        "assessment": {"level": "ok", "ok": True, "alerts": [], "needs_review": False},
        "edits": {"strokes": [], "regions": []},
        "accepted": False,
        "artifacts": list(ARTIFACT_NAMES),
    }
    (item_dir / "result.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def source_folder_label() -> str:
    paths_file = ROOT / "paths.txt"
    if paths_file.exists():
        for line in paths_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return str(Path(line).parent)
    return str(ROOT)


def build_preview_job(white_files: list[tuple[str, Path]]) -> None:
    state_dir = PREVIEW_OUT / ".bgremover" / JOB_ID
    if state_dir.exists():
        shutil.rmtree(state_dir, ignore_errors=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    PREVIEW_OUT.mkdir(parents=True, exist_ok=True)

    items_meta = []
    for index, (stem, white_path) in enumerate(white_files, 1):
        orig_path = find_by_stem(ORIG_DIR).get(stem)
        mask_path = find_by_stem(MASK_DIR).get(stem)
        cutout_path = CUTOUT_DIR / f"{stem}.png"
        if not (orig_path and mask_path and cutout_path.exists()):
            continue
        item_id = f"{index:05d}-{stem}"
        meta = write_preview_item(state_dir, item_id, index, orig_path, white_path, cutout_path, mask_path)
        items_meta.append(meta)

    now = datetime.now(timezone.utc).isoformat()
    manifest = {
        "job_id": JOB_ID,
        "created": now,
        "finished": now,
        "input": source_folder_label(),
        "out": str(PREVIEW_OUT),
        "state_root": str(state_dir),
        "total": len(items_meta),
        "items": items_meta,
    }
    (state_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    csv_path = PREVIEW_OUT / "bgremover-manifest.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["order", "source", "output", "status", "lasso_score", "lasso_level", "error"])
        for meta in items_meta:
            writer.writerow([meta["order"], meta["source_rel"], meta["output_name"], "ok", 0.0, "none", ""])
    print(f"Preview job: {JOB_ID} ({len(items_meta)} item(s)) -> {state_dir}")


def main() -> int:
    origs = find_by_stem(ORIG_DIR)
    masks = find_by_stem(MASK_DIR)
    if not origs and not masks:
        print(f"No renders found in {ROOT / 'out'}. Run the Lightroom plugin first.")
        return 1

    CUTOUT_DIR.mkdir(parents=True, exist_ok=True)
    WHITE_DIR.mkdir(parents=True, exist_ok=True)
    ok = 0
    failed = []
    white_files = []
    for stem, orig_path in origs.items():
        mask_path = masks.get(stem)
        if not mask_path:
            failed.append((stem, "missing mask"))
            print(f"[SKIP] {stem}: missing mask")
            continue
        try:
            dst = CUTOUT_DIR / f"{stem}.png"
            white_path = WHITE_DIR / f"{stem}_white.jpg"
            if dst.exists() and dst.stat().st_size > 0 and white_path.exists() and white_path.stat().st_size > 0:
                ok += 1
                white_files.append((stem, white_path))
                print(f"[SKIP] {stem}: cutout/white already exists")
                continue
            size, opaque = make_cutout(orig_path, mask_path, dst, white_path)
            ok += 1
            white_files.append((stem, white_path))
            print(f"[OK]   {stem} -> {dst.name} + {white_path.name}  {size[0]}x{size[1]}  subject={opaque * 100:.1f}%")
        except Exception as exc:
            failed.append((stem, str(exc)))
            print(f"[FAIL] {stem}: {exc}")

    if white_files:
        sheet = WHITE_DIR / "contact_sheet.jpg"
        make_contact_sheet(white_files, sheet)
        print(f"Contact sheet: {sheet}")
        build_preview_job(white_files)

    print(f"\nDone: {ok} cutout(s), {len(failed)} failed -> {CUTOUT_DIR} / {WHITE_DIR}")
    if failed:
        for stem, err in failed:
            print(f"  {stem}: {err}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
