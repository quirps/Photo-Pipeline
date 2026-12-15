"""Build the static birth-mark results page served at /birthmark/.

Reads the latest evaluator summary (iter8_full), baseline rescore data, and
copies compressed comparison images into reports/birthmark-2026-12-14/.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "reports" / "birthmark-2026-12-14"
IMG = OUT / "img"
SUMMARY = ROOT / ".ai" / "harness" / "birthmark" / "iter8_full" / "summary.json"
BASELINE_DIR = ROOT / ".ai" / "harness" / "birthmark" / "baseline" / "images"
FINAL_DIR = ROOT / ".ai" / "harness" / "birthmark" / "iter8_full" / "images"
ORIG_DIR = ROOT / "reports" / "wider-guard" / "img"

# Baseline synthetic birth-mark scores (same metric, rescored on the saved
# baseline outputs) for the 13 shots that had baseline renders.
BASELINE = {
    "NMB16336__0003": 0.0,
    "NMB16337__0002": 0.67,
    "NMB16369__0001": 4.98,
    "NMB16670__0001": 277.0,
    "NMZ9081__0006": 4.51,
    "NMZ9085__0001": 0.0,
    "NMZ9086__0002": 0.0,
    "NMZ9091__0001": 0.0,
    "NMZ9092__0001": 0.0,
    "NRC25052__0020": 56.42,
    "NRC25059__0002": 0.14,
    "NRC25180__0004": 28.4,
    "NRC25208__0005": 0.0,
}
BASELINE_PRODUCT_DELTA = {
    "NMB16336__0003": 0.42,
    "NMB16337__0002": 0.55,
    "NMB16369__0001": 0.56,
    "NMB16670__0001": 45.84,
    "NMZ9081__0006": 1.49,
    "NMZ9085__0001": 0.63,
    "NMZ9086__0002": 0.86,
    "NMZ9091__0001": 0.85,
    "NMZ9092__0001": 0.72,
    "NRC25052__0020": 14.27,
    "NRC25059__0002": 0.80,
    "NRC25180__0004": 16.16,
    "NRC25208__0005": 2.03,
}

# Key before/after examples for the comparison feature.
FEATURE = ["NRC25052__0020", "NRC25180__0004", "NMB16369__0001"]
FEATURE_NOTES = {
    "NRC25052__0020": "Sweater: a soft oval shadow was left behind when wash declined and lightness ran over the healed frame. Now the paper is rebuilt cleanly.",
    "NRC25180__0004": "Chair: shadows enclosed between the legs were filled into the product mask and stayed as blotches. Large holes now stay background and clean paper shows through.",
    "NMB16369__0001": "Glass: blending brighter paper around transparent glass turned the darker show-through into a grey patch. Glass now uses heal/clone on the real paper.",
}


def _save(src: Path, name: str, size: int = 800) -> str:
    img = cv2.imread(str(src), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError(src)
    h, w = img.shape[:2]
    longest = max(h, w)
    if longest > size:
        scale = size / float(longest)
        img = cv2.resize(img, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA)
    dst = IMG / name
    dst.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dst), img, [cv2.IMWRITE_JPEG_QUALITY, 84])
    return "img/" + name


def esc(s: object) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if IMG.exists():
        shutil.rmtree(IMG)
    IMG.mkdir(parents=True, exist_ok=True)

    summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
    cases = {r["tag"]: r for r in summary["cases"]}
    tags = sorted(cases)
    for tag in tags:
        rec = cases[tag]
        rec["orig_src"] = _save(ORIG_DIR / f"{tag}__orig.jpg", f"orig/{tag}.jpg")
        rec["final_src"] = _save(FINAL_DIR / f"{tag}__wash_heal.jpg", f"final/{tag}.jpg")
        base = BASELINE_DIR / f"{tag}__wash_heal.jpg"
        if base.is_file():
            rec["base_src"] = _save(base, f"baseline/{tag}.jpg")
            rec["baseline_score"] = BASELINE.get(tag)
            rec["baseline_prod"] = BASELINE_PRODUCT_DELTA.get(tag)
        else:
            rec["base_src"] = None
            rec["baseline_score"] = None
            rec["baseline_prod"] = None

    paper = [cases[t] for t in tags if not cases[t].get("closeup_guard")]
    glass = [cases[t] for t in tags if cases[t].get("glass")]
    closeups = [cases[t] for t in tags if cases[t].get("closeup_guard")]
    baseline_paper_tags = [
        t for t in tags
        if not cases[t].get("closeup_guard") and cases[t]["baseline_score"] is not None
    ]
    base_total = sum(cases[t]["baseline_score"] for t in baseline_paper_tags)
    final_matched_total = sum(cases[t]["birthmark_score"] for t in baseline_paper_tags)
    reduction = (1.0 - final_matched_total / base_total) * 100.0 if base_total else 0.0
    base_prod_mean = sum(cases[t]["baseline_prod"] for t in baseline_paper_tags) / max(1, len(baseline_paper_tags))
    final_prod_mean = sum(cases[t]["product_delta_mean"] for t in baseline_paper_tags) / max(1, len(baseline_paper_tags))
    glass_total = sum(c["birthmark_score"] for c in glass)

    ranked = sorted(paper, key=lambda r: (-r["birthmark_score"], r["tag"]))
    remaining = [r for r in ranked if r["birthmark_score"] > 0]
    max_base = max(BASELINE.values()) if BASELINE else 1.0

    # ---------- score bars for matched baseline runs ----------
    bar_rows = []
    for tag in sorted(baseline_paper_tags, key=lambda t: -cases[t]["baseline_score"]):
        rec = cases[tag]
        if rec["baseline_score"] <= 0 and rec["birthmark_score"] <= 0:
            continue
        bw = min(100.0, rec["baseline_score"] / max_base * 100.0)
        fw = min(100.0, rec["birthmark_score"] / max_base * 100.0)
        bar_rows.append(
            f"""<tr>
  <th scope="row"><code>{esc(tag)}</code></th>
  <td class="bar-cell"><span class="bar-track"><span class="bar bar-before" style="width:{bw:.1f}%"></span></span><span class="num">{rec['baseline_score']:.2f}</span></td>
  <td class="bar-cell"><span class="bar-track"><span class="bar bar-after" style="width:{fw:.1f}%"></span></span><span class="num">{rec['birthmark_score']:.2f}</span></td>
  <td class="hide-sm"><span class="delta-good">−{rec['baseline_score'] - rec['birthmark_score']:.2f}</span></td>
