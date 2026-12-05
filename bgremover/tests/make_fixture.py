"""Synthetic product photos for tests and the live Linux smoke.

Each image is a coloured product on a lightly graded paper background, with a
piece of tape and a dark line in the background near the product. The supplied
mask covers only the product, so a correct run removes the tape and line and
leaves the product pixels untouched.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import cv2
import numpy as np

MTIME_BASE = time.mktime((2021, 3, 4, 5, 6, 7, 0, 0, 0))


def make_scene(
    width: int = 640,
    height: int = 480,
    seed: int = 0,
    offset: int = 0,
) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    xs = np.mgrid[0:height, 0:width][1].astype(np.float32) / max(1, width - 1)
    ys = np.mgrid[0:height, 0:width][0].astype(np.float32) / max(1, height - 1)
    base = 233.0 + 9.0 * xs - 7.0 * ys
    paper = np.stack([base * 0.985, base * 0.995, base], axis=2)
    paper += rng.normal(0.0, 2.2, (height, width, 3))
    image = np.clip(paper, 0, 255).astype(np.uint8)

    x0 = 170 + offset
    y0 = 130
    w, h = 250, 210
    mask = np.zeros((height, width), np.uint8)
    cv2.rectangle(image, (x0, y0), (x0 + w, y0 + h), (58, 86, 152), -1)
    cv2.rectangle(image, (x0 + 18, y0 + 18), (x0 + w - 18, y0 + h - 18), (78, 116, 186), -1)
    cv2.circle(image, (x0 + w // 2, y0 + h // 2), 34, (44, 66, 120), -1)
    cv2.circle(image, (x0 + w // 2, y0 + h // 2), 12, (96, 132, 200), -1)
    cv2.rectangle(mask, (x0, y0), (x0 + w, y0 + h), 255, -1)

    tape_x = x0 - 70
    tape_y = y0 - 26
    cv2.line(image, (tape_x, tape_y), (tape_x + 90, tape_y - 8), (40, 40, 205), 7)
    cv2.line(image, (x0 + w - 8, y0 + h + 16), (x0 + w + 96, y0 + h + 30), (35, 35, 35), 5)
    return image, mask


def write_fixtures(root: str | Path, count: int = 3) -> dict[str, str]:
    root = Path(root)
    in_dir = root / "in"
    mask_dir = root / "masks"
    in_dir.mkdir(parents=True, exist_ok=True)
    mask_dir.mkdir(parents=True, exist_ok=True)
    names = []
    for index in range(count):
        image, mask = make_scene(seed=index + 1, offset=index * 14)
        name = f"product_{index + 1:02d}.png"
        image_path = in_dir / name
        mask_path = mask_dir / f"{Path(name).stem}.png"
        cv2.imwrite(str(image_path), image)
        cv2.imwrite(str(mask_path), mask)
        stamp = MTIME_BASE + index * 3600
        os.utime(image_path, (stamp, stamp))
        names.append(name)
    return {"in": str(in_dir), "masks": str(mask_dir), "names": names}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--count", type=int, default=3)
    args = parser.parse_args()
    result = write_fixtures(args.out, args.count)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
