import os
import threading
from pathlib import Path
from typing import Any

import cv2
import numpy as np

MAX_PREVIEW = 1600
# rembg is on by default because the standalone background remover and the wash
# stages depend on it. Set PIPELINE_REMBG=0 to force the GrabCut fallback.
REMBG_ENABLED = os.environ.get("PIPELINE_REMBG", "1") != "0"
# Native-ish segmentation: thin legs and low-contrast surfaces need the detail.
REMBG_MAX_DIM = int(os.environ.get("BGR_MAX_DIM", "1600"))
GRABCUT_MAX_DIM = 512
GRABCUT_ITERS = 3
# BiRefNet keeps thin/low-contrast product intact and includes far less shadow
# than u2net. Override with BGR_MODEL.
REMBG_MODEL = os.environ.get("BGR_MODEL", "birefnet-general-lite")
_REMBG_SESSIONS: dict[str, object] = {}
_REMBG_LOCK = threading.Lock()
# Soft alpha (0-255, full frame) from the last rembg pass, before thresholding.
# The staging render can use it as a matte instead of a binary mask + blur.
SOFT_ALPHA: np.ndarray | None = None


class CleanupError(ValueError):
    pass


def _kernel(radius: int) -> np.ndarray:
    size = max(3, int(radius) * 2 + 1)
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def _to_binary(mask: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    width, height = size
    if mask.ndim == 3:
        mask = cv2.cvtColor(mask, cv2.COLOR_BGR2GRAY)
    if mask.shape[1] != width or mask.shape[0] != height:
        mask = cv2.resize(mask, (width, height), interpolation=cv2.INTER_NEAREST)
    return np.where(mask > 127, 255, 0).astype(np.uint8)


def fill_holes(mask: np.ndarray) -> np.ndarray:
    height, width = mask.shape[:2]
    flood = mask.copy()
    ff = np.zeros((height + 2, width + 2), np.uint8)
    cv2.floodFill(flood, ff, (0, 0), 255)
    holes = cv2.bitwise_not(flood)
    return cv2.bitwise_or(mask, holes)


def keep_components(mask: np.ndarray, min_area_fraction: float = 0.0005) -> np.ndarray:
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if count <= 1:
        return mask
    min_area = max(8, int(mask.size * min_area_fraction))
    keep = np.zeros(count, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= min_area
    if not keep.any():
        keep[1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))] = True
    return np.where(keep[labels], 255, 0).astype(np.uint8)


def _shrink_for_mask(
    image: np.ndarray, max_dim: int
) -> tuple[np.ndarray, tuple[int, int] | None]:
    """Downscale before a segmentation pass; return the image and the original size.

    GrabCut and rembg scale super-linearly with pixel count, so a 4000x4000
    frame can take minutes. A mask found at a smaller size and upscaled is a
    good enough seed for the full-resolution refinement that follows.
    """
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest <= max_dim:
        return image, None
    scale = max_dim / float(longest)
    size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA), (width, height)


def _grow_mask(mask: np.ndarray, size: tuple[int, int] | None) -> np.ndarray:
    if size is None:
        return mask
    return cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST)


def _grow_soft(mask: np.ndarray, size: tuple[int, int] | None) -> np.ndarray:
    if size is None:
        return mask
    return cv2.resize(mask, size, interpolation=cv2.INTER_LINEAR)


MASK_CACHE_DIR = os.environ.get("PIPELINE_MASK_CACHE", "")


def _mask_cache_path(image: np.ndarray, threshold: int) -> Path | None:
    if not MASK_CACHE_DIR:
        return None
    import hashlib

    h = hashlib.sha1()
    h.update(f"{REMBG_MODEL}|{REMBG_MAX_DIM}".encode())
    h.update(str(threshold).encode())
    h.update(str(image.shape).encode())
    h.update(image.tobytes())
    return Path(MASK_CACHE_DIR) / f"{h.hexdigest()}.npy"