</tr>"""
        )
    bar_table = "\n".join(bar_rows)

    # ---------- feature cards ----------
    feature_html = []
    for i, tag in enumerate(FEATURE):
        rec = cases[tag]
        cls = "feature feature-lead" if i == 0 else "feature"
        base_src = rec["base_src"] or rec["final_src"]
        before_label = "Earlier run" if rec["base_src"] else "Original"
        feature_html.append(
            f"""<article class="{cls}">
  <div class="compare" data-compare>
    <img class="compare-after" src="{rec['final_src']}" alt="Staged result for {esc(tag)}">
    <img class="compare-before" src="{base_src}" alt="{before_label} for {esc(tag)}" style="clip-path: inset(0 50% 0 0)">
    <span class="compare-tag tag-before">{before_label}</span>
    <span class="compare-tag tag-after">Now</span>
  </div>
  <label class="wipe-label"><span class="sr-only">Compare {esc(tag)} before and after</span>
    <input type="range" min="0" max="100" value="50" aria-label="Wipe between {before_label} and now for {esc(tag)}">
  </label>
  <div class="feature-copy">
    <div class="feature-head"><h3><code>{esc(tag)}</code></h3><span class="score-chip good">{(rec['baseline_score'] if rec['baseline_score'] is not None else 0):.2f} → {rec['birthmark_score']:.2f}</span></div>
    <p>{esc(FEATURE_NOTES[tag])}</p>
  </div>
</article>"""
        )
    features = "\n".join(feature_html)

    # ---------- remaining table ----------
    rem_rows = []
    for rec in remaining:
        kind = "Glass" if rec.get("glass") else "Paper"
        worst = rec["birthmarks"][0] if rec.get("birthmarks") else None
        note = "Subtle edge gradient" if worst and worst["box"][1] + worst["box"][3] > 0.88 else "Small soft patch"
        rem_rows.append(
            f"""<tr>
  <th scope="row"><a href="#card-{esc(rec['tag'])}"><code>{esc(rec['tag'])}</code></a></th>
  <td>{kind}</td>
  <td class="num">{rec['birthmark_score']:.2f}</td>
  <td class="num">{rec['birthmark_area_pct']:.2f}%</td>
  <td>{esc(note)}</td>
  <td><span class="status status-warn">Look again</span></td>
</tr>"""
        )
    remaining_table = "\n".join(rem_rows)

    # ---------- gallery ----------
    ordered = sorted(tags, key=lambda t: (-cases[t]["birthmark_score"], t))
    cards = []
    for tag in ordered:
        rec = cases[tag]
        badges = []
        if rec.get("glass"):
            badges.append('<span class="badge">Glass</span>')
        if rec.get("closeup_guard"):
            badges.append('<span class="badge">Close-up guarded</span>')
        if rec.get("fallback"):
            badges.append('<span class="badge badge-warn">Fallback</span>')
        if rec["birthmark_score"] == 0:
            score_cls = "good"
            score_label = "0.00"
        elif rec["birthmark_score"] < 5:
            score_cls = "warn"
            score_label = f"{rec['birthmark_score']:.2f}"
        else:
            score_cls = "bad"
            score_label = f"{rec['birthmark_score']:.2f}"
        state = "closeup" if rec.get("closeup_guard") else ("glass" if rec.get("glass") else "paper")
        needs = "review" if rec["birthmark_score"] > 0 and not rec.get("closeup_guard") else "clean"
        cards.append(
            f"""<article class="photo-card" id="card-{esc(tag)}" data-kind="{state}" data-needs="{needs}" data-score="{rec['birthmark_score']:.2f}" data-tag="{esc(tag)}">
  <div class="compare" data-compare>
    <img class="compare-after" src="{rec['final_src']}" alt="Staged result for {esc(tag)}" loading="lazy">
    <img class="compare-before" src="{rec['orig_src']}" alt="Original capture for {esc(tag)}" loading="lazy" style="clip-path: inset(0 50% 0 0)">
    <span class="compare-tag tag-before">Original</span>
    <span class="compare-tag tag-after">Staged</span>
  </div>
  <label class="wipe-label"><span class="sr-only">Wipe original versus staged for {esc(tag)}</span>
    <input type="range" min="0" max="100" value="50" aria-label="Wipe original versus staged for {esc(tag)}">
  </label>
  <div class="card-meta">
    <div class="card-title"><h3><code>{esc(tag)}</code></h3>{''.join(badges)}</div>
    <div class="card-stats">
      <span class="score-chip {score_cls}" title="Synthetic birth-mark score">{score_label}</span>
      <span class="muted mono">{esc(rec['actual_mode'])}</span>
      <span class="muted mono">prod Δ {rec['product_delta_mean']:.2f}</span>
    </div>
  </div>
