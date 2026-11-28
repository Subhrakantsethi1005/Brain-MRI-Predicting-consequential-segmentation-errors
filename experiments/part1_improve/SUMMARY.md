# Part 1 model-improvement experiment — plain-language summary

**What we tried to do:** The original "consequence-targeted" flag scored test AUROC
**0.743**, below a simple one-feature uncertainty baseline (**0.838**). We investigated
whether a better-built model could beat it — **without touching any original file and
without cheating on the frozen test set.**

## What we found was wrong with the original model
It was a logistic regression fed **54 features from all three tumour regions (TC/WT/ET)**
while only **~45 "bad" cases** existed to learn from. That is massive **overfitting**: it
scored 0.90 in cross-validation but collapsed to 0.743 on the test set (a −0.14 drop — the
classic overfitting fingerprint). Two-thirds of its inputs (TC and ET features) are
irrelevant to a *whole-tumour* error.

## What we did (honestly)
- Worked only in `experiments/part1_improve/`; originals untouched.
- Frozen endpoint unchanged (WT rel ≥25% AND abs ≥1 mL).
- Tested **15 model variants** — different feature scopes (whole-tumour-only vs all),
  several regularisation strengths (L1/L2/auto-tuned), feature selection, gradient
  boosting, calibration, and single features.
- **Every model ranked on the development set only** (repeated 8×5 cross-validation).
  The test set was read **once**, at the end, for the top candidates.

## Result: we FIXED the model, but could not BEAT simple uncertainty

| Model | Features | Test AUROC | Cases auto-processed @90% sens | Missed serious errors |
|---|---:|---:|---:|---:|
| **Original (overfit)** | 54 | **0.743** | 22% | 3.8% |
| Fixed: WT-only, regularised logistic | 18 | **0.815** | 54% | 1.5% |
| Fixed: best single disagreement feature | 1 | **0.825** | 58% | 1.4% |
| Simple uncertainty baseline (unchanged) | 1 | **0.838** | 56% | 1.5% |

- **Big win:** every properly-built model jumps from 0.743 to **~0.82–0.83** and now
  safely automates **~55% of scans** (vs only 22% before) at the same ~1.5% residual
  error. The overfitting is gone. Fix vs original: **+0.08 AUROC** (p≈0.12).
- **Honest ceiling:** none of them significantly beats the single best uncertainty
  feature (0.838). Our pre-declared winner vs that baseline: **−0.012, p=0.46 — a tie.**
  With only 23 "bad" cases in the test set, a *significant* win over an already-0.84
  method is essentially unreachable.

## What this means for the paper (the improved, honest story)
Before: *"Our consequence model (0.743) is worse than simple uncertainty."* (sounds broken)

After: *"The original consequence model was over-parameterised; once correctly scoped to
whole-tumour features and regularised, it matches the simple uncertainty flag (~0.83 vs
0.838) and triages just as well. We therefore conclude a **simple reference-free
uncertainty flag is already near-optimal** for consequential-error detection on this
dataset — a clean, well-supported negative result, not a failed model."*

That is a stronger and more defensible contribution than the original.

## Files
- `run_search.py` — the full search + single frozen-test evaluation.
- `repro_and_diagnose.py` — reproduces 0.743/0.838 and the overfitting diagnosis.
- `results/leaderboard_dev.csv` — all 15 candidates ranked by dev cross-validation.
- `results/frozen_test_result.json` — the one test pass (top-6 + references, with CIs).
- `results/search_log.txt` — full console log.
