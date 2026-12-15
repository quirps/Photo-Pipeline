# Gold guard gate

- **Passed:** False
- **Reason:** case_regressions: 1 regressions (allowed 0)
- **Baseline:** `.ai\harness\birthmark\gold-birefnet-2026-12-14\summary.json`
- **Candidate:** `.ai\harness\birthmark\gold-guard-iter1-2026-12-15\summary.json`
- **Cases:** 441 -> 441 | missing 0
- **Case regressions:** 1 | warnings: 1

## Checks

| Check | Passed | Detail |
|---|---|---|
| `missing_cases` | True | missing=0 (baseline 441, candidate 441) |
| `fallback_count` | True | 1 -> 1 |
| `paper_birthmark_score_total` | True | 1293.92 -> 1296.24 (tolerance +25.88) |
| `case_regressions` | False | 1 regressions (allowed 0) |

## Regressions

- `p20_1629_0026` [electronics_cables_hardware] `birthmark_score` 14.6 -> 16.92 (delta +2.320)

## Warnings

- `new_2026-12-14_0100` `birthmark_score(closeup)` 14.82 -> 23.33