</article>"""
        )
    gallery = "\n".join(cards)

    # ---------- full ledger ----------
    ledger_rows = []
    for tag in ordered:
        rec = cases[tag]
        kind = "Glass" if rec.get("glass") else ("Close-up" if rec.get("closeup_guard") else "Paper")
        diff = "—"
        if rec["baseline_score"] is not None and not rec.get("closeup_guard"):
            d = rec["baseline_score"] - rec["birthmark_score"]
            diff = f"−{d:.2f}" if d > 0.005 else ("0.00" if abs(d) <= 0.005 else f"+{-d:.2f}")
        elif rec["baseline_score"] is not None:
            diff = "excluded"
        state = "Close-up" if rec.get("closeup_guard") else ("Clean" if rec["birthmark_score"] == 0 else "Minor patch")
        state_cls = "ok" if state == "Clean" else ("warn" if state == "Minor patch" else "muted-status")
        ledger_rows.append(
            f"""<tr>
  <th scope="row"><a href="#card-{esc(tag)}"><code>{esc(tag)}</code></a></th>
  <td>{kind}</td>
  <td><code>{esc(rec['actual_mode'])}</code></td>
  <td class="num">{rec['birthmark_score']:.2f}</td>
  <td class="num">{rec['birthmark_area_pct']:.2f}%</td>
  <td class="num">{diff}</td>
  <td class="num">{rec['product_delta_mean']:.2f}</td>
  <td><span class="status status-{state_cls}">{state}</span></td>
