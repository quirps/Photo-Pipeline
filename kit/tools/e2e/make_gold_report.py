#!/usr/bin/env python
"""Build the gold-set birth-mark before/after report at reports/birthmark-2026-12-14."""
from __future__ import annotations

import argparse
import csv
import html
import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[3]


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value)


def save_preview(src: Path, dst: Path, max_size: int) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as image:
        image.draft("RGB", (max_size, max_size))
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
        image.save(dst, "JPEG", quality=80)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--summary", default=str(ROOT / ".ai" / "harness" / "birthmark" / "gold-birefnet-2026-12-14" / "summary.json"))
    ap.add_argument("--gold-set", default=str(ROOT / "gold-set"))
    ap.add_argument("--out", default=str(ROOT / "reports" / "birthmark-2026-12-14"))
    ap.add_argument("--max-size", type=int, default=720)
    args = ap.parse_args()

    summary_path = Path(args.summary)
    gold_root = Path(args.gold_set)
    out_dir = Path(args.out)
    img_dir = out_dir / "img"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    manifest = {
        row["id"]: row
        for row in csv.DictReader((gold_root / "manifest.csv").open(encoding="utf-8"))
    }
    results_dir = summary_path.parent / "images"

    if img_dir.exists():
        shutil.rmtree(img_dir)
    img_dir.mkdir(parents=True, exist_ok=True)

    cases = []
    tasks = []
    missing = []
    for index, rec in enumerate(summary.get("cases") or []):
        tag = str(rec.get("tag") or "")
        row = manifest.get(tag)
        if not row:
            missing.append((tag, "manifest"))
            continue
        original = gold_root / row["gold_path"]
        final = results_dir / f"{tag}__{rec.get('mode')}.jpg"
        if not original.is_file():
            missing.append((tag, f"original {original}"))
            continue
        if not final.is_file():
            missing.append((tag, f"result {final}"))
            continue
        name = f"{slug(tag)}.jpg"
        orig_rel = f"img/orig/{name}"
        final_rel = f"img/final/{name}"
        tasks.append((original, out_dir / orig_rel, args.max_size))
        tasks.append((final, out_dir / final_rel, args.max_size))
        item = dict(rec)
        item.update(
            {
                "tag": tag,
                "slug": slug(tag),
                "bucket": rec.get("bucket") or row.get("bucket") or "",
                "category": rec.get("category") or row.get("category") or "",
                "expected_mode": rec.get("expected_mode") or row.get("expected_mode") or "",
                "orig_rel": orig_rel,
                "final_rel": final_rel,
                "order": index,
            }
        )
        cases.append(item)

    total_tasks = len(tasks)
    done = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(save_preview, src, dst, size) for src, dst, size in tasks]
        for future in futures:
            future.result()
            done += 1
            if done % 100 == 0 or done == total_tasks:
                print(f"previews {done}/{total_tasks}", flush=True)

    paper = [c for c in cases if not c.get("closeup_guard")]
    closeups = [c for c in cases if c.get("closeup_guard")]
    scored = [c for c in paper if (c.get("birthmark_score") or 0) > 0]
    ranked = sorted(cases, key=lambda c: (-(c.get("birthmark_score") or 0.0), c["tag"]))
    top = sorted(paper, key=lambda c: (-(c.get("birthmark_score") or 0.0), c["tag"]))[:20]

    by_bucket = summary.get("by_bucket") or {}
    by_category = summary.get("by_category") or {}
    by_mode = summary.get("by_expected_mode") or {}

    def bucket_rows() -> str:
        rows = []
        for name, stats in sorted(by_bucket.items(), key=lambda kv: -(kv[1].get("paper_birthmark_score_total") or 0)):
            rows.append(
                f"<tr><th scope='row'><code>{esc(name)}</code></th>"
                f"<td class='num'>{stats.get('count', 0)}</td>"
                f"<td class='num'>{stats.get('closeup_cases', 0)}</td>"
                f"<td class='num'>{stats.get('paper_cases', 0)}</td>"
                f"<td class='num'>{stats.get('paper_birthmark_cases', 0)}</td>"
                f"<td class='num'>{stats.get('paper_birthmark_score_total', 0):.2f}</td>"
                f"<td class='num'>{stats.get('paper_birthmark_score_mean', 0):.2f}</td>"
                f"<td class='num'>{stats.get('paper_product_delta_mean', 0):.3f}</td>"
                f"<td class='num'>{stats.get('fallback_cases', 0)}</td></tr>"
            )
        return "\n".join(rows)

    def category_rows() -> str:
        rows = []
        for name, stats in sorted(by_category.items(), key=lambda kv: -(kv[1].get("paper_birthmark_score_mean") or -1)):
            rows.append(
                f"<tr><th scope='row'><code>{esc(name)}</code></th>"
                f"<td class='num'>{stats.get('count', 0)}</td>"
                f"<td class='num'>{stats.get('closeup_cases', 0)}</td>"
                f"<td class='num'>{stats.get('paper_birthmark_cases', 0)}</td>"
                f"<td class='num'>{stats.get('paper_birthmark_score_total', 0):.2f}</td>"
                f"<td class='num'>{stats.get('paper_birthmark_score_mean', 0):.2f}</td>"
                f"<td class='num'>{stats.get('paper_product_delta_mean', 0):.3f}</td>"
                f"<td class='num'>{stats.get('fallback_cases', 0)}</td></tr>"
            )
        return "\n".join(rows)

    top_rows = []
    for rec in top:
        top_rows.append(
            f"<tr><th scope='row'><a href='#card-{esc(rec['slug'])}'><code>{esc(rec['tag'])}</code></a></th>"
            f"<td class='num'>{rec.get('birthmark_score', 0):.2f}</td>"
            f"<td class='num'>{rec.get('birthmark_area_pct', 0):.2f}%</td>"
            f"<td><code>{esc(rec['bucket'])}</code></td>"
            f"<td><code>{esc(rec['category'])}</code></td>"
            f"<td><code>{esc(rec.get('actual_mode') or rec.get('expected_mode') or '')}</code></td>"
            f"<td class='num'>{rec.get('product_delta_mean', 0):.2f}</td></tr>"
        )

    cards = []
    for rec in ranked:
        score = float(rec.get("birthmark_score") or 0.0)
        area = float(rec.get("birthmark_area_pct") or 0.0)
        prod = float(rec.get("product_delta_mean") or 0.0)
        if rec.get("closeup_guard"):
            tone, score_label = "closeup", f"{score:.2f} (close-up)"
            state = "closeup"
        elif score == 0:
            tone, score_label = "good", "0.00"
            state = "clean"
        elif score < 5:
            tone, score_label = "warn", f"{score:.2f}"
            state = "birthmark"
        else:
            tone, score_label = "bad", f"{score:.2f}"
            state = "birthmark"
        badges = [f"<span class='badge'>{esc(rec['bucket'])}</span>", f"<span class='badge'>{esc(rec['category'])}</span>"]
        if rec.get("closeup_guard"):
            badges.append("<span class='badge'>Close-up guarded</span>")
        if rec.get("fallback"):
            badges.append("<span class='badge badge-warn'>Fallback</span>")
        if rec.get("glass"):
            badges.append("<span class='badge'>Glass</span>")
        search = " ".join([rec["tag"], rec["bucket"], rec["category"], rec.get("expected_mode", "")]).lower()
        cards.append(
            f"""<article class="photo-card" id="card-{esc(rec['slug'])}" data-bucket="{esc(rec['bucket'])}" data-category="{esc(rec['category'])}" data-state="{state}" data-fallback="{'1' if rec.get('fallback') else '0'}" data-closeup="{'1' if rec.get('closeup_guard') else '0'}" data-expected="{esc(rec.get('expected_mode') or '')}" data-actual="{esc(rec.get('actual_mode') or '')}" data-score="{score:.2f}" data-area="{area:.2f}" data-prod="{prod:.3f}" data-tag="{esc(rec['tag'])}" data-search="{esc(search)}">
  <div class="compare">
    <img class="after" src="{rec['final_rel']}" alt="Result for {esc(rec['tag'])}" loading="lazy">
    <img class="before" src="{esc(rec['orig_rel'])}" alt="Original for {esc(rec['tag'])}" loading="lazy" style="clip-path: inset(0 50% 0 0)">
    <span class="compare-tag tag-before">Original</span>
    <span class="compare-tag tag-after">Result</span>
  </div>
  <label class="wipe-label"><span class="sr-only">Compare original and result for {esc(rec['tag'])}</span>
    <input type="range" min="0" max="100" value="50" aria-label="Wipe original versus result for {esc(rec['tag'])}">
  </label>
  <div class="card-meta">
    <div class="card-title"><h3><code>{esc(rec['tag'])}</code></h3>{''.join(badges)}<span class="badge badge-marked">Marked</span></div>
    <div class="card-stats">
      <span class="score-chip {tone}">{score_label}</span>
      <span class="muted mono">area {area:.2f}%</span>
      <span class="muted mono">prod Δ {prod:.2f}</span>
      <span class="muted mono">{esc(rec.get('actual_mode') or rec.get('expected_mode') or '')}</span>
    </div>
    <div class="mark-row">
      <label class="mark-toggle"><input type="checkbox" class="mark-check"> Mark for learning</label>
      <span class="save-state" aria-live="polite"></span>
    </div>
    <div class="comment-section" hidden>
      <label>What should we learn from this case?
        <textarea class="comment" rows="2" placeholder="e.g. birth mark on paper, grey outline, product damaged, hanger issue, good result"></textarea>
      </label>
    </div>
  </div>
</article>"""
        )

    ledger_rows = []
    for rec in ranked:
        score = float(rec.get("birthmark_score") or 0.0)
        state = "Close-up" if rec.get("closeup_guard") else ("Clean" if score == 0 else ("Minor patch" if score < 5 else "High"))
        cls = "ok" if state == "Clean" else ("warn" if state == "Minor patch" else ("bad" if state == "High" else "muted-status"))
        ledger_rows.append(
            f"<tr><th scope='row'><a href='#card-{esc(rec['slug'])}'><code>{esc(rec['tag'])}</code></a></th>"
            f"<td><code>{esc(rec['bucket'])}</code></td>"
            f"<td><code>{esc(rec['category'])}</code></td>"
            f"<td><code>{esc(rec.get('expected_mode') or '')}</code></td>"
            f"<td><code>{esc(rec.get('actual_mode') or '')}</code></td>"
            f"<td class='num'>{score:.2f}</td>"
            f"<td class='num'>{float(rec.get('birthmark_area_pct') or 0.0):.2f}%</td>"
            f"<td class='num'>{float(rec.get('product_delta_mean') or 0.0):.2f}</td>"
            f"<td><span class='status status-{cls}'>{state}</span></td></tr>"
        )

    bucket_options = "".join(f"<option value='{esc(name)}'>{esc(name)}</option>" for name in sorted(by_bucket))
    category_options = "".join(f"<option value='{esc(name)}'>{esc(name)}</option>" for name in sorted(by_category))
    generated = datetime.now().isoformat(timespec="seconds")
    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Gold-set birth-mark results — Photo Pipeline</title>
