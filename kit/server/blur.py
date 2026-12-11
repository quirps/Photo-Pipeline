import os
from pathlib import Path

import cv2

MAX_DIM = 1024

# Blank / near-black guard. A lens-cap or dead-flash frame is uniformly dark; it
# decodes and may even score "sharp" (noise), so a sharpness threshold cannot
# catch it. Reject only frames that are both very dark on average and almost
# entirely below a dark level, so a genuinely dark product on paper still lands.
BLANK_GUARD = os.environ.get("PIPELINE_BLANK_GUARD", "1") != "0"
BLANK_MEAN = float(os.environ.get("PIPELINE_BLANK_MEAN", "24"))
BLANK_DARK_LEVEL = int(os.environ.get("PIPELINE_BLANK_DARK_LEVEL", "18"))
BLANK_DARK_PCT = float(os.environ.get("PIPELINE_BLANK_DARK_PCT", "0.98"))


def _load_gray(path: Path):
    try:
        gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    except cv2.error as exc:
        raise ValueError(
            f"cannot decode image: {path.name}. Upload JPEG, not RAW."
        ) from exc
    if gray is None:
        raise ValueError(f"cannot decode image: {path.name}. Upload JPEG, not RAW.")
    height, width = gray.shape[:2]
    longest = max(height, width)
    if longest > MAX_DIM:
        scale = MAX_DIM / longest
        gray = cv2.resize(
            gray,
            (int(width * scale), int(height * scale)),
            interpolation=cv2.INTER_AREA,
        )
    return gray


def _score(gray):
    laplacian = cv2.Laplacian(gray, cv2.CV_64F)
    return float(laplacian.var())


def _blank_info(gray):
    mean = float(gray.mean())
    dark_fraction = float((gray <= BLANK_DARK_LEVEL).mean())
    return {
        "blank": bool(
            BLANK_GUARD and mean <= BLANK_MEAN and dark_fraction >= BLANK_DARK_PCT
        ),
        "mean": round(mean, 2),
        "darkFraction": round(dark_fraction, 4),
    }


def sharpness(path: Path) -> float:
    return _score(_load_gray(path))


def assess(path: Path) -> tuple[float, dict]:
    """Sharpness plus blank/near-black detection from a single decode."""
    gray = _load_gray(path)
    return _score(gray), _blank_info(gray)


def verdict(score: float, threshold: float) -> str:
    return "retake" if score < threshold else "keep"
