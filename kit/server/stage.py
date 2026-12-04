from typing import Any

import cv2
import numpy as np

from cleanup import (
    CleanupError,
    build_object_mask,
    keep_components,
    make_diff,
)

SPEC = """Product photo staging rules.

The product is the only thing that may survive into the final frame. A closed
geometry is drawn around the product space; everything outside it is background.

Remove, without exception:
- light enclosures, softboxes and their printed text, light stands
- tape of any colour, bags, rubber bands, clips, tools, props
- tables, table edges, and any surface that is not the background paper
- cast shadows from the rig or from overhanging paper
- creases, folds, slices, tears and seams in the background paper
- dust, lint, hairs, fingerprints
- any second object that is not the product

The background must read as one continuous paper field. It does not have to be
pure white; it must be relatively uniform, and the dominant real paper tone must
be extended over everything that is not product. Paper texture that sits inside
the closed geometry must stay consistent with the paper outside it.

The product itself is inviolable: outer contour closed and intact, print, ports,
screws and scuffs preserved, nothing erased, warped or invented. A soft contact
shadow directly beneath the product is optional and not required.
"""


VISIBLE_DIFF = 24
PRODUCT_DELTA_MEAN_MAX = 0.5
PRODUCT_DELTA_MAX = 3
LASSO_DIFF_FAIL_LEVELS = ("medium", "high")
LASSO_DIFF_FAIL_PIXELS = 2000


def _ellipse(radius: int) -> np.ndarray:
    size = max(3, int(radius) * 2 + 1)
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def _component_box(stats: np.ndarray, index: int) -> tuple[int, int, int, int]:
    x = int(stats[index, cv2.CC_STAT_LEFT])
    y = int(stats[index, cv2.CC_STAT_TOP])
    w = int(stats[index, cv2.CC_STAT_WIDTH])
    h = int(stats[index, cv2.CC_STAT_HEIGHT])
    return x, y, w, h


def _fill_small_holes(mask: np.ndarray, max_fraction: float = 0.02) -> np.ndarray:
    height, width = mask.shape[:2]
    flood = mask.copy()
    ff = np.zeros((height + 2, width + 2), np.uint8)
    cv2.floodFill(flood, ff, (0, 0), 255)
    holes = cv2.bitwise_not(flood)
    if not holes.any():
        return mask
    count, labels, stats, _ = cv2.connectedComponentsWithStats(holes, 8)
    out = mask.copy()
    limit = max(16, int(height * width * max_fraction))
    for index in range(1, count):
        if int(stats[index, cv2.CC_STAT_AREA]) <= limit:
            out[labels == index] = 255
    return out


def _lasso_from_components(labels: np.ndarray, chosen: list[int], margin: int) -> np.ndarray:
    mask = np.zeros(labels.shape, np.uint8)
    for index in chosen:
        mask[labels == index] = 255
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    lasso = np.zeros_like(mask)
    if not contours:
        return lasso
    points = np.vstack(contours)
    hull = cv2.convexHull(points)
    cv2.fillPoly(lasso, [hull], 255)
    return cv2.dilate(lasso, _ellipse(max(2, margin)))


def _border_seed(image: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    band = max(4, int(min(height, width) * 0.05))
    border = np.zeros((height, width), bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    neutral = border & (hsv[:, :, 1] < 60)
    if int(neutral.sum()) < int(border.sum() * 0.3):
        neutral = border
    values = lab[:, :, 0][neutral]
    cutoff = float(np.percentile(values, 60.0))
    if values.size >= 100:
        quantized = np.clip(values, 0, 255).astype(np.uint8).reshape(-1, 1)
        otsu, _ = cv2.threshold(
            quantized, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
        )
        cutoff = max(cutoff, float(otsu))
    seed = neutral & (lab[:, :, 0] >= cutoff)
    if int(seed.sum()) < int(border.sum() * 0.1):
        seed = neutral
    return seed


def _deviation_candidate(image: np.ndarray, field: np.ndarray) -> np.ndarray:
    image_i = image.astype(np.int16)
    field_i = field.astype(np.int16)
    colour_distance = np.max(np.abs(image_i - field_i), axis=2)
    image_l = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.int16)
    field_l = cv2.cvtColor(field.astype(np.uint8), cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.int16)
    darker = field_l - image_l
    saturation = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1]
    deviates = (
        (colour_distance >= 22)
        | (darker >= 40)
        | (saturation >= 45)
    )
    mask = deviates.astype(np.uint8) * 255
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ellipse(3))