<style>
:root {{ --bg:#f4f1ea; --surface:#fbfaf7; --surface-2:#efebe1; --ink:#1c2521; --muted:#5b665e; --line:#d6d1c3; --line-strong:#b9b3a2; --accent:#0c6653; --accent-soft:#e1efe8; --ok:#1c6b45; --ok-soft:#e1efe5; --warn:#8a5310; --warn-soft:#f7ead7; --bad:#9e3324; --bad-soft:#f6e1db; --shadow:0 1px 2px rgba(28,37,33,.07),0 8px 24px rgba(28,37,33,.05); --radius:8px; --radius-sm:5px; --serif:"Iowan Old Style","Palatino Linotype","Book Antiqua",Palatino,Georgia,serif; --sans:"Segoe UI Variable","Segoe UI",system-ui,-apple-system,sans-serif; --mono:"Cascadia Mono","Cascadia Code",Consolas,ui-monospace,monospace; }}
@media (prefers-color-scheme:dark) {{ :root {{ --bg:#121715; --surface:#1a211d; --surface-2:#202923; --ink:#e9ede6; --muted:#a6b1a8; --line:#303a34; --line-strong:#46524a; --accent:#63c2a8; --accent-soft:#1d3a31; --ok:#74cf98; --ok-soft:#1a3326; --warn:#e3a45e; --warn-soft:#3a2b17; --bad:#ec8a77; --bad-soft:#3a201b; --shadow:0 1px 2px rgba(0,0,0,.35),0 8px 24px rgba(0,0,0,.25); }} }}
* {{ box-sizing:border-box; }}
html {{ scroll-behavior:smooth; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:15px/1.55 var(--sans); -webkit-font-smoothing:antialiased; }}
a {{ color:var(--accent); text-underline-offset:2px; }}
:focus-visible {{ outline:2px solid var(--accent); outline-offset:2px; border-radius:2px; }}
code,.mono {{ font-family:var(--mono); font-size:.92em; }}
.sr-only {{ position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0 0 0 0); }}
.wrap {{ width:min(1240px,calc(100% - 40px)); margin-inline:auto; }}
@media (max-width:640px) {{ .wrap {{ width:calc(100% - 28px); }} }}
.site-head {{ border-bottom:1px solid var(--line); background:var(--surface); }}
.head-row {{ display:flex; align-items:baseline; justify-content:space-between; gap:16px; flex-wrap:wrap; padding:18px 0 14px; }}
.site-head h1 {{ font-family:var(--serif); font-weight:600; font-size:clamp(1.35rem,2.4vw,1.7rem); margin:0; }}
.pill {{ display:inline-flex; align-items:center; gap:6px; border:1px solid var(--line); border-radius:999px; padding:3px 10px; background:var(--bg); font-size:.82rem; color:var(--muted); }}
.dot {{ width:7px; height:7px; border-radius:50%; background:var(--ok); }}
nav.anchors {{ display:flex; gap:4px 18px; flex-wrap:wrap; padding:0 0 12px; font-size:.86rem; }}
nav.anchors a {{ color:var(--muted); text-decoration:none; padding:4px 0; border-bottom:2px solid transparent; }}
nav.anchors a:hover {{ color:var(--ink); border-bottom-color:var(--line-strong); }}
section {{ padding:28px 0 8px; }}
.section-head {{ display:flex; align-items:baseline; justify-content:space-between; gap:16px; flex-wrap:wrap; border-top:1px solid var(--line); padding-top:22px; margin-bottom:16px; }}
.section-head h2 {{ font-family:var(--serif); font-weight:600; font-size:clamp(1.3rem,2.2vw,1.6rem); margin:0; }}
.section-head p {{ margin:0; color:var(--muted); font-size:.88rem; max-width:70ch; }}
.hero {{ padding:34px 0 20px; display:grid; grid-template-columns:minmax(0,1.2fr) minmax(0,.8fr); gap:28px 44px; align-items:end; }}
@media (max-width:860px) {{ .hero {{ grid-template-columns:1fr; }} }}
.eyebrow {{ font-size:.78rem; letter-spacing:.06em; text-transform:uppercase; color:var(--muted); font-weight:600; margin:0 0 8px; }}
.hero-figure {{ font-family:var(--serif); font-size:clamp(3rem,7vw,4.8rem); line-height:.95; letter-spacing:-.035em; font-weight:600; margin:0; }}
.hero-figure .unit {{ font-size:.36em; letter-spacing:0; color:var(--accent); vertical-align:middle; margin-left:4px; }}
.hero-lede {{ font-size:clamp(1rem,1.5vw,1.14rem); margin:14px 0 0; max-width:65ch; }}
.hero-side {{ border-left:3px solid var(--accent); padding:4px 0 4px 18px; }}
.side-stats {{ display:grid; grid-template-columns:repeat(2,auto); gap:8px 26px; margin:0; }}
.side-stats dt {{ font-size:.76rem; color:var(--muted); margin:0 0 2px; }}
.side-stats dd {{ margin:0; font-size:1.25rem; font-weight:650; font-variant-numeric:tabular-nums; }}
.side-note {{ color:var(--muted); font-size:.84rem; margin:12px 0 0; max-width:48ch; }}
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:10px; margin:16px 0 4px; }}
.kpi {{ background:var(--surface); border:1px solid var(--line); border-radius:var(--radius); padding:12px 14px; }}
.kpi dt {{ font-size:.74rem; color:var(--muted); margin:0 0 3px; }}
.kpi dd {{ margin:0; font-size:1.25rem; font-weight:650; font-variant-numeric:tabular-nums; }}
.table-wrap {{ overflow-x:auto; border:1px solid var(--line); border-radius:var(--radius); background:var(--surface); }}
table {{ border-collapse:collapse; width:100%; font-size:.86rem; }}
th,td {{ text-align:left; padding:8px 11px; border-bottom:1px solid var(--line); vertical-align:middle; }}
thead th {{ font-size:.72rem; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); font-weight:650; background:var(--surface-2); position:sticky; top:0; }}
tbody tr:last-child th, tbody tr:last-child td {{ border-bottom:0; }}
tbody th {{ font-weight:500; white-space:nowrap; }}
.num {{ font-family:var(--mono); font-variant-numeric:tabular-nums; text-align:right; white-space:nowrap; }}
.status {{ font-size:.74rem; font-weight:650; padding:2px 7px; border-radius:4px; white-space:nowrap; }}
.status-ok {{ background:var(--ok-soft); color:var(--ok); }}
.status-warn {{ background:var(--warn-soft); color:var(--warn); }}
.status-bad {{ background:var(--bad-soft); color:var(--bad); }}
.status-muted-status {{ background:var(--surface-2); color:var(--muted); }}
.grid-2 {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:20px; }}
@media (max-width:980px) {{ .grid-2 {{ grid-template-columns:1fr; }} }}
.panel {{ background:var(--surface); border:1px solid var(--line); border-radius:var(--radius); padding:14px; }}
.panel h3 {{ margin:0 0 10px; font-size:.95rem; }}
.filters {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:10px; margin-bottom:14px; align-items:end; }}
.filters label {{ font-size:.78rem; color:var(--muted); display:flex; flex-direction:column; gap:4px; }}
.filters select,.filters input {{ font:inherit; color:var(--ink); background:var(--surface); border:1px solid var(--line); border-radius:6px; padding:6px 8px; }}
.showing {{ font-size:.82rem; color:var(--muted); align-self:center; }}
.gallery {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(250px,1fr)); gap:20px 16px; }}
@media (max-width:560px) {{ .gallery {{ grid-template-columns:1fr; }} }}
.photo-card {{ min-width:0; background:var(--surface); border:1px solid var(--line); border-radius:var(--radius); padding:10px; box-shadow:var(--shadow); }}
.photo-card[hidden] {{ display:none; }}
.photo-card:target {{ outline:3px solid var(--accent); outline-offset:2px; }}
.photo-card.marked {{ border-color:var(--accent); box-shadow:0 0 0 2px var(--accent-soft), var(--shadow); }}
.badge-marked {{ display:none; background:var(--accent-soft); color:var(--accent); border-color:var(--accent); }}
.photo-card.marked .badge-marked {{ display:inline-flex; }}
.mark-row {{ display:flex; align-items:center; justify-content:space-between; gap:8px; margin-top:8px; padding-top:8px; border-top:1px solid var(--line); }}
.mark-toggle {{ display:inline-flex; align-items:center; gap:6px; font-size:.78rem; font-weight:600; cursor:pointer; color:var(--ink); }}
.mark-toggle input {{ width:15px; height:15px; accent-color:var(--accent); }}
.save-state {{ font-size:.7rem; color:var(--muted); min-height:1em; }}
.comment-section {{ margin-top:8px; }}
.comment-section[hidden] {{ display:none; }}
.comment-section label {{ display:flex; flex-direction:column; gap:4px; font-size:.74rem; color:var(--muted); }}
.comment-section textarea {{ font:inherit; font-size:.8rem; color:var(--ink); background:var(--bg); border:1px solid var(--line); border-radius:5px; padding:6px 8px; resize:vertical; min-height:58px; width:100%; }}
.chip {{ appearance:none; border:1px solid var(--line); background:var(--surface); color:var(--ink); padding:6px 11px; border-radius:6px; font:inherit; font-size:.82rem; cursor:pointer; }}
.chip:hover {{ border-color:var(--line-strong); }}
.hover-preview {{ display:none; position:fixed; right:20px; top:50%; transform:translateY(-50%); width:min(680px,42vw); aspect-ratio:1/1; border:2px solid var(--line-strong); border-radius:var(--radius); overflow:hidden; background:var(--surface-2); box-shadow:0 16px 48px rgba(0,0,0,.28); z-index:60; pointer-events:none; }}
.hover-preview.show {{ display:block; }}
.hover-preview img {{ position:absolute; inset:0; width:100%; height:100%; object-fit:contain; display:block; }}
.hover-preview .hp-before {{ will-change:clip-path; }}
.hover-caption {{ position:absolute; left:0; right:0; bottom:0; padding:22px 10px 8px; background:linear-gradient(transparent,rgba(15,20,17,.78)); color:#fff; font-size:.8rem; font-family:var(--mono); }}
@media (max-width:900px) {{ .hover-preview {{ display:none !important; }} }}
.compare {{ position:relative; overflow:hidden; border-radius:var(--radius-sm); background:var(--surface-2); aspect-ratio:1/1; }}
.compare img {{ position:absolute; inset:0; width:100%; height:100%; object-fit:contain; display:block; user-select:none; pointer-events:none; }}
.compare .before {{ will-change:clip-path; }}
.compare-tag {{ position:absolute; top:8px; padding:2px 7px; border-radius:4px; font-size:.68rem; font-weight:650; letter-spacing:.03em; text-transform:uppercase; background:rgba(20,26,22,.78); color:#fff; pointer-events:none; }}
.tag-before {{ left:8px; }}
.tag-after {{ right:8px; background:rgba(12,102,83,.9); }}
.wipe-label {{ display:block; margin:8px 2px 0; }}
input[type="range"] {{ width:100%; accent-color:var(--accent); height:22px; cursor:ew-resize; }}
.card-meta {{ padding:8px 2px 0; }}
.card-title {{ display:flex; align-items:center; gap:6px; flex-wrap:wrap; }}
.card-title h3 {{ margin:0; font-size:.86rem; font-weight:650; }}
.card-stats {{ display:flex; align-items:center; gap:8px; margin-top:6px; font-size:.76rem; flex-wrap:wrap; }}
.badge {{ font-size:.68rem; padding:1px 6px; border:1px solid var(--line); border-radius:4px; color:var(--muted); background:var(--bg); }}
.badge-warn {{ color:var(--warn); border-color:var(--warn); }}
.score-chip {{ font-family:var(--mono); font-size:.76rem; font-weight:650; padding:2px 7px; border-radius:4px; border:1px solid transparent; font-variant-numeric:tabular-nums; }}
.score-chip.good {{ background:var(--ok-soft); color:var(--ok); }}
.score-chip.warn {{ background:var(--warn-soft); color:var(--warn); }}
.score-chip.bad {{ background:var(--bad-soft); color:var(--bad); }}
.score-chip.closeup {{ background:var(--surface-2); color:var(--muted); }}
.muted {{ color:var(--muted); }}
.empty-note {{ padding:24px 0; color:var(--muted); display:none; }}
.empty-note.show {{ display:block; }}
details.ledger {{ border:1px solid var(--line); border-radius:var(--radius); background:var(--surface); padding:10px 14px; }}
details.ledger summary {{ cursor:pointer; font-weight:650; }}
details.ledger .table-wrap {{ margin-top:12px; border:0; }}
footer {{ margin-top:42px; border-top:1px solid var(--line); padding:20px 0 34px; color:var(--muted); font-size:.8rem; }}
footer p {{ margin:0 0 6px; max-width:95ch; }}
.command {{ display:block; background:var(--surface-2); border:1px solid var(--line); border-radius:5px; padding:8px 10px; font-family:var(--mono); font-size:.76rem; overflow-x:auto; white-space:nowrap; color:var(--ink); }}
@media (prefers-reduced-motion:reduce) {{ html {{ scroll-behavior:auto; }} }}
</style>
</head>
<body>
<header class="site-head">
  <div class="wrap">
    <div class="head-row">
      <h1>Gold-set birth-mark results</h1>
      <div class="head-status">
        <span class="pill"><span class="dot" aria-hidden="true"></span>Run complete · {esc(generated)}</span>
        <span class="pill">Model · <code>{esc(summary.get('model') or '')}</code></span>
        <span class="pill">{len(cases)} / {summary.get('count', 0)} cases rendered</span>
      </div>
    </div>
    <nav class="anchors" aria-label="Sections">
      <a href="#summary">Summary</a>
      <a href="#breakdowns">Buckets &amp; categories</a>
      <a href="#offenders">Top offenders</a>
      <a href="#gallery">Before / after</a>
      <a href="#ledger">Score ledger</a>
    </nav>
  </div>
</header>
<main>
<div class="wrap">
  <section class="hero" id="summary">
    <div>
      <p class="eyebrow">Full gold set · synthetic birth marks</p>
      <p class="hero-figure">{len(scored)}<span class="unit">paper cases with patches</span></p>
      <p class="hero-lede">Total synthetic birth-mark score <strong>{summary.get('paper_birthmark_score_total', 0):.2f}</strong> across <strong>{len(paper)}</strong> paper cases (mean <strong>{summary.get('paper_birthmark_score_mean', 0):.2f}</strong>). <strong>{len(closeups)}</strong> close-up cases were guarded and are reported separately.</p>
    </div>
    <aside class="hero-side">
      <dl class="side-stats">
        <div><dt>Cases</dt><dd>{len(cases)}</dd></div>
        <div><dt>Total score</dt><dd>{summary.get('paper_birthmark_score_total', 0):.2f}</dd></div>
        <div><dt>Mean score</dt><dd>{summary.get('paper_birthmark_score_mean', 0):.2f}</dd></div>
        <div><dt>Fallbacks</dt><dd>{summary.get('fallback_cases', 0)}</dd></div>
      </dl>
      <p class="side-note">Mode: <code>{esc(summary.get('mode') or '')}</code> · max dim {summary.get('max_dim')} · elapsed {summary.get('elapsed_s', 0):.1f}s · product delta {summary.get('paper_product_delta_mean', 0):.3f}.</p>
    </aside>
  </section>

  <section id="overview">
    <div class="section-head">
      <h2>Overview</h2>
      <p>Paper metrics count non-close-up cases; close-up guarded cases stay in the gallery and ledger.</p>
    </div>
    <dl class="kpis">
      <div class="kpi"><dt>Total cases</dt><dd>{len(cases)}</dd></div>
      <div class="kpi"><dt>Paper cases</dt><dd>{len(paper)}</dd></div>
      <div class="kpi"><dt>Close-up guarded</dt><dd>{len(closeups)}</dd></div>
      <div class="kpi"><dt>Birth-mark cases</dt><dd>{summary.get('paper_birthmark_cases', len(scored))}</dd></div>
      <div class="kpi"><dt>Total score</dt><dd>{summary.get('paper_birthmark_score_total', 0):.2f}</dd></div>
      <div class="kpi"><dt>Mean score</dt><dd>{summary.get('paper_birthmark_score_mean', 0):.2f}</dd></div>
      <div class="kpi"><dt>Product delta</dt><dd>{summary.get('paper_product_delta_mean', 0):.3f}</dd></div>
      <div class="kpi"><dt>Fallbacks</dt><dd>{summary.get('fallback_cases', 0)}</dd></div>
    </dl>
  </section>

  <section id="breakdowns">
    <div class="section-head">
      <h2>Buckets and categories</h2>
      <p>Sorted by worst score. Use the gallery filters to jump to any group and compare original vs result.</p>
    </div>
    <div class="grid-2">
      <div class="panel">
        <h3>By bucket</h3>
        <div class="table-wrap"><table>
          <thead><tr><th>Bucket</th><th class="num">Cases</th><th class="num">Close-up</th><th class="num">Paper</th><th class="num">Scored</th><th class="num">Score</th><th class="num">Mean</th><th class="num">Prod Δ</th><th class="num">FB</th></tr></thead>
          <tbody>{bucket_rows()}</tbody>
        </table></div>
      </div>
      <div class="panel">
        <h3>By expected mode</h3>
        <div class="table-wrap"><table>
          <thead><tr><th>Mode</th><th class="num">Cases</th><th class="num">Close-up</th><th class="num">Paper</th><th class="num">Scored</th><th class="num">Score</th><th class="num">Mean</th><th class="num">Prod Δ</th><th class="num">FB</th></tr></thead>
          <tbody>{"".join(f"<tr><th scope='row'><code>{esc(name)}</code></th><td class='num'>{stats.get('count', 0)}</td><td class='num'>{stats.get('closeup_cases', 0)}</td><td class='num'>{stats.get('paper_cases', 0)}</td><td class='num'>{stats.get('paper_birthmark_cases', 0)}</td><td class='num'>{stats.get('paper_birthmark_score_total', 0):.2f}</td><td class='num'>{stats.get('paper_birthmark_score_mean', 0):.2f}</td><td class='num'>{stats.get('paper_product_delta_mean', 0):.3f}</td><td class='num'>{stats.get('fallback_cases', 0)}</td></tr>" for name, stats in sorted(by_mode.items()))}</tbody>
        </table></div>
      </div>
    </div>
    <div class="panel" style="margin-top:20px">
      <h3>By category</h3>
      <div class="table-wrap"><table>
        <thead><tr><th>Category</th><th class="num">Cases</th><th class="num">Close-up</th><th class="num">Scored</th><th class="num">Score</th><th class="num">Mean</th><th class="num">Prod Δ</th><th class="num">FB</th></tr></thead>
        <tbody>{category_rows()}</tbody>
      </table></div>
    </div>
  </section>

  <section id="offenders">
    <div class="section-head">
      <h2>Top 20 paper offenders</h2>
      <p>Click a photo ID to jump to its before/after card. Lower is better; zero means no introduced patch.</p>
    </div>
    <div class="table-wrap"><table>
      <thead><tr><th>Photo</th><th class="num">Score</th><th class="num">Area</th><th>Bucket</th><th>Category</th><th>Mode</th><th class="num">Prod Δ</th></tr></thead>
      <tbody>{"".join(top_rows)}</tbody>
    </table></div>
  </section>

  <section id="gallery">
    <div class="section-head">
      <h2>Before / after · all {len(cases)} cases</h2>
      <p>Each card wipes between original and result. Filter by bucket, category, or state; sort by score or ID.</p>
    </div>
    <div class="filters">
      <label>Bucket<select id="f-bucket"><option value="">All buckets</option>{bucket_options}</select></label>
      <label>Category<select id="f-category"><option value="">All categories</option>{category_options}</select></label>
      <label>State<select id="f-state"><option value="">All states</option><option value="birthmark">Birth-mark scored</option><option value="clean">Clean (0)</option><option value="closeup">Close-up guarded</option><option value="fallback">Fallback</option><option value="marked">Marked for learning</option></select></label>
      <label>Search<input id="f-search" type="search" placeholder="tag or bucket or category"></label>
      <label>Sort<select id="f-sort"><option value="score">Highest score first</option><option value="tag">Photo ID A–Z</option><option value="bucket">Bucket, then score</option></select></label>
      <span class="showing" id="showing"></span>
      <button class="chip" type="button" id="export-feedback">Export marked JSON</button>
    </div>
    <div class="gallery" id="gallery-grid" data-model="{esc(summary.get('model') or '')}">
{chr(10).join(cards)}
    </div>
    <p class="empty-note" id="empty-note">No cases match these filters.</p>
  </section>

  <section id="ledger">
    <div class="section-head">
      <h2>Score ledger</h2>
      <p>Every case with expected/actual mode, score, area, product delta and state.</p>
    </div>
    <details class="ledger" open>
      <summary>All {len(cases)} cases</summary>
      <div class="table-wrap"><table>
        <thead><tr><th>Photo</th><th>Bucket</th><th>Category</th><th>Expected</th><th>Actual</th><th class="num">Score</th><th class="num">Area</th><th class="num">Prod Δ</th><th>State</th></tr></thead>
        <tbody>{"".join(ledger_rows)}</tbody>
      </table></div>
    </details>
  </section>

  <footer>
    <p>Source: <code>{esc(summary_path.relative_to(ROOT) if summary_path.is_relative_to(ROOT) else summary_path)}</code> · gold set <code>gold-set/manifest.csv</code> · model <code>{esc(summary.get('model') or '')}</code> · generated {esc(generated)}</p>
    <p>Command:</p>
    <code class="command">.venv\\Scripts\\python.exe kit\\tools\\e2e\\birthmark_eval.py --dataset gold-set --expected-modes --max-dim 900 --workers 1 --cache .ai\\harness\\birthmark\\maskcache --out .ai\\harness\\birthmark\\gold-birefnet-2026-12-14</code>
  </footer>
</div>
</main>
<div class="hover-preview" id="hover-preview" aria-hidden="true">
  <img class="hp-after" alt="">
  <img class="hp-before" alt="" style="clip-path: inset(0 50% 0 0)">
  <span class="compare-tag tag-before">Original</span>
  <span class="compare-tag tag-after">Result</span>
  <div class="hover-caption" id="hp-caption"></div>
</div>
<script>
(function () {{
  var cards = Array.prototype.slice.call(document.querySelectorAll('.photo-card'));
  var grid = document.getElementById('gallery-grid');
  var empty = document.getElementById('empty-note');
  var showing = document.getElementById('showing');
  var fb = document.getElementById('f-bucket');
  var fc = document.getElementById('f-category');
  var fs = document.getElementById('f-state');
  var fq = document.getElementById('f-search');
  var fsort = document.getElementById('f-sort');
  var exportBtn = document.getElementById('export-feedback');
  var hoverPreview = document.getElementById('hover-preview');
  var hpAfter = hoverPreview.querySelector('.hp-after');
  var hpBefore = hoverPreview.querySelector('.hp-before');
  var hpCaption = document.getElementById('hp-caption');
  var hpActive = null;
  var MODEL = grid.dataset.model || '';
  var LOCAL_KEY = 'pp-gold-feedback-v1';
  var feedback = {{}};
  var timers = {{}};

  function hpApply() {{
    if (!hpActive) return;
    var slider = hpActive.querySelector('input[type="range"]');
    var v = slider ? Number(slider.value) : 50;
    hpBefore.style.clipPath = 'inset(0 ' + (100 - v) + '% 0 0)';
  }}

  cards.forEach(function (card) {{
    var compare = card.querySelector('.compare');
    var before = card.querySelector('.compare .before');
    var slider = card.querySelector('input[type="range"]');
    if (!before || !slider) return;
    function apply() {{
      var v = Number(slider.value);
      before.style.clipPath = 'inset(0 ' + (100 - v) + '% 0 0)';
      if (hpActive === card) hpApply();
    }}
    slider.addEventListener('input', apply);
    apply();
    if (compare) {{
      compare.addEventListener('mouseenter', function () {{
        hpAfter.src = card.querySelector('.compare .after').src;
        hpBefore.src = before.src;
        hpCaption.textContent = card.dataset.tag + ' · ' + card.dataset.bucket + ' · ' + card.dataset.category;
        hpActive = card;
        hpApply();
        hoverPreview.classList.add('show');
      }});
      compare.addEventListener('mouseleave', function () {{
        if (hpActive === card) {{
          hpActive = null;
          hoverPreview.classList.remove('show');
        }}
      }});
    }}
  }});

  function readLocal() {{
    try {{ return JSON.parse(localStorage.getItem(LOCAL_KEY) || '{{}}'); }} catch (e) {{ return {{}}; }}
  }}
  function writeLocal() {{
    try {{ localStorage.setItem(LOCAL_KEY, JSON.stringify(feedback)); }} catch (e) {{}}
  }}
  function setSaveState(card, text) {{
    var el = card.querySelector('.save-state');
    if (el) el.textContent = text;
  }}
  function setCommentVisibility(card, marked, focus) {{
    card.classList.toggle('marked', marked);
    card.dataset.marked = marked ? '1' : '0';
    var check = card.querySelector('.mark-check');
    if (check) check.checked = marked;
    var section = card.querySelector('.comment-section');
    if (section) section.hidden = !marked;
    if (marked && focus) {{
      var ta = card.querySelector('.comment');
      if (ta) ta.focus();
    }}
  }}
  function payloadFor(card) {{
    var item = feedback[card.dataset.tag] || {{}};
    return {{
      tag: card.dataset.tag,
      marked: !!item.marked,
      comment: item.comment || '',
      bucket: card.dataset.bucket,
      category: card.dataset.category,
      expected_mode: card.dataset.expected || '',
      actual_mode: card.dataset.actual || '',
      state: card.dataset.state,
      score: Number(card.dataset.score || 0),
      area_pct: Number(card.dataset.area || 0),
      product_delta_mean: Number(card.dataset.prod || 0),
      closeup_guard: card.dataset.closeup === '1',
      fallback: card.dataset.fallback === '1',
      model: MODEL
    }};
  }}
  function saveCard(card) {{
    writeLocal();
    setSaveState(card, 'Saving...');
    var payload = payloadFor(card);
    fetch('/api/feedback', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{
        part: 'GOLD-REPORT',
        frameId: payload.tag,
        kind: payload.marked ? 'gold-mark' : 'gold-unmark',
        severity: 'info',
        text: payload.comment,
        source: 'gold-report',
        imageHash: payload.tag + ':' + Date.now(),
        capturedAt: new Date().toISOString(),
        autoFix: {{ gold: true, marked: payload.marked, comment: payload.comment, bucket: payload.bucket, category: payload.category, expected_mode: payload.expected_mode, actual_mode: payload.actual_mode, state: payload.state, score: payload.score, area_pct: payload.area_pct, product_delta_mean: payload.product_delta_mean, closeup_guard: payload.closeup_guard, fallback: payload.fallback, model: payload.model }}
      }})
    }}).then(function (resp) {{
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      return resp.json();
    }}).then(function () {{
      setSaveState(card, 'Saved');
    }}).catch(function () {{
      setSaveState(card, 'Saved locally');
    }});
  }}
  function scheduleSave(card) {{
    var tag = card.dataset.tag;
    if (timers[tag]) clearTimeout(timers[tag]);
    timers[tag] = setTimeout(function () {{ saveCard(card); }}, 450);
    setSaveState(card, 'Saving...');
  }}
  function applyFeedbackToCards() {{
    cards.forEach(function (card) {{
      var item = feedback[card.dataset.tag];
      if (!item) return;
      var ta = card.querySelector('.comment');
      if (ta && typeof item.comment === 'string') ta.value = item.comment;
      setCommentVisibility(card, !!item.marked, false);
    }});
  }}

  cards.forEach(function (card) {{
    var check = card.querySelector('.mark-check');
    var ta = card.querySelector('.comment');
    if (check) {{
      check.addEventListener('change', function () {{
        var tag = card.dataset.tag;
        var item = feedback[tag] || {{}};
        item.marked = check.checked;
        if (typeof item.comment !== 'string') item.comment = ta ? ta.value : '';
        feedback[tag] = item;
        setCommentVisibility(card, check.checked, check.checked);
        saveCard(card);
        render();
      }});
    }}
    if (ta) {{
      ta.addEventListener('input', function () {{
        var tag = card.dataset.tag;
        var item = feedback[tag] || {{}};
        item.comment = ta.value;
        if (typeof item.marked !== 'boolean') item.marked = true;
        feedback[tag] = item;
        scheduleSave(card);
      }});
      ta.addEventListener('blur', function () {{ saveCard(card); }});
    }}
  }});

  function matches(card) {{
    if (fb.value && card.dataset.bucket !== fb.value) return false;
    if (fc.value && card.dataset.category !== fc.value) return false;
    if (fs.value === 'birthmark' && card.dataset.state !== 'birthmark') return false;
    if (fs.value === 'clean' && card.dataset.state !== 'clean') return false;
    if (fs.value === 'closeup' && card.dataset.state !== 'closeup') return false;
    if (fs.value === 'fallback' && card.dataset.fallback !== '1') return false;
    if (fs.value === 'marked' && card.dataset.marked !== '1') return false;
    var q = fq.value.trim().toLowerCase();
    if (q && card.dataset.search.indexOf(q) === -1) return false;
    return true;
  }}

  function render() {{
    var shown = 0;
    var marked = 0;
    cards.forEach(function (card) {{
      if (card.dataset.marked === '1') marked += 1;
      var ok = matches(card);
      card.hidden = !ok;
      if (ok) shown += 1;
    }});
    showing.textContent = shown + ' of ' + cards.length + ' shown · ' + marked + ' marked';
    empty.classList.toggle('show', shown === 0);
  }}

  function sortCards() {{
    var mode = fsort.value;
    var ordered = cards.slice().sort(function (a, b) {{
      if (mode === 'tag') return a.dataset.tag.localeCompare(b.dataset.tag);
      if (mode === 'bucket') {{
        var k = a.dataset.bucket.localeCompare(b.dataset.bucket);
        if (k) return k;
      }}
      var d = Number(b.dataset.score) - Number(a.dataset.score);
      return d || a.dataset.tag.localeCompare(b.dataset.tag);
    }});
    ordered.forEach(function (card) {{ grid.appendChild(card); }});
  }}

  exportBtn.addEventListener('click', function () {{
    var out = {{}};
    cards.forEach(function (card) {{
      if (card.dataset.marked === '1') out[card.dataset.tag] = payloadFor(card);
    }});
    var blob = new Blob([JSON.stringify({{ generated: new Date().toISOString(), items: out }}, null, 2)], {{ type: 'application/json' }});
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'gold-feedback-marked.json';
    document.body.appendChild(a);
    a.click();
    setTimeout(function () {{ URL.revokeObjectURL(a.href); a.remove(); }}, 500);
  }});

  [fb, fc, fs, fq].forEach(function (el) {{ el.addEventListener('input', render); el.addEventListener('change', render); }});
  fsort.addEventListener('change', function () {{ sortCards(); render(); }});
  sortCards();
  render();

  fetch('/api/feedback?part=GOLD-REPORT&limit=5000', {{ cache: 'no-store' }})
    .then(function (resp) {{ if (!resp.ok) throw new Error('HTTP ' + resp.status); return resp.json(); }})
    .then(function (data) {{
      var loaded = {{}};
      var events = (data && Array.isArray(data.events)) ? data.events : [];
      events.forEach(function (evt) {{
        var tag = String(evt.frameId || '');
        if (!tag) return;
        var prev = loaded[tag] || {{}};
        prev.tag = tag;
        prev.marked = String(evt.kind || '') !== 'gold-unmark';
        prev.comment = typeof evt.text === 'string' ? evt.text : (prev.comment || '');
        loaded[tag] = prev;
      }});
      var local = readLocal();
      Object.keys(local).forEach(function (tag) {{
        if (!loaded[tag]) loaded[tag] = local[tag];
      }});
      feedback = loaded;
      writeLocal();
    }})
    .catch(function () {{
      feedback = readLocal();
    }})
    .finally(function () {{
      applyFeedbackToCards();
      sortCards();
      render();
    }});
}})();
</script>
</body>
</html>
"""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "index.html").write_text(doc, encoding="utf-8")
    data = {
        "generated": generated,
        "model": summary.get("model"),
        "count": len(cases),
        "paper_cases": len(paper),
        "closeup_cases": len(closeups),
        "birthmark_cases": len(scored),
        "score_total": summary.get("paper_birthmark_score_total"),
        "score_mean": summary.get("paper_birthmark_score_mean"),
        "product_delta_mean": summary.get("paper_product_delta_mean"),
        "fallbacks": summary.get("fallback_cases"),
        "missing": missing,
        "cases": [
            {
                "tag": c["tag"],
                "bucket": c["bucket"],
                "category": c["category"],
                "expected_mode": c["expected_mode"],
                "actual_mode": c.get("actual_mode"),
                "score": c.get("birthmark_score"),
                "area_pct": c.get("birthmark_area_pct"),
                "product_delta_mean": c.get("product_delta_mean"),
                "closeup": c.get("closeup_guard"),
                "fallback": c.get("fallback"),
            }
            for c in ranked
        ],
    }
    (out_dir / "results.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"wrote {out_dir / 'index.html'} ({len(doc)} bytes), cases={len(cases)}, missing={len(missing)}")
    if missing:
        for item in missing[:20]:
            print("missing", item)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
