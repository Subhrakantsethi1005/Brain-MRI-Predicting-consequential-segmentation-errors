"""Honest endpoint sweep: how does reference-free flag AUROC change across the
pre-registered primary + secondary endpoints? Same saved features, same protocol
(fit on risk_dev, one test pass). Reads case_features.csv read-only; writes only
under experiments/part1_improve/results/.

    python experiments/part1_improve/endpoint_sweep.py
"""
import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
import numpy as np
import pandas as pd
from sklearn.base import clone

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
from brainrisk.risk import (feature_groups, make_model, oof_scores, operating_point,  # noqa: E402
                            summarise, threshold_for_sensitivity)
from sklearn.impute import SimpleImputer  # noqa: E402
from sklearn.linear_model import LogisticRegression  # noqa: E402
from sklearn.preprocessing import StandardScaler  # noqa: E402
from sklearn.pipeline import make_pipeline  # noqa: E402

CSV = REPO / "results/brats2023/case_features.csv"
OUT = Path(__file__).resolve().parent / "results"
TARGET_SENS, SEED = 0.90, 2026

# (name, region, labeller) -- primary + the pre-registered secondaries
ENDPOINTS = [
    ("WT rel>=25% & >=1mL (PRIMARY)", "WT", lambda d: (d["WT_rel_err"] >= 0.25) & (d["WT_abs_err_ml"] >= 1.0)),
    ("WT rel>=10%",                   "WT", lambda d: (d["WT_rel_err"] >= 0.10)),
    ("WT rel>=40%",                   "WT", lambda d: (d["WT_rel_err"] >= 0.40)),
    ("WT Dice<0.80",                  "WT", lambda d: (d["WT_dice"] < 0.80)),
    ("TC rel>=25% & >=1mL",           "TC", lambda d: (d["TC_rel_err"] >= 0.25) & (d["TC_abs_err_ml"] >= 1.0)),
]


def region_feats(df, region):
    g = feature_groups(df.columns, region)
    core = [c for c in g["combined"] if c.startswith(f"{region}_")]
    glob = [c for c in g["combined"] if c == "global_brain_entropy"]
    return core + glob, g["uncertainty"]


def logit_reg():  # the "fixed" regularised whole-region model
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                         LogisticRegression(C=0.1, class_weight="balanced", max_iter=5000))


def main():
    df = pd.read_csv(CSV)
    rows = []
    for name, region, lab in ENDPOINTS:
        y = lab(df).astype(float)
        valid = df[f"{region}_rel_err"].notna() if f"{region}_rel_err" in df else pd.Series(True, index=df.index)
        d = df[valid].copy(); d["y"] = y[valid]
        dev, test = d[d.split == "risk_dev"], d[d.split == "risk_test"]
        ydev, yte = dev["y"].to_numpy(int), test["y"].to_numpy(int)
        feats, unc = region_feats(df, region)

        # model A: regularised whole-region logistic
        Xd, Xt = dev[feats].to_numpy(float), test[feats].to_numpy(float)
        m = clone(logit_reg()).fit(Xd, ydev)
        sA = m.predict_proba(Xt)[:, 1]
        # model B: best single uncertainty feature (dev-chosen), as 1-feature logistic
        best = max(unc, key=lambda c: abs(np.corrcoef(dev[c].fillna(dev[c].median()), ydev)[0, 1]))
        mB = clone(make_model("logistic")).fit(dev[[best]].to_numpy(float), ydev)
        sB = mB.predict_proba(test[[best]].to_numpy(float))[:, 1]

        def block(s):
            r = summarise(yte, s, n_boot=2000, seed=SEED)
            t = threshold_for_sensitivity(yte, s, TARGET_SENS)
            op = operating_point(yte, s, t)
            return r["auroc"], r["auroc_lo"], r["auroc_hi"], op["retained_frac"], op["residual_error_rate"]

        aA = block(sA); aB = block(sB)
        rows.append({"endpoint": name, "test_pos": int(yte.sum()), "test_prev": f"{yte.mean():.1%}",
                     "reg_model_auroc": aA[0], "reg_lo": aA[1], "reg_hi": aA[2],
                     "best_single_auroc": aB[0], "retain@90": aA[3], "resid@90": aA[4]})
        print(f"{name:34s} pos={int(yte.sum()):3d} ({yte.mean():5.1%})  "
              f"reg-model {aA[0]:.3f} [{aA[1]:.3f},{aA[2]:.3f}]  "
              f"best-single {aB[0]:.3f}  retain@90 {aA[3]:.0%}  resid {aA[4]:.1%}", flush=True)

    pd.DataFrame(rows).to_csv(OUT / "endpoint_sweep.csv", index=False)
    (OUT / "endpoint_sweep.json").write_text(json.dumps(rows, indent=2))
    print(f"\nsaved: {OUT/'endpoint_sweep.csv'}")


if __name__ == "__main__":
    main()
