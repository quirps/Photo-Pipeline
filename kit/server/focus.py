from pathlib import Path
from typing import Any

import cv2
import numpy as np

from cleanup import build_object_mask

WORK_DIM = 1400
TILE = 48
STRIDE = 24
EDGE_PERCENTILE = 99.0
FOCUS_SHARE = 0.05
SHARP_ENOUGH = 1.75
TOO_BLURRY = 1.30
MIN_SUBJECT = 0.05
MIN_MASK = 0.005


def _load(path: Path) -> tuple[np.ndarray, np.ndarray]:
    image = cv2.imread(str(path))
    if image is None:
        raise ValueError(f"cannot decode image: {path.name}. Upload JPEG, not RAW.")
    height, width = image.shape[:2]
    scale = min(1.0, WORK_DIM / max(height, width))
    small = cv2.resize(
        image, (max(1, int(width * scale)), max(1, int(height * scale))),
        interpolation=cv2.INTER_AREA,
    )
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    return small, gray


def _acutance(gray: np.ndarray, subject: np.ndarray) -> tuple[float, int]:
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    gradient = cv2.magnitude(gx, gy)
    if not subject.any():
        return 0.0, 0
    cutoff = float(np.percentile(gradient[subject], EDGE_PERCENTILE))
    ys, xs = np.nonzero((gradient >= cutoff) & subject)
    if ys.size == 0:
        return 0.0, 0
    if ys.size > 800:
        picks = np.linspace(0, ys.size - 1, 800).astype(np.int32)
        ys, xs = ys[picks], xs[picks]
    height, width = gray.shape
    values = []
    for y, x in zip(ys, xs):
        y0, y1 = max(0, y - 6), min(height, y + 7)
        x0, x1 = max(0, x - 6), min(width, x + 7)
        window = gray[y0:y1, x0:x1]
        contrast = float(np.percentile(window, 95) - np.percentile(window, 5))
        values.append(float(gradient[y, x]) / (contrast + 1e-3))
    return float(np.median(values)), int(ys.size)


def _focus_location(gray: np.ndarray, subject: np.ndarray) -> tuple[bool, float, float]:
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    energy = cv2.magnitude(gx, gy)
    height, width = gray.shape
    rows = list(range(0, max(1, height - TILE + 1), STRIDE))
    cols = list(range(0, max(1, width - TILE + 1), STRIDE))
    if not rows or not cols:
        return False, 0.0, 0.0
    tiles = np.array(
        [[energy[y:y + TILE, x:x + TILE].mean() for x in cols] for y in rows],
        np.float32,
    )
    centres = np.array(
        [[x + TILE // 2, y + TILE // 2] for y in rows for x in cols], np.int32
    )
    inside = np.array(
        [bool(subject[min(c[1], height - 1), min(c[0], width - 1)]) for c in centres]
    )
    flat = tiles.ravel()
    peak = centres[int(flat.argmax())]
    peak_inside = bool(subject[min(peak[1], height - 1), min(peak[0], width - 1)])
    top = np.argsort(flat)[-max(5, int(FOCUS_SHARE * flat.size)):]
    focus_inside = float(inside[top].mean()) if inside.any() else 0.0
    return peak_inside, focus_inside, float(flat.max())


def assess(path: Path) -> dict[str, Any]:
    small, gray = _load(path)
    try:
        mask, source = build_object_mask(small, backend="none")
    except Exception:
        mask, source = np.zeros(gray.shape, np.uint8), "none"
    subject = mask > 0
    found = bool(subject.any()) and float(subject.mean()) >= MIN_MASK
    if not found:
        subject = np.ones(gray.shape, bool)
    coverage = float(subject.mean())
    acutance, edges = _acutance(gray, subject)
    peak_inside, focus_inside, tile_peak = _focus_location(gray, subject)

    reasons: list[str] = []
    verdict = "keep"
    if not found:
        verdict = "check"
        reasons.append("No subject was detected, so focus is read from the whole frame.")
    elif acutance < TOO_BLURRY:
        verdict = "retake"
        reasons.append(f"Subject edges are soft (acutance {acutance:.2f}).")
    elif acutance < SHARP_ENOUGH:
        verdict = "check"
        reasons.append(f"Subject is borderline soft (acutance {acutance:.2f}).")
    elif not peak_inside or focus_inside < 0.6:
        verdict = "check"
        reasons.append("Sharpness is not concentrated on the subject.")
    elif coverage < MIN_SUBJECT:
        verdict = "check"
        reasons.append("Subject is small in frame, so focus is easy to miss.")
    if verdict == "keep":
        reasons.append("Subject is sharp and the focus sits on it.")

    return {
        "verdict": verdict,
        "acutance": round(acutance, 3),
        "subject_coverage": round(coverage, 4),
        "subject_source": source,
        "focus_on_subject": bool(peak_inside),
        "focus_share": round(focus_inside, 3),
        "sharp_edge_pixels": edges,
        "tile_peak": round(tile_peak, 3),
        "reasons": reasons,
    }
