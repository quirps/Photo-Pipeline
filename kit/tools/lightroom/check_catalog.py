import os
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CAT = Path(os.path.expandvars(
    r"%USERPROFILE%\Pictures\Lightroom\new catalog may26\new catalog may26.lrcat"))
OUT = ROOT / "out"

BAD_PATTERNS = [
    ("black globals", re.compile(r"\bExposure2012\s*=\s*-5(?:[,\s])")),
    ("black contrast", re.compile(r"\bContrast2012\s*=\s*-100\b")),
    ("black highlights", re.compile(r"\bHighlights2012\s*=\s*-100\b")),
    ("black shadows", re.compile(r"\bShadows2012\s*=\s*-100\b")),
    ("black whites", re.compile(r"\bWhites2012\s*=\s*-100\b")),
    ("black blacks", re.compile(r"\bBlacks2012\s*=\s*-100\b")),
    ("local boost", re.compile(r"\blocal_Exposure\s*=\s*4(?:[.\d])")),
]


def load_stems():
    p = ROOT / "paths.txt"
    if not p.exists():
        return []
    stems = []
    for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            stems.append(Path(line).stem)
    return stems


def read_catalog():
    uri = "file:" + CAT.as_posix() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=30)


def main():
    stems = load_stems()
    problems = []
    interrupted = []
    if not CAT.exists():
        print("catalog missing: " + str(CAT))
        return 2
    con = read_catalog()
    for stem in stems:
        row = con.execute(
            "select d.text from Adobe_images i "
            "join AgLibraryFile f on i.rootFile=f.id_local "
            "join Adobe_imageDevelopSettings d on d.image=i.id_local "
            "where f.baseName=?", (stem,)).fetchone()
        if not row or not row[0]:
            problems.append((stem, "no develop settings in catalog"))
            continue
        text = row[0]
        for name, pat in BAD_PATTERNS:
            if pat.search(text):
                problems.append((stem, "leftover " + name))

        tel_dir = OUT / "telemetry" / stem
        if tel_dir.is_dir() and not (tel_dir / "telemetry.json").exists():
            interrupted.append(stem)

        masks_before_path = tel_dir / "masks_before.json"
        if masks_before_path.exists():
            raw_before = masks_before_path.read_text(encoding="utf-8")
            before_ids = set(re.findall(
                r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
                raw_before))
            cur_ids = set(re.findall(
                r'MaskID\s*=\s*"([0-9A-Fa-f-]{36})"', text))
            extra = sorted(cur_ids - before_ids)
            if extra:
                problems.append((stem, "leftover temp mask(s): " + ", ".join(extra)))
    con.close()

    state_lines = 0
    if (OUT / "state.tsv").exists():
        state_lines = len([
            l for l in (OUT / "state.tsv").read_text(encoding="utf-8", errors="ignore").splitlines()
            if l.strip()])
    orig = len(list((OUT / "orig").glob("*"))) if (OUT / "orig").is_dir() else 0
    masks = len(list((OUT / "mask").glob("*"))) if (OUT / "mask").is_dir() else 0

    print(f"batch stems: {len(stems)}  state entries: {state_lines}  orig: {orig}  mask: {masks}")
    if interrupted:
        print("interrupted items (will be recovered on next run): " + ", ".join(interrupted))
    if (ROOT / "stop.flag").exists():
        print("WARNING: stop.flag is present; a new batch would stop immediately. Delete it to run.")
    if problems:
        print(f"CATALOG PROBLEMS: {len(problems)}")
        for stem, what in problems[:50]:
            print(f"  {stem}: {what}")
        return 1
    print("catalog clean: no leftover temp masks or batch develop edits")
    return 0


if __name__ == "__main__":
    sys.exit(main())