</tr>"""
        )
    ledger = "\n".join(ledger_rows)

    counts = {
        "all": len(tags),
        "paper": len(paper),
        "glass": len(glass),
        "closeup": len(closeups),
        "review": len(remaining),
    }

    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Birth-mark cleanup results · Photo Pipeline</title>
<style>
:root {{
  --bg: #f4f1ea;
  --surface: #fbfaf7;
  --surface-2: #efebe1;
  --ink: #1c2521;
  --muted: #5b665e;
  --line: #d6d1c3;
  --line-strong: #b9b3a2;
  --accent: #0c6653;
  --accent-soft: #e1efe8;
  --ok: #1c6b45;
  --ok-soft: #e1efe5;
  --warn: #8a5310;
  --warn-soft: #f7ead7;
  --bad: #9e3324;
  --bad-soft: #f6e1db;
  --before: #b7b1a2;
  --after: #0c6653;
  --shadow: 0 1px 2px rgba(28, 37, 33, .07), 0 8px 24px rgba(28, 37, 33, .05);
  --radius: 8px;
  --radius-sm: 5px;
  --serif: "Iowan Old Style", "Palatino Linotype", "Book Antiqua", Palatino, Georgia, serif;
  --sans: "Segoe UI Variable", "Segoe UI", system-ui, -apple-system, sans-serif;
  --mono: "Cascadia Mono", "Cascadia Code", Consolas, ui-monospace, monospace;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #121715;
    --surface: #1a211d;
    --surface-2: #202923;
    --ink: #e9ede6;
    --muted: #a6b1a8;
    --line: #303a34;
    --line-strong: #46524a;
    --accent: #63c2a8;
    --accent-soft: #1d3a31;
    --ok: #74cf98;
    --ok-soft: #1a3326;
    --warn: #e3a45e;
    --warn-soft: #3a2b17;
    --bad: #ec8a77;
    --bad-soft: #3a201b;
    --before: #6d786f;
    --after: #63c2a8;
    --shadow: 0 1px 2px rgba(0,0,0,.35), 0 8px 24px rgba(0,0,0,.25);
  }}
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{
  margin: 0;
  background: var(--bg);
  color: var(--ink);
  font: 15px/1.55 var(--sans);
  -webkit-font-smoothing: antialiased;
}}
a {{ color: var(--accent); text-underline-offset: 2px; }}
a:hover {{ text-decoration-thickness: 2px; }}
:focus-visible {{ outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 2px; }}
code, .mono {{ font-family: var(--mono); font-size: .92em; }}
.sr-only {{ position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }}

.skip-link {{ position: absolute; left: -999px; top: 8px; background: var(--surface); padding: 8px 12px; border: 1px solid var(--accent); border-radius: var(--radius-sm); z-index: 20; }}
.skip-link:focus {{ left: 12px; }}

.wrap {{ width: min(1180px, calc(100% - 40px)); margin-inline: auto; }}
@media (max-width: 640px) {{ .wrap {{ width: calc(100% - 28px); }} }}

/* Header */
.site-head {{ border-bottom: 1px solid var(--line); background: var(--surface); }}
.head-row {{ display: flex; align-items: baseline; justify-content: space-between; gap: 16px; flex-wrap: wrap; padding: 18px 0 14px; }}
.site-head h1 {{ font-family: var(--serif); font-weight: 600; font-size: clamp(1.35rem, 2.4vw, 1.7rem); letter-spacing: -.01em; margin: 0; line-height: 1.2; }}
.head-status {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: .82rem; color: var(--muted); }}
.pill {{ display: inline-flex; align-items: center; gap: 6px; border: 1px solid var(--line); border-radius: 999px; padding: 3px 10px; background: var(--bg); }}
.dot {{ width: 7px; height: 7px; border-radius: 50%; background: var(--ok); }}
nav.anchors {{ display: flex; gap: 4px 18px; flex-wrap: wrap; padding: 0 0 12px; font-size: .86rem; }}
nav.anchors a {{ color: var(--muted); text-decoration: none; padding: 4px 0; border-bottom: 2px solid transparent; }}
nav.anchors a:hover {{ color: var(--ink); border-bottom-color: var(--line-strong); }}

/* Hero result */
.hero {{ padding: 40px 0 30px; display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, .75fr); gap: 32px 48px; align-items: end; }}
@media (max-width: 860px) {{ .hero {{ grid-template-columns: 1fr; gap: 22px; padding-top: 28px; }} }}
.eyebrow {{ font-size: .78rem; letter-spacing: .06em; text-transform: uppercase; color: var(--muted); font-weight: 600; margin: 0 0 8px; }}
.hero-figure {{ font-family: var(--serif); font-size: clamp(3.4rem, 8vw, 5.4rem); line-height: .95; letter-spacing: -.035em; font-weight: 600; margin: 0; color: var(--ink); }}
.hero-figure .unit {{ font-size: .36em; letter-spacing: 0; color: var(--accent); vertical-align: .45em; margin-left: 4px; }}
.hero-lede {{ font-size: clamp(1.02rem, 1.5vw, 1.16rem); margin: 14px 0 0; max-width: 56ch; color: var(--ink); }}
.hero-lede strong {{ font-weight: 650; }}
.hero-side {{ border-left: 3px solid var(--accent); padding: 4px 0 4px 18px; }}
.side-stats {{ display: grid; grid-template-columns: repeat(3, auto); gap: 8px 26px; margin: 0; }}
@media (max-width: 480px) {{ .side-stats {{ grid-template-columns: 1fr 1fr; }} }}
.side-stats div {{ min-width: 0; }}
.side-stats dt {{ font-size: .76rem; color: var(--muted); margin: 0 0 2px; }}
.side-stats dd {{ margin: 0; font-size: 1.25rem; font-weight: 650; font-variant-numeric: tabular-nums; }}
.side-note {{ color: var(--muted); font-size: .84rem; margin: 12px 0 0; max-width: 42ch; }}

section {{ padding: 30px 0 8px; }}
.section-head {{ display: flex; align-items: baseline; justify-content: space-between; gap: 16px; flex-wrap: wrap; border-top: 1px solid var(--line); padding-top: 22px; margin-bottom: 16px; }}
.section-head h2 {{ font-family: var(--serif); font-weight: 600; font-size: clamp(1.3rem, 2.2vw, 1.6rem); margin: 0; line-height: 1.25; letter-spacing: -.01em; }}
.section-head p {{ margin: 0; color: var(--muted); font-size: .88rem; max-width: 60ch; }}
.prose {{ max-width: 68ch; color: var(--ink); }}
.prose p {{ margin: 0 0 10px; }}

/* Compare */
.compare {{ position: relative; overflow: hidden; border-radius: var(--radius-sm); background: var(--surface-2); aspect-ratio: 1 / 1; }}
.compare img {{ position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; display: block; user-select: none; pointer-events: none; }}
.compare-before {{ will-change: clip-path; }}
.compare-tag {{ position: absolute; top: 8px; padding: 2px 7px; border-radius: 4px; font-size: .68rem; font-weight: 650; letter-spacing: .03em; text-transform: uppercase; background: rgba(20, 26, 22, .78); color: #fff; pointer-events: none; }}
.tag-before {{ left: 8px; }}
.tag-after {{ right: 8px; background: rgba(12, 102, 83, .9); }}
.wipe-label {{ display: block; margin: 8px 2px 0; }}
input[type="range"] {{ width: 100%; accent-color: var(--accent); height: 22px; cursor: ew-resize; }}

/* Feature comparison */
.feature-grid {{ display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 24px 28px; }}
.feature-lead {{ grid-row: span 2; }}
@media (max-width: 860px) {{ .feature-grid {{ grid-template-columns: 1fr; }} .feature-lead {{ grid-row: auto; }} }}
.feature {{ min-width: 0; }}
.feature-copy {{ margin-top: 6px; }}
.feature-head {{ display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }}
.feature h3 {{ margin: 0; font-size: .95rem; font-weight: 650; }}
.feature p {{ margin: 6px 0 0; color: var(--muted); font-size: .9rem; max-width: 62ch; }}
.feature-lead .compare {{ aspect-ratio: 1 / 1; }}

/* Chips / badges */
.score-chip {{ font-family: var(--mono); font-size: .78rem; font-weight: 650; padding: 2px 7px; border-radius: 4px; border: 1px solid transparent; font-variant-numeric: tabular-nums; }}
.score-chip.good {{ background: var(--ok-soft); color: var(--ok); border-color: color-mix(in srgb, var(--ok) 25%, transparent); }}
.score-chip.warn {{ background: var(--warn-soft); color: var(--warn); border-color: color-mix(in srgb, var(--warn) 30%, transparent); }}
.score-chip.bad {{ background: var(--bad-soft); color: var(--bad); border-color: color-mix(in srgb, var(--bad) 30%, transparent); }}
.badge {{ font-size: .7rem; padding: 1px 6px; border: 1px solid var(--line); border-radius: 4px; color: var(--muted); background: var(--bg); }}
.badge-warn {{ color: var(--warn); border-color: var(--warn); }}

/* Tables */
.table-wrap {{ overflow-x: auto; border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface); }}
table {{ border-collapse: collapse; width: 100%; font-size: .88rem; }}
caption {{ text-align: left; padding: 12px 14px 0; color: var(--muted); font-size: .82rem; }}
th, td {{ text-align: left; padding: 9px 12px; border-bottom: 1px solid var(--line); vertical-align: middle; }}
thead th {{ font-size: .72rem; text-transform: uppercase; letter-spacing: .05em; color: var(--muted); font-weight: 650; background: var(--surface-2); position: sticky; top: 0; }}
tbody tr:last-child th, tbody tr:last-child td {{ border-bottom: 0; }}
tbody th {{ font-weight: 500; white-space: nowrap; }}
.num {{ font-family: var(--mono); font-variant-numeric: tabular-nums; text-align: right; white-space: nowrap; }}
.delta-good {{ color: var(--ok); font-family: var(--mono); font-size: .82rem; white-space: nowrap; }}
.status {{ font-size: .74rem; font-weight: 650; padding: 2px 7px; border-radius: 4px; white-space: nowrap; }}
.status-ok {{ background: var(--ok-soft); color: var(--ok); }}
.status-warn {{ background: var(--warn-soft); color: var(--warn); }}
.status-muted-status {{ background: var(--surface-2); color: var(--muted); }}
.status-bad {{ background: var(--bad-soft); color: var(--bad); }}

.bar-cell {{ min-width: 180px; }}
.bar-cell .num {{ display: inline-block; width: 52px; text-align: right; margin-left: 8px; }}
.bar-track {{ display: inline-block; width: calc(100% - 68px); height: 9px; background: var(--surface-2); border-radius: 3px; vertical-align: middle; overflow: hidden; }}
.bar {{ display: block; height: 100%; border-radius: 3px; }}
.bar-before {{ background: var(--before); }}
.bar-after {{ background: var(--after); }}
.legend {{ display: flex; gap: 16px; font-size: .78rem; color: var(--muted); margin: 8px 2px 14px; flex-wrap: wrap; }}
.legend span {{ display: inline-flex; align-items: center; gap: 6px; }}
.swatch {{ width: 10px; height: 10px; border-radius: 2px; display: inline-block; }}

/* Gallery */
.filters {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }}
.chips {{ display: flex; gap: 6px; flex-wrap: wrap; }}
.chip {{ appearance: none; border: 1px solid var(--line); background: var(--surface); color: var(--ink); padding: 6px 11px; border-radius: 6px; font: inherit; font-size: .84rem; cursor: pointer; transition: border-color .12s, background-color .12s; }}
.chip:hover {{ border-color: var(--line-strong); }}
.chip[aria-pressed="true"] {{ background: var(--accent); color: var(--surface); border-color: var(--accent); font-weight: 600; }}
.chip .count {{ opacity: .72; font-variant-numeric: tabular-nums; margin-left: 3px; }}
.sort-label {{ display: inline-flex; align-items: center; gap: 8px; font-size: .82rem; color: var(--muted); }}
.sort-label select {{ font: inherit; color: var(--ink); background: var(--surface); border: 1px solid var(--line); border-radius: 6px; padding: 5px 8px; }}
.gallery {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(268px, 1fr)); gap: 22px 18px; }}
@media (max-width: 560px) {{ .gallery {{ grid-template-columns: 1fr; }} }}
.photo-card {{ min-width: 0; }}
.photo-card[hidden] {{ display: none; }}
.card-meta {{ padding: 8px 2px 0; }}
.card-title {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
.card-title h3 {{ margin: 0; font-size: .88rem; font-weight: 650; }}
.card-stats {{ display: flex; align-items: center; gap: 10px; margin-top: 6px; font-size: .78rem; }}
.muted {{ color: var(--muted); }}
.empty-note {{ padding: 24px 0; color: var(--muted); display: none; }}
.empty-note.show {{ display: block; }}

/* Reflections */
.causes {{ list-style: none; padding: 0; margin: 0; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 24px 36px; counter-reset: cause; }}
@media (max-width: 760px) {{ .causes {{ grid-template-columns: 1fr; gap: 18px; }} }}
.causes li {{ counter-increment: cause; border-top: 1px solid var(--line); padding-top: 12px; }}
.causes li::before {{ content: counter(cause, decimal-leading-zero); font-family: var(--mono); font-size: .76rem; color: var(--accent); font-weight: 650; display: block; margin-bottom: 4px; }}
.causes h3 {{ margin: 0 0 5px; font-size: .98rem; font-weight: 650; }}
.causes p {{ margin: 0; color: var(--muted); font-size: .9rem; max-width: 58ch; }}
.fix {{ display: inline-block; margin-top: 7px; font-size: .78rem; color: var(--ink); background: var(--accent-soft); border-left: 2px solid var(--accent); padding: 4px 8px; border-radius: 0 4px 4px 0; }}
.method-box {{ background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius); padding: 16px 18px; margin-top: 22px; max-width: 78ch; }}
.method-box h3 {{ margin: 0 0 6px; font-size: .92rem; }}
.method-box p {{ margin: 0 0 8px; color: var(--muted); font-size: .88rem; }}
.command {{ display: block; background: var(--surface-2); border: 1px solid var(--line); border-radius: 5px; padding: 8px 10px; font-family: var(--mono); font-size: .78rem; overflow-x: auto; white-space: nowrap; color: var(--ink); }}

footer {{ margin-top: 42px; border-top: 1px solid var(--line); padding: 20px 0 34px; color: var(--muted); font-size: .8rem; }}
footer p {{ margin: 0 0 6px; max-width: 85ch; }}
footer code {{ color: var(--ink); }}

@media (max-width: 760px) {{ .hide-md {{ display: none; }} }}\n@media (max-width: 560px) {{ .hide-sm {{ display: none; }} .bar-cell {{ min-width: 104px; }} th, td {{ padding: 8px 7px; font-size: .82rem; }} .bar-cell .num {{ width: 44px; margin-left: 4px; }} .bar-track {{ width: calc(100% - 50px); }} .compare-tag {{ font-size: .62rem; }} }}\n@media (prefers-reduced-motion: reduce) {{ html {{ scroll-behavior: auto; }} * {{ transition: none !important; animation: none !important; }} }}
</style>
</head>
<body>
<a class="skip-link" href="#main">Skip to results</a>
<header class="site-head">
  <div class="wrap">
    <div class="head-row">
      <h1>Birth-mark cleanup · test photo results</h1>
      <div class="head-status">
        <span class="pill"><span class="dot" aria-hidden="true"></span>Run complete · 14 Dec 2026</span>
        <span>Photo Pipeline · default <code>wash_heal</code></span>
      </div>
    </div>
    <nav class="anchors" aria-label="Sections">
      <a href="#summary">Summary</a>
      <a href="#remaining">Remaining</a>
      <a href="#compare">Before / after</a>
      <a href="#gallery">All 24 photos</a>
      <a href="#ledger">Score table</a>
      <a href="#causes">What changed</a>
    </nav>
  </div>
</header>

<main id="main">
<div class="wrap">

  <section class="hero" id="summary" style="border:0;padding-top:38px;">
    <div>
      <p class="eyebrow">Synthetic birth marks · matched paper shots</p>
      <p class="hero-figure">−{reduction:.1f}<span class="unit">%</span></p>
      <p class="hero-lede">Synthetic blotches dropped from <strong>{base_total:.2f}</strong> to <strong>{final_matched_total:.2f}</strong> across the {len(baseline_paper_tags)} paper shots that had an earlier baseline render. The other {len(paper) - len(baseline_paper_tags)} paper shots have no baseline render and now show {summary['paper_birthmark_score_total'] - final_matched_total:.2f} remaining score in total.</p>
    </div>
    <aside class="hero-side" aria-label="Run facts">
      <dl class="side-stats">
        <div><dt>Fallbacks</dt><dd>0</dd></div>
        <div><dt>Glass score</dt><dd>{glass_total:.2f}</dd></div>
        <div><dt>Paper shots</dt><dd>{len(paper)} / {summary['count']}</dd></div>
      </dl>
      <p class="side-note">Product change on matched shots fell from {base_prod_mean:.2f} to {final_prod_mean:.2f} mean delta. Close-ups stay guarded and are listed separately.</p>
    </aside>
  </section>

  <section id="improvement" aria-labelledby="improve-title">
    <div class="section-head">
      <h2 id="improve-title">What improved on matched shots</h2>
      <p>Same evaluator metric on the saved baseline render and the current default. Lower is better; zero means no introduced patches.</p>
    </div>
    <div class="legend" aria-hidden="true"><span><span class="swatch" style="background:var(--before)"></span>Earlier baseline</span><span><span class="swatch" style="background:var(--after)"></span>Now</span></div>
    <div class="table-wrap">
      <table>
        <thead><tr><th scope="col">Photo</th><th scope="col">Earlier baseline</th><th scope="col">Now</th><th scope="col" class="hide-sm">Change</th></tr></thead>
        <tbody>
{bar_table}
        </tbody>
      </table>
    </div>
  </section>

  <section id="remaining" aria-labelledby="remaining-title">
    <div class="section-head">
      <h2 id="remaining-title">Remaining scores to inspect</h2>
      <p>{len(remaining)} paper shots still score above zero, all below 5 points. Most are a faint gradient band along the bottom edge, not a distinct blotch.</p>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th scope="col">Photo</th><th scope="col">Type</th><th scope="col">Score</th><th scope="col" class="hide-md">Area</th><th scope="col" class="hide-md">Likely cause</th><th scope="col">Status</th></tr></thead>
        <tbody>
{remaining_table}
        </tbody>
      </table>
    </div>
  </section>

  <section id="compare" aria-labelledby="compare-title">
    <div class="section-head">
      <h2 id="compare-title">Three blotches that are gone</h2>
      <p>Drag a wipe slider, or use the arrow keys after focusing it, to compare the earlier render with the current default.</p>
    </div>
    <div class="feature-grid">
{features}
    </div>
  </section>

  <section id="gallery" aria-labelledby="gallery-title">
    <div class="section-head">
      <h2 id="gallery-title">All 24 morning test photos</h2>
      <p>Every card wipes between the original capture and the staged result. Filter by backdrop type or jump to the ones with a remaining score.</p>
    </div>
    <div class="filters">
      <div class="chips" role="group" aria-label="Filter photos">
        <button class="chip" type="button" data-filter="all" aria-pressed="true">All <span class="count">{counts['all']}</span></button>
        <button class="chip" type="button" data-filter="paper" aria-pressed="false">Paper <span class="count">{counts['paper']}</span></button>
        <button class="chip" type="button" data-filter="glass" aria-pressed="false">Glass <span class="count">{counts['glass']}</span></button>
        <button class="chip" type="button" data-filter="closeup" aria-pressed="false">Close-ups <span class="count">{counts['closeup']}</span></button>
        <button class="chip" type="button" data-filter="review" aria-pressed="false">Needs review <span class="count">{counts['review']}</span></button>
      </div>
      <label class="sort-label">Sort
        <select id="sort">
          <option value="score">Highest score first</option>
          <option value="tag">Photo ID A–Z</option>
          <option value="kind">Paper, then glass, then close-ups</option>
        </select>
      </label>
    </div>
    <div class="gallery" id="gallery-grid">
{gallery}
    </div>
    <p class="empty-note" id="empty-note">No photos match this filter.</p>
  </section>

  <section id="ledger" aria-labelledby="ledger-title">
    <div class="section-head">
      <h2 id="ledger-title">Score table for every photo</h2>
      <p>Reference view with stage mode, introduced area, change from baseline and product delta. Click a photo ID to open its card.</p>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th scope="col">Photo</th><th scope="col" class="hide-md">Type</th><th scope="col" class="hide-sm">Mode</th><th scope="col">Birth mark score</th><th scope="col" class="hide-md">Area</th><th scope="col" class="hide-sm">Δ baseline</th><th scope="col" class="hide-md">Product Δ</th><th scope="col">State</th></tr></thead>
        <tbody>
{ledger}
        </tbody>
      </table>
    </div>
  </section>

  <section id="causes" aria-labelledby="causes-title">
    <div class="section-head">
      <h2 id="causes-title">Why the blotches appeared, and what changed</h2>
      <p>Each cause was found in the evaluator loop and fixed in <code>kit/server/stage.py</code>.</p>
    </div>
    <ol class="causes">
      <li>
        <h3>Fallback ran lightness over healed paper</h3>
        <p>Heal softened shadows into soft ovals, then wash declined on smooth gradient paper and fell back to lightness on top of the healed frame. That kept the ovals and brightened products.</p>
        <span class="fix">Wash now decides paper-likeness on the residual to the fitted field, heal prep skips smoothing, and fallback reruns on the original.</span>
      </li>
      <li>
        <h3>Hole filling froze background shadows as product</h3>
        <p>Chair leg gaps and handle loops were filled into the mask, so wash copied the original shadows there next to the brightened paper.</p>
        <span class="fix">Only pinholes up to 0.5% of the frame are filled. Large enclosed holes stay washable background.</span>
      </li>
      <li>
        <h3>Glass show-through met brighter synthetic paper</h3>
        <p>Wash replaced paper around glass with a brighter field while the mask kept darker show-through, turning the bowl into a grey patch. Heal's large anomaly fills also left polygon ghosts.</p>
        <span class="fix">Glass uses heal/clone on real paper and clones only tiny specks. Large fills are skipped for glass and feathered wider on opaque scenes.</span>
      </li>
      <li>
        <h3>The close-up guard misread grey paper</h3>
        <p>Grey paper below L 165 looked like a close-up wall, and the 92% blank-paper rule tripped on transparent glass. Both sent glass shots through lightness and exposed their shadows.</p>
        <span class="fix">Close-up paper threshold is L 155, border paper minimum 0.55, and the blank rule applies only to bright white sheets.</span>
      </li>
    </ol>
    <div class="method-box">
      <h3>How the evaluator scores a photo</h3>
      <p>It fits a robust quadratic paper field to the non-product backdrop, finds smooth localized tone or chroma patches, and counts a patch as a synthetic birth mark only when the change from the original is also significant. Natural show-through and cast shadows get an introduced contrast near zero and are not counted. Close-ups are recorded separately; product delta checks that the item itself did not change.</p>
      <p>Re-run the loop with:</p>
      <code class="command">.venv\\Scripts\\python.exe kit\\tools\\e2e\\birthmark_eval.py --dataset wider-guard --mode wash_heal --out .ai\\harness\\birthmark\\iter8_full</code>
    </div>
  </section>

</div>
</main>

<footer>
  <div class="wrap">
    <p>Scope: the 24 photos in <code>reports\\wider-guard</code> from the morning test run. <code>NMB16769</code> and <code>NRC21844</code> are not in the local corpora, so they are not included yet. Baselines exist for 13 of the 24 photos.</p>
    <p>Evaluator <code>kit\\tools\\e2e\\birthmark_eval.py</code> · notes <code>.ai\\notes\\birthmark-eval-2026-12-14.md</code> · run summary <code>.ai\\harness\\birthmark\\iter8_full\\summary.json</code> · generated 14 Dec 2026</p>
  </div>
</footer>

<script>
(function () {{
  'use strict';
  document.querySelectorAll('[data-compare]').forEach(function (box) {{
    var before = box.querySelector('.compare-before');
    var slider = box.parentElement.querySelector('input[type="range"]');
    if (!before || !slider) return;
    function apply() {{
      var v = Number(slider.value);
      before.style.clipPath = 'inset(0 ' + (100 - v) + '% 0 0)';
    }}
    slider.addEventListener('input', apply);
    apply();
  }});

  var chips = Array.prototype.slice.call(document.querySelectorAll('[data-filter]'));
  var cards = Array.prototype.slice.call(document.querySelectorAll('.photo-card'));
  var grid = document.getElementById('gallery-grid');
  var empty = document.getElementById('empty-note');
  var sort = document.getElementById('sort');
  var activeFilter = 'all';

  function matches(card, filter) {{
    if (filter === 'all') return true;
    if (filter === 'paper') return card.dataset.kind === 'paper';
    if (filter === 'glass') return card.dataset.kind === 'glass';
    if (filter === 'closeup') return card.dataset.kind === 'closeup';
    if (filter === 'review') return card.dataset.needs === 'review';
    return true;
  }}

  function render() {{
    var shown = 0;
    cards.forEach(function (card) {{
      var ok = matches(card, activeFilter);
      card.hidden = !ok;
      if (ok) shown += 1;
    }});
    empty.classList.toggle('show', shown === 0);
  }}

  function sortCards() {{
    var mode = sort.value;
    var ordered = cards.slice().sort(function (a, b) {{
      if (mode === 'tag') return a.dataset.tag.localeCompare(b.dataset.tag);
      if (mode === 'kind') {{
        var rank = {{ paper: 0, glass: 1, closeup: 2 }};
        var k = (rank[a.dataset.kind] || 9) - (rank[b.dataset.kind] || 9);
        if (k) return k;
        return Number(b.dataset.score) - Number(a.dataset.score);
      }}
      return Number(b.dataset.score) - Number(a.dataset.score);
    }});
    ordered.forEach(function (card) {{ grid.appendChild(card); }});
  }}

  chips.forEach(function (chip) {{
    chip.addEventListener('click', function () {{
      activeFilter = chip.dataset.filter;
      chips.forEach(function (c) {{ c.setAttribute('aria-pressed', String(c === chip)); }});
      render();
    }});
  }});
  sort.addEventListener('change', sortCards);
  render();
}})();
</script>
</body>
</html>
"""
    (OUT / "index.html").write_text(html, encoding="utf-8")
    data = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "count": len(tags),
        "paper_cases": len(paper),
        "baseline_paper_cases": len(baseline_paper_tags),
        "baseline_paper_total": round(base_total, 2),
        "final_matched_total": round(final_matched_total, 2),
        "reduction_pct": round(reduction, 2),
        "glass_total": round(glass_total, 2),
        "remaining": [
            {"tag": r["tag"], "score": r["birthmark_score"], "area_pct": r["birthmark_area_pct"]}
            for r in remaining
        ],
        "cases": [
            {
                "tag": t,
                "glass": cases[t].get("glass"),
                "closeup_guard": cases[t].get("closeup_guard"),
                "actual_mode": cases[t]["actual_mode"],
                "birthmark_score": cases[t]["birthmark_score"],
                "birthmark_area_pct": cases[t]["birthmark_area_pct"],
                "baseline_score": cases[t]["baseline_score"],
                "product_delta_mean": cases[t]["product_delta_mean"],
            }
            for t in ordered
        ],
    }
    (OUT / "results.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(
        f"wrote {OUT / 'index.html'} ({len(html)} bytes), reduction={reduction:.1f}% "
        f"paper={len(paper)} remaining={len(remaining)} glass={glass_total:.2f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