def _rembg_mask(image: np.ndarray, threshold: int = 127) -> np.ndarray:
    global SOFT_ALPHA
    cache_path = _mask_cache_path(image, threshold)
    if cache_path is not None and cache_path.is_file():
        try:
            cached = np.load(str(cache_path))
            if cached.shape[:2] == image.shape[:2]:
                SOFT_ALPHA = cached.astype(np.uint8)
                return cached.astype(np.uint8)
        except Exception:  # noqa: BLE001 - corrupt cache falls back to the model
            pass
    # Cap OpenMP/onnxruntime threads so a large model doesn't allocate one
    # arena buffer set per core (a common BFCArena OOM on low-RAM hosts).
    os.environ.setdefault(
        "OMP_NUM_THREADS", os.environ.get("PIPELINE_REMBG_THREADS", "2")
    )
    from PIL import Image
    from rembg import new_session, remove

    with _REMBG_LOCK:
        session = _REMBG_SESSIONS.get(REMBG_MODEL)
        if session is None:
            session = new_session(REMBG_MODEL)
            _REMBG_SESSIONS[REMBG_MODEL] = session
    small, restore = _shrink_for_mask(image, REMBG_MAX_DIM)
    rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
    try:
        result = remove(Image.fromarray(rgb), session=session, only_mask=True)
    except Exception:  # noqa: BLE001 - OOM/runtime failure: retry once at half size
        with _REMBG_LOCK:
            _REMBG_SESSIONS.pop(REMBG_MODEL, None)
            session = new_session(REMBG_MODEL)
            _REMBG_SESSIONS[REMBG_MODEL] = session
        small, restore = _shrink_for_mask(image, max(512, REMBG_MAX_DIM // 2))
        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        result = remove(Image.fromarray(rgb), session=session, only_mask=True)
    mask = np.array(result)
    if mask.dtype != np.uint8:
        mask = np.clip(mask, 0, 255).astype(np.uint8)
    SOFT_ALPHA = _grow_soft(mask, restore)
    out = np.where(mask > int(threshold), 255, 0).astype(np.uint8)
    out = _grow_mask(out, restore)
    if cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            np.save(str(cache_path), out)
        except Exception:  # noqa: BLE001 - cache is best effort
            pass
    return out


def _grabcut_mask(image: np.ndarray) -> np.ndarray:
    small, restore = _shrink_for_mask(image, GRABCUT_MAX_DIM)
    height, width = small.shape[:2]
    mask = np.zeros((height, width), np.uint8)
    rect = (
        max(1, int(width * 0.04)),
        max(1, int(height * 0.04)),
        max(1, int(width * 0.92)),
        max(1, int(height * 0.92)),
    )
    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    cv2.grabCut(small, mask, rect, bgd, fgd, GRABCUT_ITERS, cv2.GC_INIT_WITH_RECT)
    out = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    return _grow_mask(out, restore)


def build_object_mask(
    image: np.ndarray,
    mask_path: str | Path | None = None,
    backend: str = "auto",
) -> tuple[np.ndarray, str]:
    height, width = image.shape[:2]
    if mask_path is not None:
        path = Path(mask_path)
        if not path.is_file():
            raise CleanupError(f"object mask not found: {path}")
        mask = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if mask is None:
            raise CleanupError(f"cannot read object mask: {path}")
        object_mask = _to_binary(mask, (width, height))
        source = "mask"
    elif backend == "none":
        object_mask = np.full((height, width), 255, np.uint8)
        source = "none"
    elif backend in ("auto", "rembg") and not REMBG_ENABLED:
        object_mask = _grabcut_mask(image)
        source = "grabcut"
    elif backend in ("auto", "rembg"):
        try:
            object_mask = _rembg_mask(image)
            source = "rembg"
        except ImportError as exc:
            if backend == "rembg":
                raise CleanupError("rembg is not installed") from exc
            object_mask = _grabcut_mask(image)
            source = "grabcut"
        except Exception as exc:
            if backend == "rembg":
                raise CleanupError(f"rembg failed: {exc}") from exc
            object_mask = _grabcut_mask(image)
            source = "grabcut"
    elif backend == "grabcut":
        object_mask = _grabcut_mask(image)
        source = "grabcut"
    else:
        raise CleanupError(f"unknown mask backend: {backend}")

    object_mask = fill_holes(object_mask)
    object_mask = cv2.morphologyEx(object_mask, cv2.MORPH_CLOSE, _kernel(2))
    object_mask = keep_components(object_mask)
    if not object_mask.any():
        raise CleanupError("object mask is empty")
    return object_mask, source


def protect_mask(object_mask: np.ndarray, radius: int = 4) -> np.ndarray:
    if radius <= 0:
        return object_mask.copy()
    return cv2.dilate(object_mask, _kernel(int(radius)))


def detect_defects(
    image: np.ndarray,
    object_mask: np.ndarray,
    protect: np.ndarray,
    min_threshold: float = 20.0,
    max_threshold: float = 80.0,
    scale: int = 9,
    dilate: int = 2,
    max_area_fraction: float = 0.004,
) -> tuple[np.ndarray, dict[str, Any]]:
    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    ksize = max(3, int(scale) | 1)
    median = cv2.medianBlur(gray, ksize)
    residual = cv2.absdiff(gray, median)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
    bright = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel)
    dark = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, kernel)
    blurred_color = cv2.GaussianBlur(image, (0, 0), 3)
    color_residual = np.max(cv2.absdiff(image, blurred_color), axis=2)
    response = np.maximum(residual, np.maximum(bright, dark))
    response = np.maximum(response, color_residual)

    background = protect == 0
    values = response[background]
    if values.size == 0:
        return np.zeros_like(object_mask), {"threshold": 0.0, "components": 0}

    noise = float(np.percentile(values, 99.0))
    threshold = max(float(min_threshold), noise * 2.0)
    threshold = min(threshold, float(max_threshold))
    candidates = np.where((response >= threshold) & background, 255, 0).astype(np.uint8)

    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidates, 8)
    max_area = max(64, int(width * height * max_area_fraction))
    out = np.zeros_like(object_mask)
    kept = 0
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area < 4 or area > max_area:
            continue
        component = labels == index
        if float(response[component].mean()) < threshold * 1.05:
            continue
        out[component] = 255
        kept += 1

    if dilate > 0:
        out = cv2.dilate(out, _kernel(dilate))
    out = cv2.bitwise_and(out, cv2.bitwise_not(protect))
    return out, {
        "threshold": round(threshold, 2),
        "components": kept,
        "max_area": max_area,
    }


