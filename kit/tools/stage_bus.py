#!/usr/bin/env python3
"""Git-relayed background-removal (stage) bus.

The server normally runs the rembg wash inline, which pins a slow PC. With
``PIPELINE_STAGE_EXTERNAL=1`` the server stops computing and leaves frames
``queued``. This tool moves that work to another machine over git:

    # on the slow/this PC: queue raw frames into stagebus/in/ and push
    python kit/tools/stage_bus.py export
    git add stagebus && git commit -m "stagebus: export N jobs" && git push

    # on the fast/home PC: pull, run the wash, push results back
    git pull
    python kit/tools/stage_bus.py worker --push

    # back on this PC: pull results, copy artifacts into cleanup/, mark done
    git pull
    python kit/tools/stage_bus.py import

Defaults resolve to the install/working tree (this file lives in kit/tools).
Override with --bus/--data/--cleanup or PIPELINE_STAGEBUS / PIPELINE_DATA_ROOT /
PIPELINE_CLEANUP_ROOT. On the worker you only need --bus (and the kit venv with
rembg + the U2Net model).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
KIT = HERE.parents[1]
REPO = HERE.parents[2]
SERVER = KIT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

VALID_MODES = ("wash_heal", "wash", "heal", "clean", "light", "legacy")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_bus() -> Path:
    return Path(os.environ.get("PIPELINE_STAGEBUS", REPO / "stagebus")).resolve()


def _default_data() -> Path:
    return Path(os.environ.get("PIPELINE_DATA_ROOT", REPO / "data")).resolve()


def _default_cleanup() -> Path:
    return Path(os.environ.get("PIPELINE_CLEANUP_ROOT", REPO / "cleanup")).resolve()


def _store(data_dir: Path):
    import batch

    return batch.BatchStore(data_dir)


def _iter_frames(store):
    for item in store.list_items()["items"]:
        barcode = item.get("barcode") or ""
        item_mode = str(item.get("stage_mode") or "").strip().lower()
        mode = item_mode if item_mode in VALID_MODES else batch_stage_mode()
        glass = bool(item.get("glass"))
        transparent = bool(item.get("transparent"))
        for frame in item.get("frames") or []:
            yield barcode, item, mode, glass, transparent, frame


def batch_stage_mode() -> str:
    import batch

    return batch.STAGE_MODE


def _item_meta_for(data_dir: Path, barcode: str, item: dict[str, Any] | None) -> dict[str, Any] | None:
    try:
        from iteminfo import ItemInfoStore

        record = ItemInfoStore(data_dir / "item_meta").get(barcode)
    except Exception:  # noqa: BLE001 - metadata is best-effort
        record = None
    if isinstance(record, dict):
        meta = record.get("item")
        if isinstance(meta, dict) and meta:
            return meta
        fields = {
            key: record.get(key)
            for key in ("title", "description", "condition", "specifications", "category", "brand")
            if record.get(key)
        }
        if fields:
            return fields
    if isinstance(item, dict):
        fields = {
            key: item.get(key)
            for key in ("title", "description", "condition", "specifications", "category", "brand")
            if item.get(key)
        }
        if fields:
            return fields
    return None


def cmd_export(args: argparse.Namespace) -> int:
    import batch

    bus = args.bus
    data = args.data
    store = _store(data)
    made = skipped = 0
    for barcode, item, mode, glass, transparent, frame in _iter_frames(store):
        stage = frame.get("stage") or {}
        if stage.get("status") not in ("queued", "external", ""):
            continue
        stage_id = stage.get("id")
        if not stage_id:
            continue
        source = Path(str(frame.get("path") or ""))
        if not source.is_file():
            print(f"skip {barcode}/{frame.get('frameId')}: source missing ({source})")
            skipped += 1
            continue
        in_dir = bus / "in" / stage_id
        out_dir = bus / "out" / stage_id
        if (out_dir / "done.json").is_file() or (in_dir / "job.json").is_file():
            skipped += 1
            continue
        source_name = "source" + (source.suffix or ".jpg")
        job = {
            "barcode": barcode,
            "frameId": frame.get("frameId"),
            "stageId": stage_id,
            "mode": mode,
            "glass": glass,
            "transparent": transparent,
            "operatorMessage": frame.get("retakeMessage") or "",
            "retakeHints": frame.get("retakeHints") or {},
            "fast": bool(stage.get("fast")),
            "sourceName": source_name,
            "sourcePath": str(source),
            "itemMeta": _item_meta_for(data, barcode, item),
            "exportedAt": _now(),
        }
        if args.dry_run:
            print(f"[dry] export {barcode}/{frame.get('frameId')} mode={mode} glass={glass}")
            made += 1
            continue
        in_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, in_dir / source_name)
        (in_dir / "job.json").write_text(json.dumps(job, indent=2), encoding="utf-8")
        print(f"export {barcode}/{frame.get('frameId')} -> {in_dir.relative_to(bus)} (mode={mode})")
        made += 1
    print(f"\nexported {made} job(s), skipped {skipped}.")
    if made and not args.dry_run:
        print("next: git add stagebus && git commit -m 'stagebus: export' && git push")
    return 0


def _run_git(repo: Path, *args: str) -> int:
    print("git " + " ".join(args))
    return subprocess.call(["git", "-C", str(repo), *args])


def cmd_worker(args: argparse.Namespace) -> int:
    import batch

    bus = args.bus
    in_root = bus / "in"
    out_root = bus / "out"
    jobs = sorted(p for p in in_root.glob("*/job.json") if p.is_file()) if in_root.is_dir() else []
    if not jobs:
        print(f"no jobs in {in_root}")
        return 0
    done = failed = 0
    for job_path in jobs:
        if args.limit and done >= args.limit:
            break
        in_dir = job_path.parent
        try:
            job = json.loads(job_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"skip {in_dir.name}: bad job.json ({exc})")
            failed += 1
            continue
        stage_id = str(job.get("stageId") or in_dir.name)
        out_dir = out_root / stage_id
        if (out_dir / "done.json").is_file():
            print(f"skip {stage_id}: already done")
            continue
        source = in_dir / str(job.get("sourceName") or "source.jpg")
        if not source.is_file():
            print(f"skip {stage_id}: source missing ({source})")
            failed += 1
            continue
        try:
            worker_mode = str(job.get("mode") or "wash_heal")
            # Transparent items are healed/cloned on the real paper, never cut out.
            if bool(job.get("transparent")) and worker_mode in ("wash_heal", "wash", "clean"):
                worker_mode = "heal"
            out = batch.render_to_dir(
                source,
                out_dir,
                mode=worker_mode,
                glass=bool(job.get("glass")),
                fast=bool(job.get("fast")),
                barcode=str(job.get("barcode") or ""),
                frame_id=str(job.get("frameId") or ""),
                stage_id=stage_id,
                hints=job.get("retakeHints") or None,
                original_source=Path(job["originalPath"])
                if job.get("originalPath")
                else None,
                item_meta=job.get("itemMeta") if isinstance(job.get("itemMeta"), dict) else None,
            )
        except Exception as exc:  # noqa: BLE001 - report and continue the batch
            print(f"FAILED {stage_id}: {exc}")
            failed += 1
            continue
        done_doc = {
            "barcode": job.get("barcode"),
            "frameId": job.get("frameId"),
            "stageId": stage_id,
            "stage": out["stage"],
            "result": out["data"],
            "finishedAt": _now(),
        }
        (out_dir / "done.json").write_text(json.dumps(done_doc, indent=2), encoding="utf-8")
        metrics = out["stage"].get("metrics") or {}
        print(
            f"[{done + 1}/{len(jobs)}] {job.get('barcode')}/{job.get('frameId')} "
            f"mode={out['stage'].get('mode')} verdict={(out['stage'].get('rule') or {}).get('verdict')} "
            f"lasso={metrics.get('lasso_diff_level')}"
        )
        done += 1
    print(f"\nworker done: {done} processed, {failed} failed.")
    if args.push and done:
        _run_git(args.repo, "add", str(bus))
        _run_git(args.repo, "commit", "-m", f"stagebus: {done} stage result(s)")
        _run_git(args.repo, "push")
    return 0 if failed == 0 else 1


def _post_stage(server_url: str, barcode: str, frame_id: str, stage: dict[str, Any]) -> bool:
    url = f"{server_url.rstrip('/')}/api/items/{barcode}/frames/{frame_id}/stage-done"
    body = json.dumps({"stage": stage}).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        print(f"  server import failed ({exc}); falling back to direct items.json write")
        return False


def cmd_import(args: argparse.Namespace) -> int:
    bus = args.bus
    cleanup = args.cleanup
    data = args.data
    out_root = bus / "out"
    results = sorted(p for p in out_root.glob("*/done.json") if p.is_file()) if out_root.is_dir() else []
    if not results:
        print(f"no results in {out_root}")
        return 0
    store = None
    imported = 0
    for done_path in results:
        out_dir = done_path.parent
        try:
            doc = json.loads(done_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"skip {out_dir.name}: bad done.json ({exc})")
            continue
        barcode = str(doc.get("barcode") or "")
        frame_id = str(doc.get("frameId") or "")
        stage = doc.get("stage") or {}
        stage_id = str(stage.get("id") or out_dir.name)
        if not barcode or not frame_id:
            print(f"skip {stage_id}: missing barcode/frameId")
            continue
        dest = cleanup / stage_id
        if not args.dry_run:
            dest.mkdir(parents=True, exist_ok=True)
            for item in out_dir.iterdir():
                if item.name == "done.json" or not item.is_file():
                    continue
                shutil.copy2(item, dest / item.name)
        recorded = False
        if not args.dry_run and args.server_url:
            recorded = _post_stage(args.server_url, barcode, frame_id, stage)
        if not recorded and not args.dry_run:
            if store is None:
                store = _store(data)
            store.update_frame(barcode, frame_id, stage=stage)
            recorded = True
        print(
            f"import {barcode}/{frame_id} <- {stage_id} "
            f"mode={stage.get('mode')} status={stage.get('status')}"
            f"{' [dry]' if args.dry_run else ''}"
        )
        imported += 1
        if recorded and not args.dry_run and not args.keep:
            in_dir = bus / "in" / stage_id
            shutil.rmtree(in_dir, ignore_errors=True)
            shutil.rmtree(out_dir, ignore_errors=True)
    print(f"\nimported {imported} result(s) into {cleanup}.")
    if imported and not args.dry_run and not args.keep:
        print("pruned imported jobs from stagebus/. Commit the removal if you push again.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    bus = args.bus
    store = _store(args.data)
    queued = 0
    for item in store.list_items()["items"]:
        for frame in item.get("frames") or []:
            if (frame.get("stage") or {}).get("status") in ("queued", "external"):
                queued += 1
    n_in = len(list((bus / "in").glob("*/job.json"))) if (bus / "in").is_dir() else 0
    n_out = len(list((bus / "out").glob("*/done.json"))) if (bus / "out").is_dir() else 0
    print(f"bus: {bus}")
    print(f"  frames queued/awaiting stage: {queued}")
    print(f"  jobs waiting for worker (in/):  {n_in}")
    print(f"  results waiting for import(out/): {n_out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="stage_bus", description=__doc__)
    sub = parser.add_subparsers(dest="command")

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--bus", type=Path, default=_default_bus())
        p.add_argument("--data", type=Path, default=_default_data())
        p.add_argument("--cleanup", type=Path, default=_default_cleanup())

    export = sub.add_parser("export", help="queue raw frames from items.json into stagebus/in")
    common(export)
    export.add_argument("--dry-run", action="store_true")
    export.set_defaults(func=cmd_export)

    worker = sub.add_parser("worker", help="run the wash on stagebus/in and write stagebus/out")
    common(worker)
    worker.add_argument("--limit", type=int, default=0)
    worker.add_argument("--push", action="store_true", help="git add/commit/push the results")
    worker.add_argument("--repo", type=Path, default=REPO)
    worker.set_defaults(func=cmd_worker)

    import_cmd = sub.add_parser("import", help="copy results into cleanup/ and mark frames done")
    common(import_cmd)
    import_cmd.add_argument(
        "--server-url",
        default=os.environ.get("PIPELINE_SERVER_URL", "http://127.0.0.1:8787"),
    )
    import_cmd.add_argument("--keep", action="store_true", help="keep stagebus files")
    import_cmd.add_argument("--dry-run", action="store_true")
    import_cmd.set_defaults(func=cmd_import)

    status = sub.add_parser("status", help="show queue and bus counts")
    common(status)
    status.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
