from pathlib import Path

import cv2

MAX_DIM = 1024


def sharpness(path: Path) -> float:
    try:
        gray = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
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
        laplacian = cv2.Laplacian(gray, cv2.CV_64F)
        return float(laplacian.var())
    except cv2.error as exc:
        raise ValueError(
            f"cannot decode image: {path.name}. Upload JPEG, not RAW."
        ) from exc


def verdict(score: float, threshold: float) -> str:
    return "retake" if score < threshold else "keep"
