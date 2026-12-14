"""Shared fixtures for the Photo Pipeline pytest suite.

The suite imports the server package exactly like ``tools/test_api.py`` does,
but isolates every run into throwaway data/storage/cleanup roots so it never
touches the live ``storage/``, ``cleanup/`` or ``data/`` trees.

Run it with the dev venv (needs ``pytest`` + ``httpx``)::

    .venv\\Scripts\\python -m pytest kit/tests -q

Staging is forced external (``PIPELINE_STAGE_EXTERNAL=1``) so no test ever runs
the CPU-heavy rembg wash; staging tests drive ``batch.render_to_dir`` directly.
"""
from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1]
SERVER = KIT / "server"
REPO = KIT.parent

# Isolate data roots before the server module is imported (module-level default).
_TMP = Path(tempfile.mkdtemp(prefix="pp-pytest-"))
os.environ.setdefault("PIPELINE_DATA_ROOT", str(_TMP / "data"))
os.environ.setdefault("PIPELINE_STORAGE", str(_TMP / "storage"))
os.environ.setdefault("PIPELINE_CLEANUP_ROOT", str(_TMP / "cleanup"))
os.environ.setdefault("PIPELINE_DAILY_ROOT", str(_TMP / "daily"))
os.environ.setdefault("PIPELINE_PART_META", "0")
os.environ.setdefault("PIPELINE_STAGE_EXTERNAL", "1")
os.environ.setdefault("PIPELINE_STAGE_WORKERS", "1")
os.environ.setdefault("PIPELINE_DAILY_AUTO", "0")
os.environ.setdefault("PIPELINE_TOKEN", "")
os.environ.setdefault("PIPELINE_ADMIN_TOKEN", "")
os.environ.setdefault("PIPELINE_BLUR_THRESHOLD", "100")

for path in (str(SERVER), str(KIT / "tests")):
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture(scope="session")
def appmod():
    import app

    return app


@pytest.fixture(scope="session")
def client(appmod):
    from fastapi.testclient import TestClient

    # Plain TestClient: startup lifespan (workers/watchers) is intentionally not
    # entered so tests stay single-process and deterministic.
    return TestClient(appmod.app)


@pytest.fixture
def make_barcode():
    """Unique barcode per test so the shared BatchStore never collides."""
    def _make(prefix: str = "T") -> str:
        return f"{prefix}{uuid.uuid4().hex[:10].upper()}"

    return _make
