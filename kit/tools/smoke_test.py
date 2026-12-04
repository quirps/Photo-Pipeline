import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from cleanup import cleanup_image

FIXTURES = ROOT / "fixtures" / "synthetic"
OUTPUT = FIXTURES / "out"


def make_fixture() -> tuple[Path, Path]:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    height, width = 600, 900
    rng = np.random.default_rng(7)
    x = np.linspace(0, 1, width, dtype=np.float32)[None, :]
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    base = np.stack(
        [60 + 40 * x + 20 * y, 70 + 30 * y + 0 * x, 80 + 20 * x + 0 * y],
        axis=2,
    )
    noise = rng.normal(0, 4, (height, width, 3))
    image = np.clip(base + noise, 0, 255).astype(np.uint8)

    mask = np.zeros((height, width), np.uint8)
    cv2.rectangle(mask, (330, 180), (570, 430), 255, -1)
    image[mask > 0] = (40, 90, 200)
    cv2.line(image, (360, 220), (540, 390), (30, 60, 150), 6)
    cv2.circle(image, (450, 300), 40, (60, 120, 230), -1)

    specks = [
        (120, 100),
        (150, 420),
        (260, 80),
        (700, 120),
        (780, 480),
        (200, 520),
        (640, 520),
        (820, 300),
        (80, 300),
        (500, 540),
    ]
    for index, (sx, sy) in enumerate(specks):
        color = (22, 22, 22) if index % 2 == 0 else (244, 244, 244)
        cv2.circle(image, (sx, sy), 2, color, -1)

    scene = FIXTURES / "scene.png"
    mask_path = FIXTURES / "scene-mask.png"
    cv2.imwrite(str(scene), image)
    cv2.imwrite(str(mask_path), mask)
    return scene, mask_path


def main() -> int:
    scene, mask_path = make_fixture()
    image = cv2.imread(str(scene), cv2.IMREAD_COLOR)
    if image is None:
        print("SMOKE_FAIL: cannot read fixture")
        return 1

    result = cleanup_image(
        image,
        mask_path=mask_path,
        backend="auto",
        object_dilate=4,
        feather=2.0,
        defect_min=20.0,
        defect_max=80.0,
    )
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for key, name in (
        ("original", "original.png"),
        ("cleaned", "cleaned.png"),
        ("diff", "diff.png"),
        ("masks", "masks.png"),
    ):
        cv2.imwrite(str(OUTPUT / name), result[key])

    metrics = result["metrics"]
    rule = result["rule"]
    print(
        json.dumps(
            {
                "mask_source": result["mask_source"],
                "defect_info": result["defect_info"],
                "metrics": metrics,
                "rule": rule,
            },
            indent=2,
        )
    )

    failures = []
    if metrics["defect_pixels"] <= 0:
        failures.append("no defect pixels detected")
    if metrics["object_delta_mean"] > 0.5:
        failures.append("object changed")
    if metrics["defect_delta_mean"] < 4.0:
        failures.append("defects barely changed")
    if metrics["changed_fraction"] > 0.05:
        failures.append("too much of the frame changed")
    if not rule["ok"]:
        failures.append("rule judge failed")

    if failures:
        print("SMOKE_FAIL: " + "; ".join(failures))
        return 1
    print("SMOKE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
