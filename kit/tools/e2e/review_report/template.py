"""Standard review report page assembler for Photo Pipeline.

Usage from a builder script:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(ROOT / "kit" / "tools" / "e2e" / "review_report"))
    import template

    template.write_report(
        Path("validation/<run>/report/index.html"),
        "Batch 2026-12-17 review — Photo Pipeline",
        body_html,            # header + <main class="wrap"> sections + footer
        ids=[c["id"] for c in cases],
    )

The page gets the canonical warm-paper report stylesheet, the lightbox + loupe
markup, and report.js (wipe, variant toggle, lightbox, hover close-up loupe,
filters/sort, auto-saving verdicts/comments via /api/reviews).
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CSS = (HERE / "report.css").read_text(encoding="utf-8")
JS = (HERE / "report.js").read_text(encoding="utf-8")

LIGHTBOX_AND_LOUPE = """<div class="lightbox" id="lightbox" aria-hidden="true">
  <div class="lb-bar"><div><code id="lb-title"></code> <span id="lb-meta"></span></div>
    <div class="lb-actions"><button type="button" id="lb-close">Close (Esc)</button></div>
  </div>
  <div class="lightbox-body" id="lb-body">
    <div class="lb-pane" id="pane-orig"><img id="lb-orig" alt="Original"><span class="lb-cap">Original</span></div>
    <div class="lb-pane" id="pane-final"><img id="lb-final" alt="Result"><span class="lb-cap" id="lb-final-cap">Result</span></div>
    <div class="lb-pane" id="pane-without"><img id="lb-without" alt="Alternative result"><span class="lb-cap" id="lb-without-cap">Without meta</span></div>
    <div class="lb-pane" id="pane-diff"><img id="lb-diff" alt="Diff"><span class="lb-cap" id="lb-diff-cap">Diff</span></div>
  </div>
</div>
<div class="loupe" id="loupe" aria-hidden="true"><div class="loupe-layer" id="loupe-before"></div><div class="loupe-layer" id="loupe-after"></div><span class="loupe-zoom" id="loupe-zoom"></span></div>
"""


def page_html(title: str, body_html: str, extra_script: str = "") -> str:
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{title}</title>\n<style>\n{CSS}\n</style>\n</head>\n<body>\n"
        f"{body_html}\n"
        f"{LIGHTBOX_AND_LOUPE}\n"
        f"<script>\n{JS}\n</script>\n"
        + (f"<script>\n{extra_script}\n</script>\n" if extra_script else "")
        + "</body>\n</html>\n"
    )


def write_report(
    out_file: Path,
    title: str,
    body_html: str,
    *,
    ids: list[str] | None = None,
    extra_script: str = "",
) -> Path:
    out_file = Path(out_file)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(page_html(title, body_html, extra_script), encoding="utf-8")
    if ids is not None:
        ids_file = out_file.parent / "ids.json"
        ids_file.write_text(json.dumps(sorted(set(str(x) for x in ids)), ensure_ascii=False, indent=2), encoding="utf-8")
    return out_file
