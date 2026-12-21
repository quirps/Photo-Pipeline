"""Learned shadow-matte model (optional, env-gated) for product-on-paper staging.

The deterministic wash pipeline keys the product with u2net, which includes
attached cast/contact shadow as part of the "product". This module adds an
optional small CNN that predicts a shadow probability map from paper-relative
features (luminance ratio vs clean paper, chroma deviation, texture, edge) and
removes shadow-only pixels from the product mask before the wash runs.

Enable with:
  PIPELINE_SHADOW_MODEL=1
  PIPELINE_SHADOW_MODEL_PATH=<repo>\\kit\\models\\shadow_matte.pt (or .onnx)

The model is trained by kit\\tools\\shadow_model\\train.py on synthetic shadows
rendered over clean paper plates (see kit\\tools\\shadow_model\\dataset.py).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import cv2
import numpy as np

FEATURE_CHANNELS = 9
DEFAULT_THRESHOLD = 0.5
DEFAULT_MAX_PEEL_FRAC = 0.35
DEFAULT_BAND_PCT = 0.0

_MODEL_CACHE: dict[str, Any] = {}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def shadow_model_enabled() -> bool:
    return str(os.environ.get("PIPELINE_SHADOW_MODEL", "0")).strip().lower() not in (
        "",
        "0",
        "false",
        "no",
    )


def shadow_model_path() -> Path:
    raw = os.environ.get("PIPELINE_SHADOW_MODEL_PATH", "").strip()
    if raw:
        p = Path(raw)
        if not p.is_absolute():
            p = _repo_root() / p
        return p
    root = _repo_root()
    for name in ("shadow_matte.pt", "shadow_matte.onnx"):
        p = root / "kit" / "models" / name
        if p.is_file():
            return p
    return root / "kit" / "models" / "shadow_matte.pt"


def estimate_paper(lab: np.ndarray, sat: np.ndarray) -> tuple[float, float, float]:
    """Robust clean-paper level (L, a, b) from bright neutral pixels."""
    L = lab[:, :, 0]
    a = lab[:, :, 1]
    b = lab[:, :, 2]
    bright = L >= float(np.percentile(L, 55))
    neutral = sat < 50
    cand = bright & neutral
    if float(cand.mean()) < 0.04:
        cand = L >= float(np.percentile(L, 80))
    if int(cand.sum()) < 64:
        return float(np.median(L)), float(np.median(a)), float(np.median(b))
    lc = L[cand]
    paper_l = float(np.percentile(lc, 88))
    top = cand & (L >= float(np.percentile(lc, 60)))
    return paper_l, float(np.median(a[top])), float(np.median(b[top]))


def compute_features(image_bgr: np.ndarray) -> np.ndarray:
    """Paper-relative features [H, W, 9] float32 for the shadow matte CNN."""
    lab = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    L = lab[:, :, 0]
    a = lab[:, :, 1] - 128.0
    b = lab[:, :, 2] - 128.0
    hsv = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2HSV)
    S = hsv[:, :, 1].astype(np.float32)
    paper_l, paper_a, paper_b = estimate_paper(lab, S)
    paper_l = max(paper_l, 5.0)
    rl = np.clip(L / paper_l, 0.0, 1.3)
    da = np.clip((a - (paper_a - 128.0)) / 24.0, -2.0, 2.0)
    db = np.clip((b - (paper_b - 128.0)) / 24.0, -2.0, 2.0)
    mean = cv2.blur(L, (5, 5))
    sq = cv2.blur(L * L, (5, 5))
    std = np.sqrt(np.maximum(sq - mean * mean, 0.0))
    texture = np.clip(std / 24.0, 0.0, 2.5)
    gx = cv2.Sobel(L, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(L, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.clip(cv2.magnitude(gx, gy) / 128.0, 0.0, 2.5)
    hp = np.clip(np.abs(L - cv2.GaussianBlur(L, (0, 0), 1.5)) / 24.0, 0.0, 2.5)
    dark = np.clip(1.0 - rl, 0.0, 1.0)
    feats = np.stack(
        [L / 255.0, rl, da, db, S / 255.0, texture, grad, hp, dark], axis=-1
    )
    return feats.astype(np.float32)


def _build_torch_model(in_ch: int = FEATURE_CHANNELS, base: int = 24):
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    class DSBlock(nn.Module):
        def __init__(self, cin: int, cout: int, stride: int = 1):
            super().__init__()
            self.dw = nn.Conv2d(
                cin, cin, 3, stride=stride, padding=1, groups=cin, bias=False
            )
            self.dw_bn = nn.BatchNorm2d(cin)
            self.pw = nn.Conv2d(cin, cout, 1, bias=False)
            self.pw_bn = nn.BatchNorm2d(cout)
            self.res = stride == 1 and cin == cout

        def forward(self, x):
            y = F.relu(self.dw_bn(self.dw(x)), inplace=True)
            y = self.pw_bn(self.pw(y))
            if self.res:
                y = y + x
            return F.relu(y, inplace=True)

    class ShadowUNet(nn.Module):
        def __init__(self, in_ch: int = FEATURE_CHANNELS, base: int = 24):
            super().__init__()
            self.stem = nn.Sequential(
                nn.Conv2d(in_ch, base, 3, padding=1, bias=False),
                nn.BatchNorm2d(base),
                nn.ReLU(inplace=True),
            )
            self.e1 = DSBlock(base, base)
            self.e2 = DSBlock(base, base * 2, stride=2)
            self.e3 = DSBlock(base * 2, base * 4, stride=2)
            self.e4 = DSBlock(base * 4, base * 6, stride=2)
            self.bot = DSBlock(base * 6, base * 8, stride=2)
            self.d4 = DSBlock(base * 8 + base * 6, base * 6)
            self.d3 = DSBlock(base * 6 + base * 4, base * 4)
            self.d2 = DSBlock(base * 4 + base * 2, base * 2)
            self.d1 = DSBlock(base * 2 + base, base)
            self.head = nn.Conv2d(base, 1, 1)

        def forward(self, x):
            s1 = self.e1(self.stem(x))
            s2 = self.e2(s1)
            s3 = self.e3(s2)
            s4 = self.e4(s3)
            b = self.bot(s4)
            u4 = F.interpolate(b, size=s4.shape[-2:], mode="bilinear", align_corners=False)
            u4 = self.d4(torch.cat([u4, s4], dim=1))
            u3 = F.interpolate(u4, size=s3.shape[-2:], mode="bilinear", align_corners=False)
            u3 = self.d3(torch.cat([u3, s3], dim=1))
            u2 = F.interpolate(u3, size=s2.shape[-2:], mode="bilinear", align_corners=False)
            u2 = self.d2(torch.cat([u2, s2], dim=1))
            u1 = F.interpolate(u2, size=s1.shape[-2:], mode="bilinear", align_corners=False)
            u1 = self.d1(torch.cat([u1, s1], dim=1))
            return self.head(u1)

    return ShadowUNet(in_ch=in_ch, base=base)


def _load_model(path: Path) -> Any:
    key = f"{path}|{path.stat().st_mtime if path.is_file() else 0}"
    if key in _MODEL_CACHE:
        return _MODEL_CACHE[key]
    if not path.is_file():
        raise FileNotFoundError(f"shadow model not found: {path}")
    if path.suffix.lower() == ".onnx":
        import onnxruntime as ort

        sess = ort.InferenceSession(
            str(path), providers=["CPUExecutionProvider"]
        )
        entry = {"kind": "onnx", "sess": sess, "name": sess.get_inputs()[0].name}
    else:
        import torch

        ckpt = torch.load(str(path), map_location="cpu", weights_only=False)
        base = int(ckpt.get("base", 24))
        in_ch = int(ckpt.get("in_ch", FEATURE_CHANNELS))
        model = _build_torch_model(in_ch=in_ch, base=base)
        state = ckpt.get("state_dict", ckpt)
        model.load_state_dict(state)
        model.eval()
        entry = {"kind": "torch", "model": model, "torch": torch}
    _MODEL_CACHE.clear()
    _MODEL_CACHE[key] = entry
    return entry


def shadow_prob_map(
    image_bgr: np.ndarray,
    path: str | Path | None = None,
    work_dim: int = 512,
) -> np.ndarray:
    """Predict shadow probability [H, W] float32 in [0, 1] for the original."""
    model_path = Path(path) if path else shadow_model_path()
    entry = _load_model(model_path)
    h, w = image_bgr.shape[:2]
    longest = max(h, w)
    if longest > work_dim:
        scale = work_dim / float(longest)
        small = cv2.resize(
            image_bgr,
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        small = image_bgr
    feats = compute_features(small)
    inp = feats.transpose(2, 0, 1)[None].astype(np.float32)
    if entry["kind"] == "onnx":
        out = entry["sess"].run(None, {entry["name"]: inp})[0]
        logits = np.asarray(out)[0, 0]
        prob = 1.0 / (1.0 + np.exp(-np.clip(logits, -30, 30)))
    else:
        torch = entry["torch"]
        with torch.no_grad():
            x = torch.from_numpy(inp)
            logits = entry["model"](x)[0, 0].cpu().numpy()
        prob = 1.0 / (1.0 + np.exp(-np.clip(logits, -30, 30)))
    prob = prob.astype(np.float32)
    if prob.shape[:2] != (h, w):
        prob = cv2.resize(prob, (w, h), interpolation=cv2.INTER_LINEAR)
    prob = cv2.GaussianBlur(prob, (0, 0), 1.2)
    return np.clip(prob, 0.0, 1.0).astype(np.float32)


def refine_mask_with_shadow_model(
    image_bgr: np.ndarray,
    mask: np.ndarray,
    threshold: float | None = None,
    max_peel_frac: float | None = None,
    prob_map: np.ndarray | None = None,
    model_path: str | Path | None = None,
    band_pct: float | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Remove predicted shadow pixels from the product mask.

    Only peel components touching the mask silhouette (shadow hangs off the
    product edge), never isolated dark regions inside the product. Peel area is
    capped at ``max_peel_frac`` of the mask and optionally limited to an outer
    rim band (``band_pct`` of the short side) so a bad prediction on a dark
    product interior cannot erase the product body.
    """
    info: dict[str, Any] = {
        "enabled": True,
        "peeled_pixels": 0,
        "peeled_fraction": 0.0,
        "candidate_pixels": 0,
        "components": 0,
        "threshold": float(DEFAULT_THRESHOLD if threshold is None else threshold),
        "band_px": 0,
        "aborted": False,
    }
    if mask is None or not (mask > 0).any():
        info["aborted"] = True
        return mask, info
    thr = float(
        os.environ.get("PIPELINE_SHADOW_MODEL_THRESHOLD", DEFAULT_THRESHOLD)
        if threshold is None
        else threshold
    )
    max_frac = float(
        os.environ.get("PIPELINE_SHADOW_MODEL_MAX_PEEL", DEFAULT_MAX_PEEL_FRAC)
        if max_peel_frac is None
        else max_peel_frac
    )
    band_value = float(
        os.environ.get("PIPELINE_SHADOW_MODEL_BAND_PCT", DEFAULT_BAND_PCT)
        if band_pct is None
        else band_pct
    )
    info["threshold"] = thr
    try:
        prob = prob_map if prob_map is not None else shadow_prob_map(image_bgr, path=model_path)
    except Exception as exc:  # noqa: BLE001 - optional model
        info["aborted"] = True
        info["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return mask, info
    m = mask > 0
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
    boundary = m & (cv2.dilate((~m).astype(np.uint8), kernel) > 0)
    peel = m & (prob > thr)
    if band_value > 0.0:
        short = float(min(mask.shape[:2]))
        band_px = max(1, int(round(short * band_value / 100.0)))
        info["band_px"] = band_px
        dist_in = cv2.distanceTransform(m.astype(np.uint8), cv2.DIST_L2, 3)
        peel = peel & (dist_in <= float(band_px))
    info["candidate_pixels"] = int(peel.sum())
    if not peel.any():
        return mask, info
    num, labels, stats, _ = cv2.connectedComponentsWithStats(
        peel.astype(np.uint8), connectivity=8
    )
    keep = np.zeros_like(peel)
    comps = 0
    for c in range(1, num):
        comp = labels == c
        if (comp & boundary).any():
            keep |= comp
            comps += 1
    peel = keep
    info["components"] = comps
    if not peel.any():
        return mask, info
    cap = int(max_frac * int(m.sum()))
    if int(peel.sum()) > cap >= 0:
        flat = np.flatnonzero(peel.ravel())
        vals = prob.ravel()[flat]
        order = np.argsort(-vals, kind="stable")[:cap]
        limited = np.zeros_like(peel.ravel())
        limited[flat[order]] = True
        peel = limited.reshape(peel.shape)
    out = mask.copy()
    out[peel] = 0
    peeled = int(peel.sum())
    info["peeled_pixels"] = peeled
    info["peeled_fraction"] = round(peeled / max(1, int(m.sum())), 6)
    return out, info
