"""Batch checks. Run: python bgremover/tests/test_batch.py"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bgremover import engine  # noqa: E402
from bgremover.batch import BatchOptions, collect_images, run_batch  # noqa: E402
from make_fixture import write_fixtures  # noqa: E402


def test_batch_order_and_timestamps() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fixtures = write_fixtures(root / "src", 3)
        out = root / "out"
        events: list[dict] = []
        options = BatchOptions(
            input_dir=Path(fixtures["in"]),
            out_dir=out,
            masks_dir=Path(fixtures["masks"]),
            backend="grabcut",
            order="natural",
        )
        summary = run_batch(options, events.append)

        assert summary["total"] == 3, summary
        assert summary["error"] == 0, summary
        assert summary["ok"] + summary["warn"] == 3, summary

        kinds = [event["type"] for event in events]
        assert kinds[0] == "start", kinds
        assert kinds[-1] == "done", kinds
        assert kinds.count("item_start") == 3, kinds
        assert kinds.count("item_done") == 3, kinds

        outputs = sorted(out.glob("*.png"))
        assert len(outputs) == 3, outputs
        names = [path.name for path in outputs]
        assert names[0].startswith("00001__product_01"), names
        assert names[1].startswith("00002__product_02"), names
        assert names[2].startswith("00003__product_03"), names

        for item in summary["items"]:
            source = Path(item["source"])
            deliverable = Path(item["output"])
            assert deliverable.is_file(), deliverable
            assert abs(source.stat().st_mtime - deliverable.stat().st_mtime) < 1e-6, (
                source,
                deliverable,
            )

        state_dir = Path(summary["state"])
        first = state_dir / summary["items"][0]["id"]
        for name in (
            engine.STAGE,
            engine.PRODUCT,
            engine.PRODUCT_AUTO,
            engine.LASSO,
            engine.OUTLINE,
            engine.LASSO_DIFF,
            engine.RESULT,
            "stage-preview.jpg",
        ):
            assert (first / name).is_file(), name

        manifest = state_dir / "manifest.json"
        assert manifest.is_file()
        data = json.loads(manifest.read_text(encoding="utf-8"))
        assert [item["order"] for item in data["items"]] == [1, 2, 3]
        assert (out / "bgremover-manifest.csv").is_file()


def test_batch_survives_bad_image() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fixtures = write_fixtures(root / "src", 1)
        (Path(fixtures["in"]) / "bad.jpg").write_bytes(b"not an image at all")
        out = root / "out"
        summary = run_batch(
            BatchOptions(
                input_dir=Path(fixtures["in"]),
                out_dir=out,
                masks_dir=Path(fixtures["masks"]),
                backend="grabcut",
            )
        )
        assert summary["total"] == 2, summary
        assert summary["error"] == 1, summary
        assert summary["ok"] + summary["warn"] == 1, summary
        bad = [item for item in summary["items"] if item["status"] == "error"]
        assert bad and "decode" in (bad[0]["error"] or "").lower(), bad


def test_output_must_differ_from_input() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fixtures = write_fixtures(root / "src", 1)
        in_dir = Path(fixtures["in"])
        try:
            run_batch(
                BatchOptions(
                    input_dir=in_dir,
                    out_dir=in_dir,
                    masks_dir=Path(fixtures["masks"]),
                )
            )
        except engine.EngineError as exc:
            assert "differ" in str(exc)
        else:
            raise AssertionError("run_batch should reject output equal to input")


def test_collect_images_excludes_output() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fixtures = write_fixtures(root / "src", 2)
        in_dir = Path(fixtures["in"])
        out = in_dir / "removed"
        out.mkdir()
        (out / "x.png").write_bytes(b"x")
        found = collect_images(in_dir, out, "natural")
        assert len(found) == 2, found


if __name__ == "__main__":
    test_batch_order_and_timestamps()
    test_batch_survives_bad_image()
    test_output_must_differ_from_input()
    test_collect_images_excludes_output()
    print("BATCH_OK")