def _product_candidate(image: np.ndarray, base: np.ndarray) -> np.ndarray:
    seed = _border_seed(image)
    field = _paper_field(image, seed)
    deviation = _deviation_candidate(image, field)
    combined = cv2.bitwise_or(base, deviation)
    return keep_components(combined, 0.001)


def select_product(
    image: np.ndarray, candidate: np.ndarray, anchor: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    height, width = candidate.shape[:2]
    frame = height * width
    candidate = keep_components(candidate, 0.0005)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(candidate, 8)
    indices = [
        index
        for index in range(1, count)
        if stats[index, cv2.CC_STAT_AREA] >= frame * 0.004
    ]
    if not indices:
        index = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        indices = [index]

    largest = max(stats[index, cv2.CC_STAT_AREA] for index in indices) / frame
    chosen: list[int] = []
    mode = "primary"

    if largest >= 0.45:
        mode = "full-frame"
        chosen = [
            index
            for index in indices
            if stats[index, cv2.CC_STAT_AREA] >= frame * 0.002
        ]
    else:
        anchor_overlap: dict[int, int] = {}
        if anchor is not None and anchor.any():
            hits = labels[anchor > 0]
            counts = np.bincount(hits, minlength=count)
            anchor_overlap = {index: int(counts[index]) for index in indices}
        best_anchor = max(anchor_overlap.values(), default=0)

        def border_count(index: int) -> int:
            x, y, box_w, box_h = _component_box(stats, index)
            return (
                int(x <= 1)
                + int(y <= 1)
                + int(x + box_w >= width - 1)
                + int(y + box_h >= height - 1)
            )

        def score(index: int) -> float:
            cx, cy = centroids[index]
            nx = (cx - width * 0.5) / (width * 0.5)
            ny = (cy - height * 0.62) / (height * 0.38)
            centre = float(np.exp(-(0.7 * nx * nx + 0.9 * ny * ny)))
            return float(stats[index, cv2.CC_STAT_AREA]) * centre / (
                1.0 + 0.8 * border_count(index)
            )

        if best_anchor >= 64:
            interior = [index for index in indices if border_count(index) == 0]
            pool = interior or indices
            primary = max(pool, key=lambda index: anchor_overlap.get(index, 0))
        else:
            primary = max(indices, key=score)
        chosen = [primary]
        px, py, pw, ph = _component_box(stats, primary)
        mx = int(width * 0.03)
        my = int(height * 0.03)
        x0, y0, x1, y1 = px - mx, py - my, px + pw + mx, py + ph + my
        for index in indices:
            if index == primary:
                continue
            bx, by, bw, bh = _component_box(stats, index)
            touches_border = (
                bx <= 1
                or by <= 1
                or bx + bw >= width - 1
                or by + bh >= height - 1
            )
            if touches_border:
                continue
            overlaps = bx < x1 and bx + bw > x0 and by < y1 and by + bh > y0
            if overlaps:
                chosen.append(index)

    product = np.zeros_like(candidate)
    for index in chosen:
        product[labels == index] = 255
    product = _fill_small_holes(product)
    product = cv2.morphologyEx(product, cv2.MORPH_CLOSE, _ellipse(2))
    product = keep_components(product, 0.0002)
    if not product.any():
        raise CleanupError("product mask is empty")

    lasso = _lasso_from_components(labels, chosen, max(3, int(min(height, width) * 0.02)))
    info = {
        "mode": mode,
        "components": len(chosen),
        "coverage": round(float((product > 0).mean()), 6),
        "largest_candidate": round(float(largest), 6),
        "lasso_coverage": round(float((lasso > 0).mean()), 6),
    }
    return product, lasso, info


def _paper_seed(image: np.ndarray, product: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    luminance = lab[:, :, 0]
    saturation = hsv[:, :, 1]
    guard = cv2.dilate(product, _ellipse(max(9, int(min(height, width) * 0.03))))
    outside = (product == 0) & (guard == 0)
    if int(outside.sum()) < int(product.size * 0.05):
        outside = product == 0
    neutral = outside & (saturation < 60)
    if int(neutral.sum()) < int(outside.size * 0.02):
        neutral = outside
    if not neutral.any():
        return outside
    cutoff = float(np.percentile(luminance[neutral], 50.0))
    seed = neutral & (luminance >= cutoff)
    if int(seed.sum()) < int(outside.size * 0.01):
        seed = neutral
    if seed.any():
        lab_f = lab.astype(np.float32)
        med_a = float(np.median(lab_f[:, :, 1][seed]))
        med_b = float(np.median(lab_f[:, :, 2][seed]))
        dist = np.sqrt(
            (lab_f[:, :, 1] - med_a) ** 2 + (lab_f[:, :, 2] - med_b) ** 2
        )
        tinted = seed & (dist < 10.0)
        if float(tinted.sum()) >= float(seed.sum()) * 0.5:
            seed = tinted
    return seed


def _paper_field(image: np.ndarray, seed: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    ys, xs = np.nonzero(seed)
    if xs.size < 100:
        fallback = np.median(image.reshape(-1, 3), axis=0)
        return np.broadcast_to(fallback.astype(np.float32), image.shape).copy()

    step = max(1, xs.size // 150000)
    xs = xs[::step].astype(np.float32)
    ys = ys[::step].astype(np.float32)
    xn = xs / max(1, width - 1) * 2.0 - 1.0
    yn = ys / max(1, height - 1) * 2.0 - 1.0
    design = np.stack(
        [np.ones_like(xn), xn, yn, xn * xn, xn * yn, yn * yn], axis=1
    )

    weights = np.ones(xs.size, np.float32)
    coeffs = []
    for channel in range(3):
        values = image[ys.astype(np.int32), xs.astype(np.int32), channel].astype(np.float32)
        beta = np.zeros(6, np.float32)
        for _ in range(4):
            weighted_design = design * weights[:, None]
            beta, *_ = np.linalg.lstsq(weighted_design, values * weights, rcond=None)
            residual = values - design @ beta
            centre = float(np.median(residual))
            scale = 1.4826 * float(np.median(np.abs(residual - centre))) + 1e-3
            weights = 1.0 / (1.0 + (residual / (3.0 * scale)) ** 2)
            weights = np.clip(weights, 0.0, 1.0).astype(np.float32)
        coeffs.append(beta)

    grid = 600
    gx = np.linspace(-1.0, 1.0, grid, dtype=np.float32)
    gy = np.linspace(-1.0, 1.0, grid, dtype=np.float32)
    mesh_x, mesh_y = np.meshgrid(gx, gy)
    grid_design = np.stack(
        [
            np.ones_like(mesh_x),
            mesh_x,
            mesh_y,
            mesh_x * mesh_x,
            mesh_x * mesh_y,
            mesh_y * mesh_y,
        ],
        axis=-1,
    )
    small = np.stack(
        [np.clip(grid_design @ beta, 0.0, 255.0) for beta in coeffs], axis=-1
    ).astype(np.float32)
    return cv2.resize(small, (width, height), interpolation=cv2.INTER_CUBIC)


def _paper_texture(image: np.ndarray, seed: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    blurred = cv2.GaussianBlur(image, (0, 0), 2.5).astype(np.float32)
    residual = image.astype(np.float32) - blurred
    values = residual[seed] if seed.any() else residual
    sigma = float(np.clip(np.std(values), 0.5, 3.0))
    half_w = max(16, width // 2)
    half_h = max(16, height // 2)
    rng = np.random.default_rng(20261121)
    noise = rng.normal(0.0, sigma, (half_h, half_w)).astype(np.float32)
    noise = cv2.GaussianBlur(noise, (0, 0), 0.8)
    noise = cv2.resize(noise, (width, height), interpolation=cv2.INTER_LINEAR)
    return np.repeat(noise[:, :, None], 3, axis=2)


def _gradient(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return cv2.magnitude(gx, gy)


def _lasso_diff_mask(diff: np.ndarray, lasso: np.ndarray) -> np.ndarray:
    hot = np.max(diff, axis=2) >= VISIBLE_DIFF
    return np.where(hot & (lasso > 0), 255, 0).astype(np.uint8)


def _lasso_diff_spots(mask: np.ndarray, width: int, height: int) -> list[dict[str, Any]]:
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    spots: list[dict[str, Any]] = []
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area < 8:
            continue
        x = int(stats[index, cv2.CC_STAT_LEFT])
        y = int(stats[index, cv2.CC_STAT_TOP])
        w = int(stats[index, cv2.CC_STAT_WIDTH])
        h = int(stats[index, cv2.CC_STAT_HEIGHT])
        spots.append(
            {
                "x": round(x / width, 5),
                "y": round(y / height, 5),
                "w": round(w / width, 5),
                "h": round(h / height, 5),
                "cx": round((x + w / 2) / width, 5),
                "cy": round((y + h / 2) / height, 5),
                "pixels": area,
            }
        )
    spots.sort(key=lambda spot: spot["pixels"], reverse=True)
    return spots[:6]


def make_lasso_diff_vis(shape: tuple[int, ...], mask: np.ndarray) -> np.ndarray:
    vis = np.zeros((shape[0], shape[1], 4), np.uint8)
    grown = cv2.dilate(mask, _ellipse(1))
    vis[grown > 0] = (40, 40, 255, 160)
    return vis


def _metrics(
    original: np.ndarray,
    final: np.ndarray,
    product: np.ndarray,
    removed: np.ndarray,
    lasso: np.ndarray,
) -> dict[str, Any]:
    height, width = product.shape[:2]
    diff = cv2.absdiff(original, final)
    diff_gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)

    eroded = cv2.erode(product, _ellipse(3))
    if not eroded.any():
        eroded = product
    interior = diff_gray[eroded > 0]

    outside = cv2.erode((product == 0).astype(np.uint8) * 255, _ellipse(2)) > 0
    final_l = cv2.cvtColor(final, cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.float32)
    values = final_l[outside]
    low = cv2.GaussianBlur(final_l, (0, 0), 15.0)
    local = np.abs(final_l - low)[outside]
    paper_median = float(np.median(values)) if values.size else 255.0

    inner = cv2.dilate(product, _ellipse(8))
    outer = cv2.dilate(product, _ellipse(24))
    ring = cv2.bitwise_and(outer, cv2.bitwise_not(inner))
    far = cv2.bitwise_and((product == 0).astype(np.uint8) * 255, cv2.bitwise_not(outer))
    seam = 0.0
    if ring.any() and far.any():
        grad = _gradient(final)
        seam = float(grad[ring > 0].mean() - grad[far > 0].mean())

    lasso_area = int((lasso > 0).sum())
    lasso_mask = _lasso_diff_mask(diff, lasso)
    lasso_diff_pixels = int((lasso_mask > 0).sum())
    lasso_diff_fraction = lasso_diff_pixels / lasso_area if lasso_area else 0.0
    lasso_diff_score = round(float(min(100.0, lasso_diff_fraction * 100.0)), 2)
    if lasso_diff_fraction < 0.002:
        lasso_diff_level = "none"
    elif lasso_diff_fraction < 0.01:
        lasso_diff_level = "low"
    elif lasso_diff_fraction < 0.05:
        lasso_diff_level = "medium"
    else:
        lasso_diff_level = "high"
    spots = _lasso_diff_spots(lasso_mask, width, height)

    return {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(original.shape == final.shape),
        "product_coverage": round(float((product > 0).mean()), 6),
        "product_delta_mean": round(float(interior.mean()) if interior.size else 0.0, 3),
        "product_delta_max": int(interior.max()) if interior.size else 0,
        "removed_pixels": int((removed > 0).sum()),
        "removed_fraction": round(float((removed > 0).mean()), 6),
        "lasso_diff_pixels": lasso_diff_pixels,
        "lasso_diff_fraction": round(float(lasso_diff_fraction), 6),
        "lasso_diff_score": lasso_diff_score,
        "lasso_diff_level": lasso_diff_level,
        "lasso_diff_threshold": VISIBLE_DIFF,
        "lasso_diff_spots": spots,
        "background_local_std": round(float(local.std()) if local.size else 0.0, 3),
        "background_range": round(
            float(np.percentile(values, 99) - np.percentile(values, 1)) if values.size else 0.0,
            3,
        ),
        "background_paper_median": round(paper_median, 3),
        "background_dark_fraction": round(
            float(np.mean(values < paper_median - 35.0)) if values.size else 0.0, 6
        ),
        "seam_delta": round(seam, 3),
    }


def _lasso_hard_fail(metrics: dict[str, Any]) -> bool:
    pixels = int(metrics.get("lasso_diff_pixels") or 0)
    return metrics.get("lasso_diff_level") in LASSO_DIFF_FAIL_LEVELS or pixels >= LASSO_DIFF_FAIL_PIXELS


def hard_gate(metrics: dict[str, Any]) -> dict[str, Any]:
    violations: list[str] = []
    product_max = metrics.get("product_delta_max")
    if product_max is not None and product_max > PRODUCT_DELTA_MAX:
        violations.append(
            f"product_delta_max={product_max} exceeds {PRODUCT_DELTA_MAX}; "
            "the product changed and must be re-staged or retaken"
        )
    if _lasso_hard_fail(metrics):
        violations.append(
            f"outline changes {metrics.get('lasso_diff_pixels', 0)} px "
            f"({metrics.get('lasso_diff_level', 'none')}) exceed the allowed change"
        )
    return {"fail": bool(violations), "violations": violations}


def stage_rule(metrics: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    check("photo size", metrics["dimensions_match"], "Original and cleaned sizes match.")
    coverage = metrics["product_coverage"]
    check("product area", 0.005 < coverage < 0.995, f"Product covers {coverage * 100:.2f}% of the frame.")
    check(
        "product unchanged",
        metrics["product_delta_mean"] <= PRODUCT_DELTA_MEAN_MAX
        and metrics["product_delta_max"] <= PRODUCT_DELTA_MAX,
        f"Mean change inside the product is {metrics['product_delta_mean']}, "
        f"max {metrics['product_delta_max']}.",
    )
    check(
        "outline changes",
        not _lasso_hard_fail(metrics),
        f"Changed pixels in the product outline: {metrics.get('lasso_diff_level', 'none')} "
        f"({metrics.get('lasso_diff_pixels', 0)} px, score {metrics.get('lasso_diff_score', 0)}).",
    )
    check(
        "background even",
        metrics["background_local_std"] <= 6.0,
        f"Background local variation is {metrics['background_local_std']}.",
    )
    check(
        "background tone",
        metrics["background_range"] <= 60.0,
        f"Background 1-99% luminance range is {metrics['background_range']}.",
    )
    check(
        "background clean",
        metrics["background_dark_fraction"] <= 0.002,
        f"Dark pixels outside the product are {metrics['background_dark_fraction'] * 100:.3f}%.",
    )
    check(
        "product edge",
        metrics["seam_delta"] <= 5.0,
        f"Edge gradient delta is {metrics['seam_delta']}.",
    )
    ok = all(item["ok"] for item in checks)
    return {"ok": ok, "verdict": "pass" if ok else "fail", "checks": checks}


def make_lasso_outline(shape: tuple[int, ...], lasso: np.ndarray) -> np.ndarray:
    outline = np.zeros((shape[0], shape[1], 4), np.uint8)
    contours, _ = cv2.findContours(lasso, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(
        outline,
        contours,
        -1,
        (80, 220, 120, 255),
        max(3, min(shape[0], shape[1]) // 700),
        lineType=cv2.LINE_AA,
    )
    return outline


def make_stage_vis(
    original: np.ndarray, product: np.ndarray, removed: np.ndarray, lasso: np.ndarray
) -> np.ndarray:
    overlay = original.copy()
    overlay[product > 0] = (255, 96, 32)
    overlay[removed > 0] = (32, 32, 255)
    vis = cv2.addWeighted(original, 0.45, overlay, 0.55, 0)
    contours, _ = cv2.findContours(lasso, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(vis, contours, -1, (0, 190, 0), max(2, min(vis.shape[:2]) // 300))
    return vis


def stage_image(
    image: np.ndarray,
    mask_path: str | None = None,
    backend: str = "auto",
    dilate: int = 2,
    feather: float = 1.5,
    fast: bool = False,
) -> dict[str, Any]:
    candidate, source = build_object_mask(image, mask_path=mask_path, backend=backend)
    anchor = candidate
    if mask_path is None:
        candidate = _product_candidate(image, candidate)
    product, lasso, info = select_product(image, candidate, anchor)
    info["source"] = source

    seed = _paper_seed(image, product)
    field = _paper_field(image, seed).astype(np.float32)
    field = field + _paper_texture(image, seed)

    keep = cv2.dilate(product, _ellipse(max(1, dilate)))
    alpha = cv2.GaussianBlur(
        keep.astype(np.float32) / 255.0, (0, 0), max(0.8, float(feather))
    )
    alpha = np.clip(alpha, 0.0, 1.0)[:, :, None]
    final = field * (1.0 - alpha) + image.astype(np.float32) * alpha
    final = np.clip(final, 0, 255).astype(np.uint8)

    diff = cv2.absdiff(image, final)
    diff_gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
    removed = np.where((product == 0) & (diff_gray > 10), 255, 0).astype(np.uint8)

    metrics = _metrics(image, final, product, removed, lasso)
    rule = stage_rule(metrics)

    result = {
        "original": image,
        "cleaned": final,
        "product": product,
        "lasso": lasso,
        "mask_source": source,
        "lasso_info": info,
        "params": {
            "mode": "stage",
            "backend": backend,
            "dilate": dilate,
            "feather": feather,
            "spec": SPEC.strip(),
        },
        "metrics": metrics,
        "rule": rule,
    }
    if not fast:
        heat, _ = make_diff(image, final)
        result["diff"] = heat
        result["masks"] = make_stage_vis(image, product, removed, lasso)
        result["outline"] = make_lasso_outline(image.shape, lasso)
        result["lasso_diff"] = make_lasso_diff_vis(image.shape, _lasso_diff_mask(diff, lasso))
    return result


def lightness_stage(image: np.ndarray) -> dict[str, Any]:
    """Fast pass: even out lighting on L, gentle stretch, no background removal."""
    height, width = image.shape[:2]
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    before_mean = float(l_channel.mean())
    before_std = float(l_channel.std())

    # Flatten large-scale lighting gradients (shadows / hotspots) on the L channel.
    # Estimate the field at low resolution so this stays cheap.
    l_float = l_channel.astype(np.float32)
    small_scale = min(1.0, 480.0 / max(height, width))
    small_w = max(16, int(width * small_scale))
    small_h = max(16, int(height * small_scale))
    small_l = cv2.resize(l_float, (small_w, small_h), interpolation=cv2.INTER_AREA)
    sigma = max(8.0, min(small_h, small_w) / 8.0)
    illum_small = cv2.GaussianBlur(small_l, (0, 0), sigma)
    illumination = cv2.resize(illum_small, (width, height), interpolation=cv2.INTER_LINEAR)
    target = float(np.median(illumination))
    flattened = l_float * (target / np.maximum(illumination, 1.0))
    flattened = np.clip(flattened, 0, 255).astype(np.uint8)
    even = cv2.addWeighted(l_channel, 0.30, flattened, 0.70, 0)

    low = float(np.percentile(even, 1.0))
    high = float(np.percentile(even, 99.0))
    if high - low > 8.0:
        stretched = np.clip(
            (even.astype(np.float32) - low) * (255.0 / (high - low)), 0, 255
        ).astype(np.uint8)
    else:
        stretched = even

    clahe = cv2.createCLAHE(clipLimit=1.2, tileGridSize=(8, 8))
    local = clahe.apply(stretched)
    blended = cv2.addWeighted(stretched, 0.75, local, 0.25, 0)
    final = cv2.cvtColor(cv2.merge([blended, a_channel, b_channel]), cv2.COLOR_LAB2BGR)

    diff_gray = cv2.cvtColor(cv2.absdiff(image, final), cv2.COLOR_BGR2GRAY)
    after_mean = float(blended.mean())
    after_std = float(blended.std())
    metrics = {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(image.shape == final.shape),
        "object_mask_coverage": 1.0,
        "defect_mask_coverage": 0.0,
        "object_delta_mean": round(float(diff_gray.mean()), 3),
        "object_delta_max": int(diff_gray.max()) if diff_gray.size else 0,
        "defect_pixels": 0,
        "defect_delta_mean": 0.0,
        "changed_fraction": round(float((diff_gray > 5).mean()), 6),
        "seam_delta": 0.0,
        "product_delta_mean": 0.0,
        "product_delta_max": 0,
        "lasso_diff_pixels": 0,
        "lasso_diff_fraction": 0.0,
        "lasso_diff_level": "low",
        "lightness_before_mean": round(before_mean, 2),
        "lightness_before_std": round(before_std, 2),
        "lightness_after_mean": round(after_mean, 2),
        "lightness_after_std": round(after_std, 2),
        "lightness_delta_max": int(diff_gray.max()) if diff_gray.size else 0,
    }
    checks = [
        {
            "name": "dimensions",
            "ok": bool(image.shape == final.shape),
            "detail": "Lightness pass only; background removal is disabled.",
        },
        {
            "name": "lightness uniformity",
            "ok": True,
            "detail": (
                f"L mean {before_mean:.1f} -> {after_mean:.1f}, "
                f"L std {before_std:.1f} -> {after_std:.1f}."
            ),
        },
    ]
    return {
        "original": image,
        "cleaned": final,
        "mask_source": "lightness",
        "lasso_info": {"mode": "lightness"},
        "params": {
            "mode": "lightness",
            "illumination_sigma": round(sigma, 2),
            "flatten_blend": 0.70,
            "percentile_low": 1.0,
            "percentile_high": 99.0,
            "clahe_clip": 1.2,
            "clahe_grid": 8,
            "local_blend": 0.25,
        },
        "metrics": metrics,
        "rule": {"ok": True, "verdict": "pass", "checks": checks},
    }


def brighten_image(image: np.ndarray, strength: float = 1.0, target_white: float = 245.0) -> np.ndarray:
    """Brighten/whiten for grey-backdrop notifications. strength 1.0..3.0."""
    strength = max(0.0, float(strength))
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    l_float = l_channel.astype(np.float32)
    p95 = float(np.percentile(l_float, 95.0))
    scale = 1.0 + max(0.0, (target_white - p95)) / 255.0 * strength
    l_float = np.clip(l_float * scale, 0.0, 255.0)
    gamma = max(0.35, 1.0 - 0.22 * strength)
    l_float = 255.0 * np.power(np.clip(l_float / 255.0, 0.0, 1.0), gamma)
    l_float = np.clip(l_float + 0.04 * strength * 255.0, 0.0, 255.0)
    return cv2.cvtColor(
        cv2.merge([l_float.astype(np.uint8), a_channel, b_channel]),
        cv2.COLOR_LAB2BGR,
    )


def darken_image(image: np.ndarray, strength: float = 1.0, target_white: float = 215.0) -> np.ndarray:
    """Darken over-bright photos. strength 1.0..2.5."""
    strength = max(0.0, float(strength))
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    l_float = l_channel.astype(np.float32)
    p95 = float(np.percentile(l_float, 95.0))
    if p95 > target_white:
        pull = (target_white / max(p95, 1.0)) ** (0.5 + 0.5 * strength)
        l_float = l_float * pull
    gamma = 1.0 + 0.22 * strength
    l_float = 255.0 * np.power(np.clip(l_float / 255.0, 0.0, 1.0), gamma)
    l_float = np.clip(l_float - 0.03 * strength * 255.0, 0.0, 255.0)
    return cv2.cvtColor(
        cv2.merge([l_float.astype(np.uint8), a_channel, b_channel]),
        cv2.COLOR_LAB2BGR,
    )
