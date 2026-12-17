# Validation comparison report

- **Manifest:** `C:\Users\Joe\Documents\Playground\photo-pipeline\validation\gcp-150\manifest.json`
- **Local:** `validation\gcp-150\out-local`
- **Remote:** `validation\gcp-150\out-docker-cpu`
- **Processed:** local 150/150 | remote 150/150 | missing 0
- **Passed:** True | failures: none
- **Pixel identical cases:** 136/150
- **Mean abs diff (case mean):** 0.0 (max case 0.001)
- **Pct pixels diff>8 (case max):** 0.0 (mean 0.0)
- **SSIM:** mean 1.0 min 0.99999
- **Mask IoU:** mean 1.0 min 1.0 (cases 147)
- **Latency ms:** local p50 17589.3 p95 37753.8 | remote p50 12945.3 p95 19943.0
- **Eval quality pass:** local 116/150 | remote 116/150
- **Eval mode differences:** 0 []
- **Eval max abs deltas:** `{"birthmark_score": 0.0, "product_delta_mean": 0.0, "product_detail_changed_pct": 0.0, "erased_attached_pct": 0.0, "prop_score": 0.0, "outline_score": 0.01, "edge_shadow_delta": 0.0, "inner_rim_roughness": 0.0}`

## Worst pixel differences

- `wg_NRC25242__0001` mean=0.001 pct>8=0.0 ssim=0.99999 mask_iou=1.0
- `new_2026-12-14_0143` mean=0.0002 pct>8=0.0 ssim=1.0 mask_iou=1.0
- `h50_NMB16398__0005` mean=0.0001 pct>8=0.0 ssim=1.0 mask_iou=1.0
- `h50_NMZ9081__0006` mean=0.0001 pct>8=0.0 ssim=1.0 mask_iou=1.0
- `h50_NRR5997__0002` mean=0.0001 pct>8=0.0 ssim=1.0 mask_iou=1.0
- `h50_NRR5999__0002` mean=0.0001 pct>8=0.0 ssim=1.0 mask_iou=1.0
- `p20_1634_0040` mean=0.0 pct>8=0.0 ssim=1.0 mask_iou=1.0
- `p20_1634_0041` mean=0.0 pct>8=0.0 ssim=1.0 mask_iou=1.0
- `p20_1634_0056` mean=0.0 pct>8=0.0 ssim=1.0 mask_iou=1.0
- `p20_1634_0057` mean=0.0 pct>8=0.0 ssim=1.0 mask_iou=1.0
