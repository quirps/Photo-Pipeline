"""Build a self-contained HTML gallery for a folder of staged image outputs.

Every processed image should be reviewable at a glance. Given a directory that
contains ``<name>__<tag>.png`` files (tags such as ``orig``, ``before``,
``wash``, ``heal``, ``changed``, ``diff``), this writes ``index.html`` there with
one card per image, relative image links, and the tags side by side.

Usage::

    .venv-bgremover\\Scripts\\python.exe bgremover\\tools\\make_preview.py --dir <folder>

Prints the absolute path of the generated page.
"""

from __future__ import annotations

import argparse
import html
import re
from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
TAG_ORDER = ["orig", "before", "wash", "heal", "staged", "clean", "light", "changed", "diff"]
TAG_LABELS = {
    "orig": "Original",
    "before": "Before",
    "wash": "Wash",
    "heal": "Healed",
    "staged": "Staged",
    "clean": "Clean",
    "light": "Light",
    "changed": "Changed",
    "diff": "Diff",
}
PATTERN = re.compile(r"^(?P<name>.+)__(?P<tag>[A-Za-z0-9]+)$")

STYLE = """
* { box-sizing: border-box; }
body { margin: 0; background: #101318; color: #e7e9ee;
       font: 14px/1.4 -apple-system, Segoe UI, Roboto, sans-serif; }
header { padding: 18px 22px; position: sticky; top: 0; background: #101318ee;
         border-bottom: 1px solid #262b33; backdrop-filter: blur(6px); z-index: 2; }
header h1 { margin: 0; font-size: 17px; font-weight: 600; }
header p { margin: 4px 0 0; color: #8b93a1; font-size: 12px; }
.grid { display: grid; gap: 16px; padding: 18px 22px 40px;
        grid-template-columns: repeat(auto-fill, minmax(440px, 1fr)); }
.card { background: #171b22; border: 1px solid #262b33; border-radius: 10px;
        overflow: hidden; }
.card h2 { margin: 0; padding: 10px 12px; font-size: 13px; font-weight: 600;
           border-bottom: 1px solid #232833; word-break: break-all; }
.thumbs { display: flex; flex-wrap: wrap; }
.thumb { padding: 8px; flex: 1 1 140px; }
.thumb figure { margin: 0; }
.thumb img { width: 100%; height: 180px; object-fit: contain;
             background: #0c0e12; border-radius: 6px; display: block; }
.thumb figcaption { margin-top: 5px; font-size: 11px; color: #9aa3b2;
                    text-align: center; }
.empty { padding: 30px; color: #8b93a1; }
"""


def build(directory: Path, title: str | None = None) -> Path:
    groups: dict[str, dict[str, Path]] = {}
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() not in IMAGE_EXTS:
            continue
        match = PATTERN.match(path.stem)
        if not match:
            continue
        groups.setdefault(match["name"], {})[match["tag"]] = path

    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        f"<title>{html.escape(title or directory.name)}</title>",
        f"<style>{STYLE}</style></head><body>",
        "<header>",
        f"<h1>{html.escape(title or directory.name)}</h1>",
        f"<p>{len(groups)} image(s) - {html.escape(str(directory))}</p>",
        "</header>",
    ]
    if not groups:
        parts.append("<div class='empty'>No '<name>__<tag>' images found.</div>")
    else:
        parts.append("<div class='grid'>")
        for name, tags in groups.items():
            ordered = [t for t in TAG_ORDER if t in tags]
            ordered += sorted(t for t in tags if t not in TAG_ORDER)
            parts.append("<section class='card'>")
            parts.append(f"<h2>{html.escape(name)}</h2><div class='thumbs'>")
            for tag in ordered:
                src = tags[tag].name
                label = TAG_LABELS.get(tag, tag)
                parts.append(
                    "<div class='thumb'><figure>"
                    f"<a href='{html.escape(src)}'><img src='{html.escape(src)}' "
                    f"loading='lazy' alt='{html.escape(name)} {html.escape(label)}'></a>"
                    f"<figcaption>{html.escape(label)}</figcaption>"
                    "</figure></div>"
                )
            parts.append("</div></section>")
        parts.append("</div>")
    parts.append("</body></html>")

    out = directory / "index.html"
    out.write_text("\n".join(parts), encoding="utf-8")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", action="append", required=True, help="folder(s) with images")
    parser.add_argument("--title", default=None, help="page title for a single folder")
    args = parser.parse_args()
    for raw in args.dir:
        directory = Path(raw)
        if not directory.is_dir():
            print(f"[warn] not a directory: {directory}")
            continue
        out = build(directory, args.title if len(args.dir) == 1 else directory.name)
        print(out.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
