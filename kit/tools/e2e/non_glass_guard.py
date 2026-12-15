"""Non-glass guard: REBUILD-clean vs HEAL (gentle), with eval + wider test set.

- REBUILD: birefnet-general-lite mask -> clean white background. Keeps hangers that
  hold clothes (clips overlap the garment); birefnet drops extraneous things
  (tool, table edge, interior background) on its own.
- HEAL: gentle light (target 216) + clone dark/light specks outside the mask
  (glass route; kept background).
- Eval: non-paper close-up -> keep; bg-in-mask (permeation) high -> HEAL;
  faithful mask -> REBUILD (remnant check).
Every step logged to reports/wider-guard/events.jsonl.
"""
import sys, os, json
from pathlib import Path
from datetime import datetime, timezone
import numpy as np, cv2
from PIL import Image
from rembg import remove as bf_remove, new_session as bf_session

ROOT = Path(r"C:\Users\Joe\Documents\Playground\photo-pipeline")
sys.path.insert(0, str(ROOT/"kit"/"server")); os.chdir(ROOT/"kit"/"server")
import stage
OUT = ROOT/"reports"/"wider-guard"; OUT.mkdir(parents=True, exist_ok=True)
IMG = OUT/"img"; IMG.mkdir(exist_ok=True)
EV = OUT/"events.jsonl"; EV.write_text("")
def log(img, step, **kw):
    rec = {"ts": datetime.now(timezone.utc).isoformat(), "image": img, "step": step, **kw}
    open(EV, "a", encoding="utf-8").write(json.dumps(rec)+"\n")

BF = bf_session("birefnet-general-lite")

def load(p, maxd=1000):
    img = cv2.imread(str(p)); h, w = img.shape[:2]; s = maxd/max(h, w)
    return cv2.resize(img, (int(w*s), int(h*s)), interpolation=cv2.INTER_AREA) if s < 1 else img
def border_bg(img):
    h, w = img.shape[:2]; b = max(4, int(min(h, w)*0.08))
    ring = np.concatenate([img[:b].reshape(-1,3), img[-b:].reshape(-1,3), img[:,:b].reshape(-1,3), img[:,-b:].reshape(-1,3)])
    return np.median(ring, axis=0)
def ring_metrics(img):
    h, w = img.shape[:2]; b = max(4, int(min(h, w)*0.10))
    m = np.zeros((h, w), bool); m[:b,:]=1; m[-b:,:]=1; m[:,:b]=1; m[:,-b:]=1
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    return dict(sat=float(hsv[...,1][m].mean()), val=float(hsv[...,2][m].mean()))
def color_dist(img, bg): return np.linalg.norm(img.astype(np.float32)-bg[None,None,:], axis=2)
def get_mask(orig):
    rgb = cv2.cvtColor(orig, cv2.COLOR_BGR2RGB)
    m = np.array(bf_remove(Image.fromarray(rgb), session=BF, only_mask=True).convert("L"))
    if m.shape[:2] != orig.shape[:2]: m = cv2.resize(m, (orig.shape[1], orig.shape[0]))
    return (m > 127).astype(np.uint8)
def permeation(img, mask, bg, thr=32):
    pm = mask > 0
    return float(((color_dist(img, bg) < thr) & pm).sum()/max(1, pm.sum()))
def rebuild(orig, mask, bg, tol=32):
    h, w = orig.shape[:2]
    bg_like = (color_dist(orig, bg) < tol).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(bg_like, 8)
    truebg = np.zeros((h, w), np.uint8)
    for i in range(1, n):
        x, y, ww, hh, a = st[i]
        if x <= 1 or y <= 1 or x+ww >= w-1 or y+hh >= h-1: truebg[lab == i] = 1
    refined = (mask > 0) & (~truebg.astype(bool))
    n, lab, st, _ = cv2.connectedComponentsWithStats(refined.astype(np.uint8), 8)
    if n > 1:
        areas = sorted([(st[i, cv2.CC_STAT_AREA], i) for i in range(1, n)], reverse=True); main = areas[0][0]
        for a, i in areas[1:]:
            x, y, ww, hh, _ = st[i]
            if (x <= 2 or y <= 2 or x+ww >= w-2 or y+hh >= h-2) and a < 0.15*main: refined[lab == i] = False
    alpha = cv2.GaussianBlur(refined.astype(np.float32), (0, 0), 1.6)[:, :, None]
    out = (orig.astype(np.float32)*alpha + np.full_like(orig, 255).astype(np.float32)*(1-alpha)).astype(np.uint8)
    return out
def remnant_score(out, bg, tol=28):
    h, w = out.shape[:2]; m = (color_dist(out, bg) < tol).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8); area = 0; blobs = 0
    for i in range(1, n):
        a = st[i, cv2.CC_STAT_AREA]
        if a >= int(h*w*0.0015): area += a; blobs += 1
    return round(area/(h*w), 4), blobs