def load_defect_mask(path: str | Path, size: tuple[int, int], protect: np.ndarray) -> np.ndarray:
    mask = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if mask is None:
        raise CleanupError(f"cannot read defect mask: {path}")
    mask = _to_binary(mask, size)
    return cv2.bitwise_and(mask, cv2.bitwise_not(protect))


def inpaint_defects(
    image: np.ndarray,
    defect_mask: np.ndarray,
    method: str = "telea",
    radius: int = 3,
) -> np.ndarray:
    if not defect_mask.any():
        return image.copy()
    flag = cv2.INPAINT_NS if method == "ns" else cv2.INPAINT_TELEA
    return cv2.inpaint(image, defect_mask, max(1, int(radius)), flag)


def composite_object(
    original: np.ndarray,
    cleaned: np.ndarray,
    protect: np.ndarray,
    feather: float = 2.0,
) -> tuple[np.ndarray, np.ndarray]:
    if feather <= 0:
        alpha = (protect > 0).astype(np.float32)
    else:
        alpha = cv2.GaussianBlur(protect.astype(np.float32) / 255.0, (0, 0), feather)
    alpha = np.clip(alpha, 0.0, 1.0)
    weight = alpha[:, :, None]
    out = cleaned.astype(np.float32) * (1.0 - weight) + original.astype(np.float32) * weight
    return np.clip(out, 0, 255).astype(np.uint8), alpha


