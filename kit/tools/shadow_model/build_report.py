"""Build the standard review report for a shadow matte model test run.

Reads <test-dir>/results_base.jsonl, results_model.jsonl, summary.json and
images/{orig,base,model}/<id>.jpg; writes a warm-paper review report using
kit/tools/e2e/review_report/template.py (wipe cards, lightbox, loupe,
auto-saving verdict/comments via review_report/server.py).
"""
from __future__ import annotations

import argparse
import html
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TOOLKIT = ROOT / "kit" / "tools" / "e2e" / "review_report"
if str(TOOLKIT) not in sys.path:
    sys.path.insert(0, str(TOOLKIT))
import template  # noqa: E402


def esc(v: object) -> str:
    return html.escape(str(v), quote=True)


def load_jsonl(path: Path) -> list[dict]:
    out = []
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-dir", default=str(ROOT / ".ai" / "harness" / "shadow-matte-2026-12-20" / "test"))
    ap.add_argument("--out", default=str(ROOT / "reports" / "shadow-matte-test-2026-12-20"))
    ap.add_argument("--title", default="Shadow matte model - small held-out test")
    args = ap.parse_args()

    test_dir = Path(args.test_dir)
    out_dir = Path(args.out)
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    base_rows = {r["tag"]: r for r in load_jsonl(test_dir / "results_base.jsonl")}
    model_rows = {r["tag"]: r for r in load_jsonl(test_dir / "results_model.jsonl")}
    summary = {}
    if (test_dir / "summary.json").is_file():
        summary = json.loads((test_dir / "summary.json").read_text(encoding="utf-8"))
    ids = [tag for tag in model_rows if tag in base_rows]
    cases = []
    for tag in ids:
        b = base_rows[tag]
        m = model_rows[tag]
        for kind in ("orig", "base", "model"):
            src = test_dir / kind / f"{tag}.jpg"
            if src.is_file():
                shutil.copyfile(src, img_dir / f"{tag}__{kind}.jpg")
        rb = float(b.get("rim_shadow_score") or 0.0)
        rm = float(m.get("rim_shadow_score") or 0.0)
        b_modes = list(b.get("modes") or [])
        m_modes = list(m.get("modes") or [])
        shadow_fixed = ("shadow_residue" in b_modes) and ("shadow_residue" not in m_modes)
        new_shadow = ("shadow_residue" not in b_modes) and ("shadow_residue" in m_modes)
        new_damage = ("product_damage" not in b_modes) and ("product_damage" in m_modes)
        regressed = (bool(b.get("pass")) and not bool(m.get("pass"))) or new_shadow or new_damage
        improved = (rb - rm) > 0.25 or shadow_fixed
        if regressed:
            outcome = "regressed"
        elif shadow_fixed:
            outcome = "shadow_fixed"
        elif improved:
            outcome = "improved"
        else:
            outcome = "unchanged"
        reduction = max(0.0, (rb - rm) / max(rb, 0.01)) if rb > 0 else 0.0
        cases.append(
            {
                "id": tag,
                "base": b,
                "model": m,
                "rb": rb,
                "rm": rm,
                "b_modes": b_modes,
                "m_modes": m_modes,
                "outcome": outcome,
                "reduction": min(1.0, reduction),
                "category": str(b.get("category") or ""),
                "operator_label": str(b.get("operator_label") or ""),
            }
        )
    order = {"regressed": 0, "shadow_fixed": 1, "improved": 2, "unchanged": 3}
    cases.sort(key=lambda c: (order.get(c["outcome"], 9), -c["rb"], c["id"]))

    counts = {k: sum(1 for c in cases if c["outcome"] == k) for k in order}
    reduced_cases = [c for c in cases if c["reduction"] >= 0.5 and c["rb"] > 0]
    base_sum = summary.get("baseline") or {}
    model_sum = summary.get("model_run") or {}
    gate = summary.get("gate") or {}
    inf = gate.get("inference_s") or []
    inf_max = max(inf) if inf else 0.0
    generated = datetime.now().isoformat(timespec="seconds")

    cards = []
    for c in cases:
        tag = c["id"]
        b = c["base"]
        m = c["model"]
        outcome = c["outcome"]
        badge_cls = {"regressed": "bad", "shadow_fixed": "good", "improved": "good", "unchanged": ""}.get(outcome, "")
        state_badge = f'<span class="state-badge {badge_cls}">{esc(outcome.upper())}</span>'
        badges = [
            f'<span class="badge">{esc(c["category"] or "case")}</span>',
            f'<span class="badge">orig rim {c["rb"]:.2f}</span>',
            f'<span class="badge">model rim {c["rm"]:.2f}</span>',
        ]
        pills = "".join(f'<span class="pill pill-bad">{esc(x)}</span>' for x in c["b_modes"])
        pills += "".join(f'<span class="pill">{esc(x)}</span>' for x in c["m_modes"])
        stats = [
            ("rim before", f"{c['rb']:.2f}"),
            ("rim after", f"{c['rm']:.2f}"),
            ("rim reduction", f"{c['reduction'] * 100:.0f}%"),
            ("modes before", esc(", ".join(c["b_modes"]) or "-")),
            ("modes after", esc(", ".join(c["m_modes"]) or "-")),
            ("peeled px", esc((m.get("shadow_model") or {}).get("peeled_pixels", ""))),
            ("model time", f"{float(m.get('elapsed_s') or 0):.1f}s"),
            ("baseline time", f"{float(b.get('elapsed_s') or 0):.1f}s"),
        ]
        stats_html = "".join(f"<div><dt>{esc(k)}</dt><dd>{v}</dd></div>" for k, v in stats)
        reasons = " ".join(
            sorted({f"before:{x}" for x in c["b_modes"]} | {f"after:{x}" for x in c["m_modes"]})
        )
        search = " ".join(
            [tag, c["category"], c["operator_label"], outcome, " ".join(c["b_modes"]), " ".join(c["m_modes"])]
        ).lower()
        variant_row = (
            '<div class="variant-row">'
            '<button class="variant-btn active" type="button" data-view="orig-meta" '
            f'data-before-src="images/{esc(tag)}__orig.jpg" data-after-src="images/{esc(tag)}__model.jpg" '
            'data-before-label="Original" data-after-label="Model">Orig &harr; model</button>'
            '<button class="variant-btn" type="button" data-view="meta-nometa" '
            f'data-before-src="images/{esc(tag)}__base.jpg" data-after-src="images/{esc(tag)}__model.jpg" '
            'data-before-label="Baseline" data-after-label="Model">Baseline &harr; model</button>'
            '<button class="variant-btn" type="button" data-view="orig-meta" '
            f'data-before-src="images/{esc(tag)}__orig.jpg" data-after-src="images/{esc(tag)}__base.jpg" '
            'data-before-label="Original" data-after-label="Baseline">Orig &harr; baseline</button>'
            "</div>"
        )
        review_box = (
            '<div class="review-box" data-review-box>'
            '<div class="review-row">'
            f'<div class="seg" role="radiogroup" aria-label="Verdict for {esc(tag)}">'
            '<button type="button" class="seg-btn pass" data-verdict="pass">Pass</button>'
            '<button type="button" class="seg-btn maybe" data-verdict="maybe">Maybe</button>'
            '<button type="button" class="seg-btn fail" data-verdict="fail">Fail</button>'
            "</div>"
            '<span class="rv-badge" data-rv-badge></span>'
            '<span class="save-state" data-save></span>'
            "</div>"
            f'<textarea data-comment rows="2" maxlength="4000" placeholder="Notes for this case (auto-saves)" aria-label="Comment for {esc(tag)}"></textarea>'
            "</div>"
        )
        cards.append(
            f"""<article class="photo-card" id="card-{esc(tag)}"
  data-tag="{esc(tag)}" data-part="{esc(c["category"] or "")}" data-mode="{esc((c["b_modes"] or ["pass"])[0])}"
  data-state="{'changed' if c['outcome'] != 'unchanged' else 'clean'}"
  data-changed="{'1' if c['outcome'] in ('shadow_fixed', 'improved', 'regressed') else '0'}"
  data-flag="{esc(outcome)}" data-reasons="{esc(reasons)}"
  data-diff="{c['reduction']:.6f}" data-search="{esc(search)}"
  data-orig="images/{esc(tag)}__orig.jpg" data-with="images/{esc(tag)}__model.jpg"
  data-without="images/{esc(tag)}__base.jpg" data-diffimg="">
  <div class="compare" tabindex="0" role="button" aria-label="Open larger comparison for {esc(tag)}">
    <img class="after" src="images/{esc(tag)}__model.jpg" alt="Model result for {esc(tag)}" loading="lazy">
    <img class="before" src="images/{esc(tag)}__orig.jpg" alt="Original for {esc(tag)}" loading="lazy">
    <span class="compare-tag tag-before">Original</span>
    <span class="compare-tag tag-after">Model</span>
  </div>
  <label class="wipe-label"><span class="sr-only">Compare original and model result for {esc(tag)}</span>
    <input type="range" min="0" max="100" value="50" step="any" aria-label="Wipe compare for {esc(tag)}">
  </label>
  <div class="wipe-state" data-wipe-state aria-live="polite"></div>
  {variant_row}
  <div class="card-meta">
    <div class="card-title">{state_badge}<h3><code>{esc(tag)}</code></h3></div>
    <div class="badges">{''.join(badges)}</div>
    <div class="pills">{pills}</div>
    <dl class="stats">{stats_html}</dl>
    {review_box}
  </div>
</article>"""
        )

    flag_options = "".join(
        f"<option value='{k}'>{k} ({v})</option>" for k, v in counts.items() if v
    )
    reason_tokens = sorted({t for c in cases for t in (f"before:{x}" for x in c["b_modes"])} | {t for c in cases for t in (f"after:{x}" for x in c["m_modes"])})
    reason_options = "".join(f"<option value='{esc(t)}'>{esc(t)}</option>" for t in reason_tokens)
    rows = "".join(
        f"<tr><th scope='row'><a href='#card-{esc(c['id'])}'><code>{esc(c['id'])}</code></a></th>"
        f"<td><code>{esc(c['outcome'])}</code></td>"
        f"<td class='num'>{c['rb']:.2f}</td><td class='num'>{c['rm']:.2f}</td>"
        f"<td class='num'>{c['reduction'] * 100:.0f}%</td>"
        f"<td><code>{esc(' '.join(c['b_modes']))}</code></td>"
        f"<td><code>{esc(' '.join(c['m_modes']))}</code></td></tr>"
        for c in cases
    )
    gate_text = "PASS" if gate.get("passed") else "NOT YET PASSED"
    body_html = f"""<header class="site-head">
  <div class="wrap"><div class="head-row">
    <h1>{esc(args.title)}</h1>
    <div>
      <span class="pill-top">{len(cases)} held-out golden cases</span>
      <span class="pill-top">small U-Net shadow matte &middot; CPU</span>
      <span class="pill-top">gate: {esc(gate_text)}</span>
    </div>
  </div></div>
</header>
<main class="wrap">
  <section class="hero">
    <div>
      <p class="eyebrow">shadow matte CNN &middot; PIPELINE_SHADOW_MODEL=1 vs baseline wash_heal</p>
      <p class="hero-figure">{counts.get('shadow_fixed', 0) + counts.get('improved', 0)}<span class="unit">cases improved over baseline</span></p>
      <p class="hero-lede">Rim-shadow failures before: <strong>{int(gate.get('shadow_residue_before', 0))}</strong>, after: <strong>{int(gate.get('shadow_residue_after', 0))}</strong> ({float(gate.get('shadow_reduction_pct', 0.0)):.0f}% reduction). Control regressions: <strong>{len(gate.get('control_regressions') or [])}</strong>, new product damage: <strong>{len(gate.get('new_product_damage') or [])}</strong>. Model inference p-max <strong>{inf_max:.2f}s</strong>. Gate: <strong>{esc(gate_text)}</strong>.</p>
    </div>
    <aside class="hero-side">
      <dl class="side-stats">
        <div><dt>Cases</dt><dd>{len(cases)}</dd></div>
        <div><dt>Shadow fixed</dt><dd>{counts.get('shadow_fixed', 0)}</dd></div>
        <div><dt>Improved</dt><dd>{counts.get('improved', 0)}</dd></div>
        <div><dt>Regressed</dt><dd>{counts.get('regressed', 0)}</dd></div>
      </dl>
      <p class="side-note">Generated {esc(generated)} &middot; model <code>{esc(summary.get('model', 'best.pt'))}</code></p>
    </aside>
  </section>
  <dl class="kpis">
    <div class="kpi"><dt>Baseline rim mean</dt><dd>{base_sum.get('rim_mean', 0)}</dd></div>
    <div class="kpi good"><dt>Model rim mean</dt><dd>{model_sum.get('rim_mean', 0)}</dd></div>
    <div class="kpi bad"><dt>Shadow residue before</dt><dd>{int(gate.get('shadow_residue_before', 0))}</dd></div>
    <div class="kpi good"><dt>Shadow residue after</dt><dd>{int(gate.get('shadow_residue_after', 0))}</dd></div>
    <div class="kpi good"><dt>Shadow fixed</dt><dd>{counts.get('shadow_fixed', 0)}</dd></div>
    <div class="kpi"><dt>&ge;50% rim reduction</dt><dd>{len(reduced_cases)}</dd></div>
    <div class="kpi"><dt>Pass before / after</dt><dd>{base_sum.get('pass', 0)} / {model_sum.get('pass', 0)}</dd></div>
    <div class="kpi"><dt>Inference max</dt><dd>{inf_max:.2f}s</dd></div>
  </dl>
  <section id="cases-table">
    <div class="section-head"><h2>Cases</h2><p>Every held-out case: baseline wash_heal vs model-assisted wash_heal. Click an ID to jump to the wipe card.</p></div>
    <div class="panel"><div class="table-wrap"><table>
      <thead><tr><th>Case</th><th>Outcome</th><th class="num">Rim before</th><th class="num">Rim after</th><th class="num">Reduction</th><th>Modes before</th><th>Modes after</th></tr></thead>
      <tbody>{rows}</tbody>
    </table></div></div>
  </section>
  <section id="gallery">
    <div class="section-head"><h2>Inspect cases</h2><p>Wipe between original and model result (or baseline), hover for the close-up loupe, click for the large side-by-side view. Verdicts and comments auto-save.</p></div>
    <div class="chips" id="state-chips">
      <button class="chip active" data-state="changed" type="button">Changed ({counts.get('shadow_fixed', 0) + counts.get('improved', 0) + counts.get('regressed', 0)})</button>
      <button class="chip" data-state="big" type="button">&ge;50% rim reduction ({len(reduced_cases)})</button>
      <button class="chip" data-state="all" type="button">All ({len(cases)})</button>
    </div>
    <div class="filters">
      <label>Outcome<select id="f-flag"><option value="">All outcomes</option>{flag_options}</select></label>
      <label>Reason<select id="f-reason"><option value="">All reasons</option>{reason_options}</select></label>
      <label>Mode<select id="f-mode"><option value="">All modes</option></select></label>
      <label>Review<select id="f-review"><option value="">All reviews</option><option value="unreviewed">Unreviewed</option><option value="pass">Pass</option><option value="maybe">Maybe</option><option value="fail">Fail</option><option value="commented">Commented</option></select></label>
      <label>Search<input id="f-search" type="search" placeholder="id, category, outcome, mode"></label>
      <label>Sort<select id="f-sort"><option value="default">Outcome order</option><option value="diff">Largest rim reduction</option><option value="tag">Case ID A-Z</option><option value="flag">Outcome, then ID</option></select></label>
      <span class="showing" id="showing"></span>
      <button class="chip" type="button" id="export-reviews">Export reviews JSON</button>
    </div>
    <div class="gallery" id="gallery-grid">
{chr(10).join(cards)}
    </div>
    <p class="empty-note" id="empty-note">No cases match these filters.</p>
  </section>
  <footer>
    <p>Source: <code>{esc(test_dir)}</code> &middot; standard review report from <code>kit/tools/e2e/review_report/</code></p>
  </footer>
</main>
"""
    out_html = out_dir / "index.html"
    template.write_report(out_html, f"{args.title} - Photo Pipeline", body_html, ids=ids)
    print(
        json.dumps(
            {
                "out": str(out_html),
                "cases": len(cases),
                "outcomes": counts,
                "gate": gate,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
