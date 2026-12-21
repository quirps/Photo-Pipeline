"""Train the small U-Net shadow matte CNN on synthetic shadow patches (CPU).

Model architecture and feature extraction live in kit/server/shadow_model.py so
training and staging inference use the exact same code.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "kit" / "server"))

from shadow_model import FEATURE_CHANNELS, _build_torch_model, compute_features  # noqa: E402


def _augment(img_rgb: np.ndarray, lab: np.ndarray, rng: np.random.Generator):
    k = int(rng.integers(0, 4))
    if k:
        img_rgb = np.rot90(img_rgb, k)
        lab = np.rot90(lab, k)
    if rng.random() < 0.5:
        img_rgb = img_rgb[:, ::-1]
        lab = lab[:, ::-1]
    if rng.random() < 0.5:
        img_rgb = img_rgb[::-1]
        lab = lab[::-1]
    img_rgb = np.ascontiguousarray(img_rgb)
    lab = np.ascontiguousarray(lab)
    if rng.random() < 0.7:
        gain = float(rng.uniform(0.88, 1.12))
        img_rgb = np.clip(img_rgb.astype(np.float32) * gain, 0, 255).astype(np.uint8)
    return img_rgb, lab


def _batch_features(images_rgb: list[np.ndarray], labels_u8: list[np.ndarray], rng, augment: bool):
    feats = []
    labels = []
    for img, lab in zip(images_rgb, labels_u8):
        if augment:
            img, lab = _augment(img, lab, rng)
        bgr = np.ascontiguousarray(img[:, :, ::-1])
        feats.append(compute_features(bgr))
        labels.append(lab.astype(np.float32) / 255.0)
    x = np.stack(feats).transpose(0, 3, 1, 2).astype(np.float32)
    y = np.stack(labels)[:, None].astype(np.float32)
    return x, y


def _dice_stats(probs: np.ndarray, labels: np.ndarray) -> dict:
    p = probs > 0.5
    y = labels > 0.5
    tp = float((p & y).sum())
    fp = float((p & ~y).sum())
    fn = float((~p & y).sum())
    dice = (2 * tp) / max(1.0, 2 * tp + fp + fn)
    iou = tp / max(1.0, tp + fp + fn)
    prec = tp / max(1.0, tp + fp)
    rec = tp / max(1.0, tp + fn)
    acc = float((p == y).mean())
    return {
        "dice": round(dice, 4),
        "iou": round(iou, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "pixel_acc": round(acc, 4),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(ROOT / ".ai" / "harness" / "shadow-matte-2026-12-20" / "dataset"))
    ap.add_argument("--out", default=str(ROOT / ".ai" / "harness" / "shadow-matte-2026-12-20" / "train"))
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--base", type=int, default=24)
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--time-limit-min", type=float, default=210.0)
    ap.add_argument("--seed", type=int, default=20261220)
    ap.add_argument("--max-val", type=int, default=700)
    args = ap.parse_args()

    import torch
    import torch.nn.functional as F

    torch.set_num_threads(max(1, args.threads))
    cv2.setNumThreads(1)
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)

    dataset = Path(args.dataset)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    X = np.load(dataset / "X.npy", mmap_mode="r")
    Y = np.load(dataset / "Y.npy", mmap_mode="r")
    meta = [json.loads(line) for line in (dataset / "meta.jsonl").open(encoding="utf-8")]
    train_idx = [i for i, m in enumerate(meta) if m.get("split") == "train"]
    val_idx = [i for i, m in enumerate(meta) if m.get("split") == "val"]
    if not val_idx:
        val_idx = train_idx[::10]
        train_idx = [i for i in train_idx if i not in set(val_idx)]
    if len(val_idx) > args.max_val:
        val_idx = val_idx[: args.max_val]
    if not train_idx:
        print("[train] empty training split", flush=True)
        return 1
    print(
        f"[train] dataset patches={len(meta)} train={len(train_idx)} val={len(val_idx)} "
        f"shape={X.shape} base={args.base} threads={args.threads}",
        flush=True,
    )

    model = _build_torch_model(in_ch=FEATURE_CHANNELS, base=args.base)
    n_params = sum(p.numel() for p in model.parameters())
    optim = torch.optim.Adam(model.parameters(), lr=args.lr)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(optim, T_max=max(1, args.epochs))
    pos_weight = torch.tensor([2.0])
    bce = torch.nn.BCEWithLogitsLoss(pos_weight=pos_weight)

    metrics_path = out_dir / "metrics.jsonl"
    mfh = metrics_path.open("a", encoding="utf-8")
    t0 = time.time()
    global_step = 0
    best_dice = -1.0
    history = []
    print(f"[train] params={n_params:,} start={datetime.now().strftime('%H:%M:%S')}", flush=True)

    for epoch in range(1, args.epochs + 1):
        if time.time() - t0 > args.time_limit_min * 60:
            print("[train] time limit reached before epoch start", flush=True)
            break
        model.train()
        order = rng.permutation(np.array(train_idx))
        ep_loss = 0.0
        ep_batches = 0
        ep_t0 = time.time()
        for b0 in range(0, len(order), args.batch):
            idxs = [int(i) for i in order[b0 : b0 + args.batch]]
            imgs = [np.asarray(X[i]) for i in idxs]
            labs = [np.asarray(Y[i]) for i in idxs]
            x_np, y_np = _batch_features(imgs, labs, rng, augment=True)
            x = torch.from_numpy(x_np)
            y = torch.from_numpy(y_np)
            logits = model(x)
            loss_bce = bce(logits, y)
            prob = torch.sigmoid(logits)
            inter = (prob * y).sum(dim=(1, 2, 3))
            dice_loss = 1.0 - ((2.0 * inter + 1.0) / (prob.sum(dim=(1, 2, 3)) + y.sum(dim=(1, 2, 3)) + 1.0)).mean()
            loss = loss_bce + 0.5 * dice_loss
            optim.zero_grad(set_to_none=True)
            loss.backward()
            optim.step()
            global_step += 1
            ep_loss += float(loss.item())
            ep_batches += 1
            if ep_batches % 10 == 0:
                rate = ep_batches / max(1e-6, time.time() - ep_t0)
                print(
                    f"[train +{int(time.time() - t0)}s] epoch={epoch}/{args.epochs} "
                    f"batch={min(b0 + args.batch, len(order))}/{len(order)} loss={ep_loss / ep_batches:.4f} "
                    f"rate={rate:.2f} b/s",
                    flush=True,
                )
        sched.step()
        train_loss = ep_loss / max(1, ep_batches)

        model.eval()
        all_probs = []
        all_labels = []
        with torch.no_grad():
            for b0 in range(0, len(val_idx), args.batch):
                idxs = [int(i) for i in val_idx[b0 : b0 + args.batch]]
                imgs = [np.asarray(X[i]) for i in idxs]
                labs = [np.asarray(Y[i]) for i in idxs]
                x_np, y_np = _batch_features(imgs, labs, rng, augment=False)
                logits = model(torch.from_numpy(x_np))
                all_probs.append(torch.sigmoid(logits).numpy())
                all_labels.append(y_np)
        probs = np.concatenate(all_probs, axis=0)
        labels = np.concatenate(all_labels, axis=0)
        stats = _dice_stats(probs[:, 0], labels[:, 0])
        row = {
            "epoch": epoch,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "elapsed_s": round(time.time() - t0, 1),
            "epoch_s": round(time.time() - ep_t0, 1),
            "train_loss": round(train_loss, 4),
            "lr": round(float(optim.param_groups[0]["lr"]), 6),
            **stats,
        }
        mfh.write(json.dumps(row) + "\n")
        mfh.flush()
        history.append(row)
        print(f"[train] epoch={epoch} {json.dumps(row)}", flush=True)
        ckpt = {
            "state_dict": model.state_dict(),
            "base": args.base,
            "in_ch": FEATURE_CHANNELS,
            "epoch": epoch,
            "metrics": stats,
            "args": vars(args),
        }
        torch.save(ckpt, out_dir / "last.pt")
        if stats["dice"] > best_dice:
            best_dice = stats["dice"]
            torch.save(ckpt, out_dir / "best.pt")
            print(f"[train] new best dice={best_dice} epoch={epoch}", flush=True)
        if time.time() - t0 > args.time_limit_min * 60:
            print("[train] time limit reached after epoch", flush=True)
            break
    mfh.close()
    summary = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "params": n_params,
        "epochs_completed": len(history),
        "best_dice": best_dice,
        "elapsed_s": round(time.time() - t0, 1),
        "train_patches": len(train_idx),
        "val_patches": len(val_idx),
        "history": history,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"[train] done epochs={len(history)} best_dice={best_dice} elapsed={summary['elapsed_s']}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
