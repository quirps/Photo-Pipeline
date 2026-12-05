"""In-process batch job manager.

A job is a background thread running ``batch.run_batch``. Progress events are
kept in memory so the browser can reconnect or poll, and so an edit can rebuild
one item from its stored original and automatic mask.
"""

from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2

from . import engine
from .batch import BatchOptions, public_item, run_batch, write_deliverable


class JobError(ValueError):
    pass


class NotFound(KeyError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Job:
    def __init__(self, options: BatchOptions, state_root: Path):
        self.id = options.job_id
        self.options = options
        self.state = "queued"
        self.created = _now()
        self.started: str | None = None
        self.finished: str | None = None
        self.total = 0
        self.current = 0
        self.counts = {"ok": 0, "warn": 0, "error": 0}
        self.eta: float | None = None
        self.elapsed = 0.0
        self.error: str | None = None
        self.summary: dict[str, Any] | None = None
        self.cancel = False
        self.current_name: str | None = None
        self.input = str(options.input_dir)
        self.out = str(options.out_dir)
        self.state_root = str(state_root)
        self.items: dict[str, dict[str, Any]] = {}
        self.raw: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            options = self.options
            return {
                "id": self.id,
                "state": self.state,
                "created": self.created,
                "started": self.started,
                "finished": self.finished,
                "total": self.total,
                "current": self.current,
                "counts": dict(self.counts),
                "eta": self.eta,
                "elapsed": self.elapsed,
                "error": self.error,
                "input": self.input,
                "out": self.out,
                "state_root": self.state_root,
                "cancelled": self.cancel,
                "backend": options.backend,
                "format": options.fmt,
                "order": options.order,
                "layout": options.layout,
                "limit": options.limit,
                "current_name": self.current_name or self._current_name(),
            }

    def _current_name(self) -> str | None:
        ordered = sorted(self.items.values(), key=lambda item: item["order"])
        if not ordered:
            return None
        running = [item for item in ordered if item.get("status") == "running"]
        if running:
            return running[0]["name"]
        last = ordered[-1]
        return last["name"]

    def items_list(self) -> list[dict[str, Any]]:
        with self.lock:
            return sorted((dict(item) for item in self.items.values()), key=lambda i: i["order"])


class JobManager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    # -- lifecycle --------------------------------------------------------- #

    def create(self, options: BatchOptions) -> Job:
        state_root = options.out_dir / ".bgremover" / options.job_id
        job = Job(options, state_root)
        with self.lock:
            self.jobs[job.id] = job
        thread = threading.Thread(target=self._run, args=(job,), daemon=True, name=f"bg-{job.id}")
        thread.start()
        return job

    def _run(self, job: Job) -> None:
        with job.lock:
            job.state = "running"
            job.started = _now()

        def on_event(event: dict[str, Any]) -> None:
            with job.lock:
                job.events.append(event)
                kind = event.get("type")
                if kind == "start":
                    job.total = event.get("total", 0)
                    job.input = event.get("input", job.input)
                    job.out = event.get("out", job.out)
                elif kind == "item_start":
                    job.current = max(0, int(event.get("index", 1)) - 1)
                    item = event.get("item") or {}
                    job.current_name = item.get("name")
                elif kind == "item_done":
                    job.current = event.get("index", job.current)
                    job.counts = event.get("counts", job.counts)
                    job.eta = event.get("eta")
                    job.elapsed = event.get("elapsed", job.elapsed)
                    item = event.get("item")
                    if item:
                        job.current_name = item["name"]
                        job.items[item["id"]] = item
                elif kind == "done":
                    job.summary = event.get("summary")
                    job.elapsed = event.get("summary", {}).get("elapsed_seconds", job.elapsed)
                    job.state = "cancelled" if event.get("summary", {}).get("cancelled") else "done"
                    job.finished = _now()
                    job.current_name = None

        try:
            run_batch(job.options, on_event, should_cancel=lambda: job.cancel)
        except Exception as exc:  # noqa: BLE001 - the job records the cause
            with job.lock:
                job.state = "error"
                job.error = str(exc)
                job.finished = _now()
                job.events.append({"type": "error", "message": str(exc)})
        finally:
            with job.lock:
                if job.state in ("queued", "running"):
                    job.state = "done"
                    job.finished = _now()

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.get(job_id)
        with job.lock:
            if job.state in ("queued", "running"):
                job.cancel = True
            return job.snapshot()

    # -- access ------------------------------------------------------------ #

    def get(self, job_id: str) -> Job:
        with self.lock:
            job = self.jobs.get(job_id)
        if job is None:
            raise NotFound(job_id)
        return job

    def list(self) -> list[dict[str, Any]]:
        with self.lock:
            jobs = list(self.jobs.values())
        return sorted(
            (job.snapshot() for job in jobs),
            key=lambda item: item.get("created") or "",
            reverse=True,
        )

    def events_since(self, job_id: str, index: int) -> tuple[list[dict[str, Any]], int, str]:
        job = self.get(job_id)
        with job.lock:
            events = job.events[index:]
            state = job.state
        return events, len(job.events), state

    def items(self, job_id: str) -> list[dict[str, Any]]:
        return self.get(job_id).items_list()

    def item(self, job_id: str, item_id: str) -> dict[str, Any]:
        job = self.get(job_id)
        with job.lock:
            item = job.items.get(item_id)
        if item is None:
            meta = self._load_meta(job, item_id)
            item = public_item(meta, job.id)
        return item

    def artifact(self, job_id: str, item_id: str, name: str) -> Path:
        job = self.get(job_id)
        if name not in engine.ARTIFACT_NAMES:
            raise NotFound(name)
        path = Path(job.state_root) / item_id / name
        if not path.is_file():
            raise NotFound(name)
        return path

    # -- manual edits ------------------------------------------------------ #

    def _load_meta(self, job: Job, item_id: str) -> dict[str, Any]:
        with job.lock:
            if item_id in job.raw:
                return job.raw[item_id]
        state_dir = Path(job.state_root) / item_id
        if not (state_dir / engine.RESULT).is_file():
            raise NotFound(item_id)
        meta = engine.load_result(state_dir)
        meta.setdefault("artifacts", list(engine.ARTIFACT_NAMES))
        with job.lock:
            job.raw[item_id] = meta
        return meta

    def edit(self, job_id: str, item_id: str, edits: dict[str, Any]) -> dict[str, Any]:
        job = self.get(job_id)
        meta = self._load_meta(job, item_id)
        state_dir = Path(job.state_root) / item_id
        try:
            original_path = engine.find_original(state_dir)
        except engine.EngineError as exc:
            raise JobError(str(exc)) from exc
        original_bytes = original_path.read_bytes()
        original = engine.read_image(original_path)
        auto = cv2.imread(str(state_dir / engine.PRODUCT_AUTO), cv2.IMREAD_GRAYSCALE)
        if auto is None:
            raise JobError("automatic mask is missing; run the batch again")

        params = meta.get("params") or {}
        backend = params.get("backend", job.options.backend)
        dilate = int(params.get("dilate", job.options.dilate))
        feather = float(params.get("feather", job.options.feather))

        regions = edits.get("regions", []) if isinstance(edits, dict) else []
        strokes = edits.get("strokes", []) if isinstance(edits, dict) else []
        clean_edits = {"strokes": strokes, "regions": regions}

        result, _product, region_infos = engine.render_with_edits(
            original, auto, clean_edits, backend=backend, dilate=dilate, feather=feather
        )
        result["auto_product"] = auto
        result["mask_source"] = meta.get("mask_source")
        result["lasso_info"] = meta.get("lasso_info") or {}
        result["params"] = {**params, "edits": clean_edits}
        assessment = engine.assess(result)

        engine.save_artifacts(state_dir, result, original_bytes, original_path.suffix)
        out_path = Path(meta["output"])
        write_deliverable(out_path, result["cleaned"], job.options.fmt)
        self._apply_source_mtime(out_path, meta)

        meta.update(
            {
                "status": "ok" if assessment["level"] == "ok" else assessment["level"],
                "metrics": result["metrics"],
                "background": result.get("background"),
                "rule": result["rule"],
                "hard_gate": result["hard_gate"],
                "assessment": assessment,
                "edits": clean_edits,
                "region_info": region_infos,
                "output_mtime": out_path.stat().st_mtime if out_path.exists() else None,
            }
        )
        engine.write_result(state_dir, meta)
        item = public_item(meta, job.id)
        with job.lock:
            job.raw[item_id] = meta
            job.items[item_id] = item
            job.events.append({"type": "item_updated", "item": item})
        return item

    def reset(self, job_id: str, item_id: str) -> dict[str, Any]:
        return self.edit(job_id, item_id, {"strokes": [], "regions": []})

    def accept(self, job_id: str, item_id: str, accepted: bool) -> dict[str, Any]:
        job = self.get(job_id)
        meta = self._load_meta(job, item_id)
        meta["accepted"] = bool(accepted)
        engine.write_result(Path(job.state_root) / item_id, meta)
        item = public_item(meta, job.id)
        with job.lock:
            job.raw[item_id] = meta
            job.items[item_id] = item
            job.events.append({"type": "item_updated", "item": item})
        return item

    @staticmethod
    def _apply_source_mtime(out_path: Path, meta: dict[str, Any]) -> None:
        mtime = meta.get("source_mtime")
        if mtime is None:
            return
        try:
            os.utime(out_path, (float(mtime), float(mtime)))
            meta["output_mtime"] = out_path.stat().st_mtime
        except OSError:
            pass