def make_diff(original: np.ndarray, final: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    diff = cv2.absdiff(original, final)
    gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
    boosted = np.clip(gray.astype(np.float32) * 6.0, 0, 255).astype(np.uint8)
    heat = cv2.applyColorMap(boosted, cv2.COLORMAP_JET)
    return heat, gray


def make_mask_vis(original: np.ndarray, object_mask: np.ndarray, defect_mask: np.ndarray) -> np.ndarray:
    overlay = original.copy()
    overlay[object_mask > 0] = (255, 96, 32)
    overlay[defect_mask > 0] = (32, 32, 255)
    return cv2.addWeighted(original, 0.45, overlay, 0.55, 0)


def _gradient(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return cv2.magnitude(gx, gy)


def compute_metrics(
    original: np.ndarray,
    final: np.ndarray,
    object_mask: np.ndarray,
    defect_mask: np.ndarray,
    diff_gray: np.ndarray,
) -> dict[str, Any]:
    height, width = original.shape[:2]
    eroded = cv2.erode(object_mask, _kernel(2))
    if not eroded.any():
        eroded = object_mask
    object_values = diff_gray[eroded > 0]
    defect_values = diff_gray[defect_mask > 0]

    ring = cv2.bitwise_and(cv2.dilate(object_mask, _kernel(5)), cv2.bitwise_not(object_mask))
    seam_delta = 0.0
    if ring.any():
        delta = np.abs(_gradient(final) - _gradient(original))
        seam_delta = float(delta[ring > 0].mean())

    return {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(original.shape == final.shape),
        "object_mask_coverage": round(float((object_mask > 0).mean()), 6),
        "defect_mask_coverage": round(float((defect_mask > 0).mean()), 6),
        "object_delta_mean": round(float(object_values.mean()) if object_values.size else 0.0, 3),
        "object_delta_max": int(object_values.max()) if object_values.size else 0,
        "defect_pixels": int((defect_mask > 0).sum()),
        "defect_delta_mean": round(float(defect_values.mean()) if defect_values.size else 0.0, 3),
        "changed_fraction": round(float((diff_gray > 5).mean()), 6),
        "seam_delta": round(seam_delta, 3),
    }


def rule_judge(metrics: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    check("dimensions", metrics["dimensions_match"], "Original and cleaned sizes match.")
    coverage = metrics["object_mask_coverage"]
    check("object mask", 0.0 < coverage < 0.98, f"Object covers {coverage * 100:.2f}% of the frame.")
    check(
        "object pixels",
        metrics["object_delta_mean"] <= 1.0,
        f"Mean change inside the object is {metrics['object_delta_mean']}.",
    )
    if metrics["defect_pixels"] > 0:
        check(
            "defects changed",
            metrics["defect_delta_mean"] >= 4.0,
            f"Mean change inside defect regions is {metrics['defect_delta_mean']}.",
        )
        verdict = "pass"
    else:
        check("defects found", True, "No defects were detected, so nothing was inpainted.")
        verdict = "no_defects"
    check(
        "change area",
        metrics["changed_fraction"] <= 0.05,
        f"Changed pixels are {metrics['changed_fraction'] * 100:.2f}% of the frame.",
    )
    check(
        "defect area",
        metrics["defect_mask_coverage"] <= 0.05,
        f"Defect mask covers {metrics['defect_mask_coverage'] * 100:.2f}% of the frame.",
    )
    check(
        "seam",
        metrics["seam_delta"] <= 12.0,
        f"Boundary gradient delta is {metrics['seam_delta']}.",
    )
    ok = all(item["ok"] for item in checks)
    if not ok:
        verdict = "fail"
    return {"ok": ok, "verdict": verdict, "checks": checks}


def cleanup_image(
    image: np.ndarray,
    mask_path: str | Path | None = None,
    defect_path: str | Path | None = None,
    backend: str = "auto",
    object_dilate: int = 4,
    feather: float = 2.0,
    defect_min: float = 20.0,
    defect_max: float = 80.0,
    defect_scale: int = 9,
    defect_dilate: int = 2,
    inpaint_method: str = "telea",
    inpaint_radius: int = 3,
) -> dict[str, Any]:
    height, width = image.shape[:2]
    object_mask, source = build_object_mask(image, mask_path, backend)
    protected = protect_mask(object_mask, object_dilate)

    if defect_path is not None:
        defect_mask = load_defect_mask(defect_path, (width, height), protected)
        defect_info = {"source": "mask", "components": 0, "threshold": 0.0}
    else:
        defect_mask, defect_info = detect_defects(
            image,
            object_mask,
            protected,
            min_threshold=defect_min,
            max_threshold=defect_max,
            scale=defect_scale,
            dilate=defect_dilate,
        )
        defect_info["source"] = "auto"

    cleaned_background = inpaint_defects(image, defect_mask, inpaint_method, inpaint_radius)
    final, alpha = composite_object(image, cleaned_background, protected, feather)
    diff_heat, diff_gray = make_diff(image, final)
    masks_vis = make_mask_vis(image, object_mask, defect_mask)
    metrics = compute_metrics(image, final, object_mask, defect_mask, diff_gray)
    rule = rule_judge(metrics)

    return {
        "original": image,
        "cleaned": final,
        "object_mask": object_mask,
        "defect_mask": defect_mask,
        "protect_mask": protected,
        "alpha": alpha,
        "diff": diff_heat,
        "masks": masks_vis,
        "metrics": metrics,
        "rule": rule,
        "mask_source": source,
        "defect_info": defect_info,
        "params": {
            "backend": backend,
            "object_dilate": object_dilate,
            "feather": feather,
            "defect_min": defect_min,
            "defect_max": defect_max,
            "defect_scale": defect_scale,
            "defect_dilate": defect_dilate,
            "inpaint_method": inpaint_method,
            "inpaint_radius": inpaint_radius,
        },
    }
