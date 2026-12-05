# Object protection and defect cleanup

The pipeline now ships a protect-and-heal baseline. This note covers the two-mask design, what is implemented, the limits, and the upgrade path.

## Two masks, not one

1. Object mask: a tight matte around each item of interest. Protected. Never inpainted.
2. Defect mask: dust, sensor spots, scratches, stray marks, glare, and other blemishes. Only these pixels are repaired.

The area outside the object mask is the background. It is not a defect. Inpainting the whole complement of a lasso will erase shadows, props, texture, and structure, and the result will stop matching the current background.

## Mode A: cutout

Use when the deliverable needs a transparent or flat background.

- Fast baseline: `rembg` with U2Net or ISNet. One command, soft alpha, works on common product shots.
- Better edges: BiRefNet, or SAM 2 prompted with a box or point, then a matting model such as ViTMatte or BackgroundMattingV2.
- Known classes: YOLO segmentation, or GroundingDINO plus SAM 2 for text prompts such as "the shoe".
- Output: RGBA PNG and the mask. Keep the original.

Tradeoff: salient-object models can include or drop thin parts such as straps and handles. Review the matte. A prompted SAM 2 box is more predictable than a fully automatic mask.

## Mode B: protect and heal

Recommended when the background stays. This is the tight-lasso, clean-outside idea done safely.

1. Build the object matte. Prompt SAM 2 with a box or point, or run BiRefNet. Refine edges with a matting model. Dilate the protection mask 2 to 4 px and feather it.
2. Build the defect mask. This is the missing piece in most pipelines. A generic detector does not exist. Start with:
   - small dark or bright specks: top-hat and black-hat morphology on the background region
   - color outliers: local median difference in Lab
   - manual brush strokes in the review page
   - a trained detector later, if the defects are consistent
3. Inpaint `defect_mask AND NOT object_mask`.
   - small defects: OpenCV Telea or Navier-Stokes
   - larger areas and texture: LaMa
   - repetitive texture where the current background must be preserved: patch-based clone (PatchMatch) before generative fill
4. Composite the original object back with the soft matte and feather. This guarantees the product pixels are unchanged.
5. Review with a mask toggle and an original versus cleaned diff.

Tradeoffs:

- OpenCV inpaint is fast and deterministic, but smears texture on larger holes.
- LaMa handles larger regions better and is still deterministic per model version.
- Patch-based clone keeps the current texture, but fails on strong structure such as edges and text.
- Generative fill can invent plausible content that was never in the frame. Use only when that is acceptable.

## Implemented baseline

`server/cleanup.py` ships the protect-and-heal path:

- Object mask: supplied `--masks/<stem>.png`, or rembg U2Net, or a GrabCut fallback. Holes are filled and small components are dropped.
- Defect mask: median, top-hat, black-hat, and color residual, thresholded above background noise. Connected components are limited by area and mean response, and the dilated object mask is excluded.
- Repair: OpenCV Telea or Navier-Stokes.
- Protection: composite the original object back through a feathered, dilated protection mask.
- Outputs: original, cleaned, diff heatmap, masks, previews, and `result.json`.
- Checks: deterministic rule checks plus an optional LLM judge.

Limits: the automatic detector targets small isolated blemishes. It will miss large wrinkles, glare, and low-contrast stains, and it can flag text or busy texture. Use `--defects` masks for hard cases. LaMa and SAM 2 are the next upgrades.

## What "smooth with the current background" means

If the goal is to match the existing background, prefer clone or patch-based fill over generative fill. If the goal is a clean studio look, generative fill is acceptable. Decide per shoot, not per image, and store the mode with the result.

## Suggested libraries

- Segmentation: `rembg`, `ultralytics` SAM, SAM 2, FastSAM, `transformers` BiRefNet and GroundingDINO.
- Matting: ViTMatte through `transformers`, BackgroundMattingV2.
- Inpainting: `opencv-python` (Telea, Navier-Stokes), `simple-lama-inpainting`, `diffusers` inpainting pipelines.
- Morphology and color: `opencv-python`, `scikit-image`.
- Review: the existing FastAPI page plus mask endpoints.

Model weights are large. Download them once, store them outside the repo, and pin versions. Do not download during a shoot.

## Current batch contract

- `tools/batch_test.py --input <folder>` writes one directory per item under `cleanup/`.
- Each item has `original.png`, `cleaned.png`, `diff.png`, `masks.png`, four previews, and `result.json`.
- The review page at `/review` reads the results. The rule checks and LLM judge are shown side by side.
- Originals are never overwritten. The input folder is read only.
- The batch logs the model source, thresholds, masks, and metrics in `result.json`.

## Future integration sketch

- `POST /analyze` returns sharpness, object masks, and suggested defect regions. It does not modify the original.
- `POST /clean` accepts the object mask, defect mask or strokes, and a mode. It returns a cleaned derivative and the masks used.
- Add manual defect strokes in the review page.
- Keep a human approval step before a cleaned image replaces the frame in the review grid.

## Comparing judges

The judge profiles are Gemini 2.5 Flash-Lite and DeepSeek 4.1 Flash. Run both across a batch:

```
python tools/compare_judges.py --root cleanup --profiles gemini,deepseek
```

The report includes verdict counts, agreement with the rule checks, and pairwise agreement. The rule checks remain the hard gate. Use the comparison to pick a default and tune the prompt, not to skip human review.

## Open questions

- The baseline is an in-place retouch. Add a cutout mode if transparent output is needed.
- Defect masks are automatic now. Manual `--defects` masks are supported. A brush UI is next.
- Which defects matter most: dust, scratches, glare, wrinkles, stray hair, reflections?
- Is generative fill acceptable, or must the pixels come from the existing frame?
- Does the object mask have to be tight to the pixel, or is a soft matte acceptable?
