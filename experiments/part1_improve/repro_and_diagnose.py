"""Step 1-2: reproduce the committed baseline (consequence_flag 0.743 / best_single 0.838)
and diagnose WHY the consequence model underperforms. Reads the saved features read-only;
writes nothing to the original tree.

    python experiments/part1_improve/repro_and_diagnose.py
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
from brainrisk.risk import (feature_groups, make_model, oof_scores, summarise,  # noqa: E402
                            threshold_for_sensitivity, operating_point)

CSV = REPO / "results/brats2023/case_features.csv"
REGION, REL_MIN, ABS_MIN_ML, TARGET_SENS = "WT", 0.25, 1.0, 0.90


def label_conseq(df, region=REGION):
    rel = df[f"{region}_rel_err"]
    y = ((rel >= REL_MIN) & (df[f"{region}_abs_err_ml"] >= ABS_MIN_ML)).astype(float)
    return y.where(rel.notna())


def auroc(y, s):
    from sklearn.metrics import roc_auc_score
    return roc_auc_score(y, s)


def main():
    df = pd.read_csv(CSV)
    df["y"] = label_conseq(df)
    df = df[df["y"].notna()].copy()
    dev = df[df["split"] == "risk_dev"].copy()
    test = df[df["split"] == "risk_test"].copy()
    ydev, yte = dev["y"].to_numpy(int), test["y"].to_numpy(int)
    print(f"dev n={len(dev)} pos={ydev.sum()} ({ydev.mean():.1%}) | "
          f"test n={len(test)} pos={yte.sum()} ({yte.mean():.1%})")

    groups = feature_groups(df.columns, REGION)
    print("\nfeature-group sizes:")
    for g, cols in groups.items():
        print(f"  {g:22s} {len(cols):3d} features   events/feature(dev) = {ydev.sum()/max(len(cols),1):.2f}")

    # ---- reproduce the committed numbers ----
    print("\n=== REPRODUCE committed baseline (test AUROC) ===")
    # consequence_flag = logistic on 'combined' (all regions)
    feats = groups["combined"]
    Xdev, Xte = dev[feats].to_numpy(float), test[feats].to_numpy(float)
    from sklearn.base import clone
    m = clone(make_model("logistic")).fit(Xdev, ydev)
    s_cf = m.predict_proba(Xte)[:, 1]
    print(f"  consequence_flag (logistic, combined {len(feats)} feats): test AUROC {auroc(yte, s_cf):.3f}  (committed 0.743)")

    # best single uncertainty feature by |corr| on dev
    unc = groups["uncertainty"]
    best = max(unc, key=lambda c: abs(np.corrcoef(dev[c].fillna(dev[c].median()), ydev)[0, 1]))
    s_bs = test[best].fillna(dev[best].median()).to_numpy()
    print(f"  best_single_uncertainty ('{best}'):                       test AUROC {auroc(yte, s_bs):.3f}  (committed 0.838)")

    # ---- diagnostics ----
    print("\n=== DIAGNOSE: dev->test gap per model (overfitting fingerprint) ===")
    for gname in ["combined", "boundary_morphology", "uncertainty", "disagreement", "volume_only"]:
        cols = groups[gname]
        Xd, Xt = dev[cols].to_numpy(float), test[cols].to_numpy(float)
        dev_oof = oof_scores(make_model("logistic"), Xd, ydev)
        mm = clone(make_model("logistic")).fit(Xd, ydev)
        st = mm.predict_proba(Xt)[:, 1]
        a_dev, a_te = auroc(ydev, dev_oof), auroc(yte, st)
        print(f"  {gname:20s} ({len(cols):2d} feats)  dev-CV {a_dev:.3f}  test {a_te:.3f}  gap {a_dev-a_te:+.3f}")

    print("\n=== DIAGNOSE: per-feature univariate dev-CV AUROC (top 15) ===")
    rows = []
    for c in groups["combined"]:
        x = dev[c].fillna(dev[c].median()).to_numpy().reshape(-1, 1)
        oof = oof_scores(make_model("logistic"), x, ydev, folds=5, repeats=3)
        a = auroc(ydev, oof)
        rows.append((c, max(a, 1 - a)))  # direction-agnostic
    rows.sort(key=lambda r: -r[1])
    for c, a in rows[:15]:
        tag = "WT" if c.startswith("WT_") or c == "global_brain_entropy" else ("TC" if c.startswith("TC_") else ("ET" if c.startswith("ET_") else "glob"))
        print(f"  {a:.3f}  [{tag:4s}] {c}")

    # region contribution: WT-only vs all-region, uncertainty+disagreement only
    print("\n=== DIAGNOSE: does feeding TC/ET features help or hurt (dev-CV)? ===")
    for label, cols in [
        ("all-region combined", groups["combined"]),
        ("WT-only all feats", [c for c in groups["combined"] if c.startswith("WT_") or c.startswith("global_")]),
        ("WT unc+disagree only", [c for c in groups["uncertainty"] + groups["disagreement"] if c.startswith("WT_")]),
    ]:
        Xd = dev[cols].to_numpy(float)
        oof = oof_scores(make_model("logistic"), Xd, ydev)
        print(f"  {label:24s} ({len(cols):2d} feats)  dev-CV AUROC {auroc(ydev, oof):.3f}")


if __name__ == "__main__":
    main()
