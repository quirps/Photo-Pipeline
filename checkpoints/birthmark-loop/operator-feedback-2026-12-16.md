# Operator review feedback - expanded overnight 2026-12-16

Source: operator review of the expanded-overnight HTML report (`reports/birthmark-2026-12-16/index.html`).

## Verified passes / false positives from the old report

- `corpus_IMG_0064`, `corpus_IMG_0071`, `corpus_IMG_0107`, `corpus_IMG_0124`, `corpus_IMG_0163`, `corpus_NRC25197__0003`, `corpus_NRC25198__0003`, `corpus_NRC25198__0005`, `corpus_NRC25199__0005`, `corpus_NRC25253__0005`, `corpus_NRR5995__0001`: no visible defect; old modes were wrong.
- `debris_20261206T095830_1000002439`, `debris_20261206T095830_1000002440`, `h50_NMB16398__0004`: "image on top of another image" was an EXIF orientation preview bug (PIL preview not transposed while cv2 output was). Not an overlay failure.
- Close-up guards were being scored with paper metrics because the reconstructed summary lost the auto-detected `closeup_guard` flag. Fixed in the summary rebuild.

## Verified failures and corrected taxonomy

- `corpus_NMB16350__0001`: table shadow/edge still present at the bottom -> `background_objects_remaining`.
- `corpus_IMG_0037`: left book cover removed -> `product_damage` (was passing).
- `new_2026-12-14_0004`, `new_2026-12-14_0002`, `new_2026-12-14_0007`: jagged dark shadow nubs remain along the bottom rim -> new `edge_shadow_artifact` (0007 is subtle and still uncatched by the first metric).
- `p20_1634_0040`: bottom-left garment piece erased -> `product_damage` (was passing).
- `corpus_IMG_0047`: top title/cover text removed -> `product_damage` included (also retains `backdrop_patch` metric signal).

## Verification set

`sets/feedback-2026-12-16/manifest.csv`: 21 operator-labelled cases above plus 16 historical controls from `feedback.jsonl` without labels.
Current calibration on the 21 verified labels: **20 / 21 matched (95.2%)**.
Known miss: `new_2026-12-14_0007` (`edge_shadow_artifact` too subtle for the tight-band high-pass delta).

## Operator answers after first calibration

- `new_2026-12-14_0007`: same jagged-shadow class as `_0002`/`_0004`; subtle inner-rim nubs should fail.
- `corpus_IMG_0047`: removed top title is part of the product cover; `product_damage` confirmed as the primary mode.
- `corpus_NMB16350__0001`: bottom table shadow/edge should be removed as background; `background_objects_remaining` confirmed.
  - FIXED in stage S13 (`_subject_keep_guard` skips long dark neutral border bands): `NMB16350` now clean_numeric, prop 159.7 -> 0.0, 37-case set pass rate 81.1% -> 83.8%, no regressions in the 37-case set. Manifest label updated to `pass` for regression tracking.