def anomalies(img, mask, thr=10, amin=2, amax=220, boundary=12):
    outside = ~cv2.dilate(mask, np.ones((boundary*2+1, boundary*2+1), np.uint8)).astype(bool)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY); comb = np.zeros(gray.shape, np.uint8)
    for k in (9, 17):
        ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        comb = np.maximum(comb, np.maximum(cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, ker), cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, ker)))
    an = ((comb > thr) & outside).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(an, 8); keep = np.zeros_like(an); cnt = 0
    for i in range(1, n):
        a = st[i, cv2.CC_STAT_AREA]
        if amin <= a <= amax: keep[lab == i] = 255; cnt += 1
    return cnt, keep
def heal_route(orig, mask):
    A = stage.lightness_stage(orig, target_white=216, max_gain=1.45)["cleaned"]
    for p in range(3):
        cnt, m = anomalies(A, mask, thr=12-2*p)
        if not m.any(): break
        A = cv2.inpaint(A, cv2.dilate(m, np.ones((3, 3), np.uint8)), 4, cv2.INPAINT_TELEA)
    cnt, _ = anomalies(A, mask, thr=10)
    return A, cnt

# ---- wider set: 5 flagged + glass + apparel + clutter, stride across hard-50 ----
hard = json.loads((ROOT/"reports/hard-50/hard50.json").read_text())["chosen"]
bykey = {(c["barcode"], c["frame"]): c for c in hard}
FLAG = [("NMB16670","0001"),("NRC25180","0004"),("NRC25052","0020"),("NRC25242","0001"),("NRC25245","0001")]
sel = [bykey[k] for k in FLAG if k in bykey]
seen = {(c["barcode"], c["frame"]) for c in sel}
glass = [c for c in hard if c.get("pick") == "glass" and (c["barcode"], c["frame"]) not in seen]
scene = [c for c in hard if c.get("pick") != "glass" and (c["barcode"], c["frame"]) not in seen]
for c in glass[::max(1, len(glass)//7)][:7]:
    if (c["barcode"], c["frame"]) not in seen: sel.append(c); seen.add((c["barcode"], c["frame"]))
for c in scene[::max(1, len(scene)//12)][:12]:
    if (c["barcode"], c["frame"]) not in seen: sel.append(c); seen.add((c["barcode"], c["frame"]))
print("wider set:", len(sel), "images")

recs = []
for c in sel:
    tag = f'{c["barcode"]}__{c["frame"]}'
    orig = load(ROOT/"reports/hard-50"/c["dir"]/"orig.jpg")
    cv2.imwrite(str(IMG/f"{tag}__orig.jpg"), orig, [cv2.IMWRITE_JPEG_QUALITY, 88])
    bg = border_bg(orig); rm = ring_metrics(orig); paper = rm["val"] > 150 and rm["sat"] < 40
    r = {"tag": tag, "barcode": c["barcode"], "frame": c["frame"], "kind": c.get("pick", ""), "paper_like": paper, "ring": rm}
    log(tag, "classify", paper_like=paper, ring_sat=round(rm["sat"],1), ring_val=round(rm["val"],1))
    if not paper:
        r.update(route="KEEP", verdict="accepted", note="non-paper close-up -> keep object", has_rebuild=False, has_heal=False)
        log(tag, "route", route="KEEP"); recs.append(r)
        (OUT/"results.json").write_text(json.dumps(recs, indent=2)); continue
    mask = get_mask(orig)
    perm = permeation(orig, mask, bg); r["permeation"] = round(perm, 3)
    # always produce both options (trial both)
    R = rebuild(orig, mask, bg); rs, blobs = remnant_score(R, bg)
    H, hcnt = heal_route(orig, mask)
    cv2.imwrite(str(IMG/f"{tag}__rebuild.jpg"), R, [cv2.IMWRITE_JPEG_QUALITY, 88])
    cv2.imwrite(str(IMG/f"{tag}__heal.jpg"), H, [cv2.IMWRITE_JPEG_QUALITY, 88])
    r.update(has_rebuild=True, has_heal=True, remnant=rs, heal_specks=hcnt)
    if perm >= 0.20:
        r.update(route="HEAL", verdict="accepted", note=f"bg inside mask {perm:.2f} -> HEAL (keep bg + gentle light + debris clean)")
    elif rs >= 0.002:
        r.update(route="HEAL", verdict="fallback", note=f"REBUILD remnant {rs} rejected -> HEAL fallback")
    else:
        r.update(route="REBUILD", verdict="accepted", note=f"faithful mask (bg-in-mask {perm:.3f}) -> REBUILD clean white")
    log(tag, "route", route=r["route"], verdict=r["verdict"], permeation=round(perm,3), remnant=rs, heal_specks=hcnt)
    recs.append(r)
    (OUT/"results.json").write_text(json.dumps(recs, indent=2))

(OUT/"results.json").write_text(json.dumps(recs, indent=2))
print("done", len(recs), "routes:", {k: sum(1 for x in recs if x["route"] == k) for k in ("REBUILD","HEAL","KEEP")})
