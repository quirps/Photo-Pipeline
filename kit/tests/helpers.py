"""Small image helpers shared by the tests (no rembg, no network)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np


def encode_jpeg(image: np.ndarray, quality: int = 92) -> bytes:
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return buf.tobytes()


def encode_png(image: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", image)
    assert ok
    return buf.tobytes()


def noise_scene(seed: int = 0, w: int = 320, h: int = 240) -> tuple[np.ndarray, np.ndarray]:
    """A neutral-paper scene with a coloured product rectangle in the middle.

    Returns ``(image, mask)`` where the mask is the product rectangle so tests
    can stand in for rembg's u2net output deterministically.
    """
    rng = np.random.default_rng(seed)
    image = np.full((h, w, 3), 235, np.uint8)
    image = np.clip(
        image.astype(np.int16) + rng.integers(-4, 5, (h, w, 3)), 0, 255
    ).astype(np.uint8)
    x0, x1 = int(w * 0.32), int(w * 0.68)
    y0, y1 = int(h * 0.30), int(h * 0.72)
    image[y0:y1, x0:x1] = (40, 70, 180)
    # A little structure inside the product so it is not a flat block.
    cv2.circle(image, ((x0 + x1) // 2, (y0 + y1) // 2), min(x1 - x0, y1 - y0) // 6, (200, 120, 60), -1)
    mask = np.zeros((h, w), np.uint8)
    mask[y0:y1, x0:x1] = 255
    return image, mask


def random_image(seed: int, w: int = 96, h: int = 96) -> np.ndarray:
    """A fully random frame with a seed-specific block (distinct dHash)."""
    rng = np.random.default_rng(seed)
    image = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
    y0 = (seed * 7) % max(1, h - 20)
    x0 = (seed * 11) % max(1, w - 20)
    image[y0 : y0 + 16, x0 : x0 + 16] = (seed * 37) % 255
    return image


def write_image(path: Path, image: np.ndarray) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    assert cv2.imwrite(str(path), image)
    return path


def fake_rembg(monkeypatch, mask: np.ndarray) -> None:
    """Force ``stage._rembg_mask`` to return ``mask`` (no model load)."""
    import stage

    monkeypatch.setattr(stage, "_rembg_mask", lambda image, threshold=127: mask.copy())


def failing_rembg(monkeypatch, message: str = "rembg unavailable") -> None:
    import stage

    def _boom(image, threshold=127):
        raise RuntimeError(message)

    monkeypatch.setattr(stage, "_rembg_mask", _boom)


def result_json(directory: Path) -> dict[str, Any]:
    return json.loads((directory / "result.json").read_text(encoding="utf-8"))
