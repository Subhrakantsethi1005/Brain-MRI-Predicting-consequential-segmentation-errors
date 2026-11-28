"""Step 3-4: honest model search for the consequence-error flag.

Rules enforced here:
  * Frozen endpoint: WT rel_err>=0.25 AND abs_err>=1 mL (configs/preregistration.yaml).
  * Every candidate is scored ONLY by repeated stratified CV on risk_dev.
  * Hyperparameters (C, l1_ratio, k) are tuned INSIDE each CV training fold
    (LogisticRegressionCV / SelectKBest in-pipeline) -> no dev leakage.
  * The winner is chosen by dev-CV AUROC. The test set is read exactly once,
    at the very end, for the single winner (and for context baselines).
  * Reads results/brats2023/case_features.csv read-only; writes only under
    experiments/part1_improve/results/.

    python experiments/part1_improve/run_search.py
"""
import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")  # sklearn 1.9 deprecation chatter; behaviour unchanged

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.feature_selection import SelectKBest, f_classif
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, LogisticRegressionCV
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
from brainrisk.risk import (feature_groups, make_model, oof_scores, operating_point,  # noqa: E402
                            paired_bootstrap_diff, summarise, threshold_for_sensitivity)

CSV = REPO / "results/brats2023/case_features.csv"
OUT = Path(__file__).resolve().parent / "results"
OUT.mkdir(parents=True, exist_ok=True)
REGION, REL_MIN, ABS_MIN_ML, TARGET_SENS = "WT", 0.25, 1.0, 0.90
CV_FOLDS, CV_REPEATS = 5, 8
N_BOOT_DEV, N_BOOT_TEST = 400, 2000   # dev leaderboard CIs cheaper; final test CIs full
SEED = 2026


def label_conseq(df, region=REGION):
    rel = df[f"{region}_rel_err"]
    y = ((rel >= REL_MIN) & (df[f"{region}_abs_err_ml"] >= ABS_MIN_ML)).astype(float)
    return y.where(rel.notna())


def wt_cols(df, groups):
    """Only whole-tumour-relevant columns (predicting a WT error)."""
    core = [c for c in groups["combined"] if c.startswith("WT_")]
    glob = [c for c in groups["combined"] if c == "global_brain_entropy"]
    return core + glob


def logit_l2():   # C tuned inside each fold
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                         LogisticRegressionCV(Cs=np.logspace(-3, 2, 10), cv=4, penalty="l2",
                                              class_weight="balanced", max_iter=5000, scoring="roc_auc"))


def logit_l1():
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                         LogisticRegressionCV(Cs=np.logspace(-3, 2, 10), cv=4, penalty="l1",
                                              solver="liblinear", class_weight="balanced",
                                              max_iter=5000, scoring="roc_auc"))


def logit_elastic():  # liblinear can't do elasticnet; keep saga but cheap (one l1_ratio, fewer Cs)
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                         LogisticRegressionCV(Cs=np.logspace(-3, 2, 8), cv=4, penalty="elasticnet",
                                              solver="saga", l1_ratios=[0.5],
                                              class_weight="balanced", max_iter=3000, scoring="roc_auc"))


def logit_fixed(C):
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                         LogisticRegression(C=C, class_weight="balanced", max_iter=5000))


def logit_selectk(k):
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(),
                         SelectKBest(f_classif, k=k),
                         LogisticRegression(C=0.3, class_weight="balanced", max_iter=5000))


def gbm_tuned():
    return HistGradientBoostingClassifier(max_depth=2, learning_rate=0.03, max_iter=300,
                                          min_samples_leaf=20, l2_regularization=2.0,
                                          class_weight="balanced", random_state=SEED)


def calibrated(est):
    return CalibratedClassifierCV(est, method="isotonic", cv=5)


def cv_auroc(model, X, y):
    s = oof_scores(model, X, y, folds=CV_FOLDS, repeats=CV_REPEATS, seed=SEED)
    res = summarise(y, s, n_boot=N_BOOT_DEV, seed=SEED)
    return s, res["auroc"], res["auroc_lo"], res["auroc_hi"]


def main():
    df = pd.read_csv(CSV)
    df["y"] = label_conseq(df)
    df = df[df["y"].notna()].copy()
    dev = df[df["split"] == "risk_dev"].copy()
    test = df[df["split"] == "risk_test"].copy()
    ydev, yte = dev["y"].to_numpy(int), test["y"].to_numpy(int)
    groups = feature_groups(df.columns, REGION)

    WT = wt_cols(df, groups)
    WT_unc_dis = [c for c in WT if any(k in c for k in
                  ["mean_entropy", "mean_var", "sum_entropy", "vol_cv", "vol_range",
                   "sample_dice"])]
    ALL = groups["combined"]

    def X(cols, frame):
        return frame[cols].to_numpy(float)

    # ---------- candidate zoo (feature scope, model) ----------
    candidates = {
        "OLD combined logistic (C=1)":        (ALL,        make_model("logistic")),
        "combined GBM tuned":                 (ALL,        gbm_tuned()),
        "WT-all logistic L2 (C=1)":           (WT,         make_model("logistic")),
        "WT-all logistic L2-CV":              (WT,         logit_l2()),
        "WT-all logistic L1-CV (sparse)":     (WT,         logit_l1()),
        "WT-all logistic C=0.1":              (WT,         logit_fixed(0.1)),
        "WT-all logistic C=0.3":              (WT,         logit_fixed(0.3)),
        "WT-all GBM tuned":                   (WT,         gbm_tuned()),
        "WT unc+disagree L2-CV":              (WT_unc_dis, logit_l2()),
        "WT unc+disagree logistic C=0.3":     (WT_unc_dis, logit_fixed(0.3)),
        "WT SelectKBest(k=5) logistic":       (WT,         logit_selectk(5)),
        "WT SelectKBest(k=8) logistic":       (WT,         logit_selectk(8)),
        "WT-all L2-CV isotonic-calibrated":   (WT,         calibrated(logit_fixed(0.3))),
    }

    # single-feature baselines (dev-chosen), scored by dev CV too
    unc = groups["uncertainty"]
    best_corr = max(unc, key=lambda c: abs(np.corrcoef(dev[c].fillna(dev[c].median()), ydev)[0, 1]))
    # best single feature by dev-CV AUROC across all WT features (direction-agnostic)
    best_cv, best_cv_auc = None, 0
    for c in WT:
        x = dev[c].fillna(dev[c].median()).to_numpy().reshape(-1, 1)
        oof = oof_scores(make_model("logistic"), x, ydev, folds=5, repeats=5, seed=SEED)
        a = max(roc_auc_score(ydev, oof), 1 - roc_auc_score(ydev, oof))
        if a > best_cv_auc:
            best_cv, best_cv_auc = c, a

    # ---------- score everything on DEV via CV (print each as it finishes) ----------
    print(f"scoring {len(candidates)+2} candidates by {CV_REPEATS}x{CV_FOLDS} stratified CV "
          f"on risk_dev (n={len(dev)}, pos={ydev.sum()})...", flush=True)
    board = []
    dev_scores = {}
    for name, (cols, model) in candidates.items():
        s, a, lo, hi = cv_auroc(model, X(cols, dev), ydev)
        dev_scores[name] = (cols, model, s)
        board.append({"candidate": name, "n_features": len(cols),
                      "dev_cv_auroc": a, "dev_cv_lo": lo, "dev_cv_hi": hi})
        print(f"  [done] {name:38s} {len(cols):2d}f  dev-CV {a:.3f} [{lo:.3f},{hi:.3f}]", flush=True)

    # single-feature candidates (dev CV)
    for tag, feat in [("best_single_uncertainty(|corr|)", best_corr),
                      ("best_single(dev-CV)", best_cv)]:
        x = dev[feat].fillna(dev[feat].median()).to_numpy().reshape(-1, 1)
        s, a, lo, hi = cv_auroc(make_model("logistic"), x, ydev)
        # store as a real 1-feature logistic so test orientation is learned (not raw value)
        dev_scores[tag] = ([feat], make_model("logistic"), s)
        board.append({"candidate": f"{tag} = {feat}", "n_features": 1,
                      "dev_cv_auroc": a, "dev_cv_lo": lo, "dev_cv_hi": hi})
        print(f"  [done] {tag:38s}  1f  dev-CV {a:.3f} [{lo:.3f},{hi:.3f}]  ({feat})", flush=True)

    board.sort(key=lambda r: -r["dev_cv_auroc"])
    bdf = pd.DataFrame(board)
    bdf.to_csv(OUT / "leaderboard_dev.csv", index=False)
    print("\n================ DEV-CV LEADERBOARD (model selection) ================")
    print(bdf.to_string(index=False,
          formatters={"dev_cv_auroc": "{:.3f}".format, "dev_cv_lo": "{:.3f}".format,
                      "dev_cv_hi": "{:.3f}".format}))

    # ---------- lock the winner by DEV-CV, then ONE test pass ----------
    winner_name = board[0]["candidate"]
    print(f"\n>>> WINNER by dev-CV AUROC: {winner_name}")

    def fit_predict_test(entry, frame_dev, frame_test):
        cols, model, _ = entry
        m = clone(model).fit(X(cols, frame_dev), ydev)
        return m.predict_proba(X(cols, frame_test))[:, 1]

    # resolve the winner key back to dev_scores (board candidate strings were decorated for singles)
    def resolve(name):
        for k in dev_scores:
            if name == k or name.startswith(k):
                return k
        return name
    win_key = resolve(winner_name)

    # test evaluation: winner + fixed context baselines (frozen endpoint)
    report = {"endpoint": "WT rel>=0.25 & abs>=1mL", "n_dev": len(dev), "n_test": len(test),
              "dev_pos": int(ydev.sum()), "test_pos": int(yte.sum()),
              "selection": "winner chosen by dev-CV AUROC only; single frozen test pass",
              "winner": win_key, "test": {}}

    # Transparency: evaluate the top-K dev-ranked candidates on test (report ALL, no
    # cherry-picking), plus the two README reference points. The pre-declared headline
    # winner is the single best-by-dev-CV model (win_key); the rest are shown for context.
    TOPK = 6
    eval_set = {}
    for row in board[:TOPK]:
        k = resolve(row["candidate"])
        eval_set.setdefault(k, dev_scores[k])
    for ref in ["OLD combined logistic (C=1)", "best_single_uncertainty(|corr|)"]:
        eval_set.setdefault(ref, dev_scores[ref])

    dev_cv_lookup = {resolve(r["candidate"]): r["dev_cv_auroc"] for r in board}
    test_pred = {}
    for name, entry in eval_set.items():
        s_te = fit_predict_test(entry, dev, test)
        test_pred[name] = s_te
        res = summarise(yte, s_te, n_boot=N_BOOT_TEST, seed=SEED)
        t = threshold_for_sensitivity(yte, s_te, TARGET_SENS)
        op = operating_point(yte, s_te, t)
        report["test"][name] = {
            "dev_cv_auroc": dev_cv_lookup.get(name),
            "auroc": res["auroc"], "auroc_lo": res["auroc_lo"], "auroc_hi": res["auroc_hi"],
            "auprc": res["auprc"],
            "retained_frac@90sens": op["retained_frac"],
            "residual_error@90sens": op["residual_error_rate"]}

    # paired bootstrap: winner vs the 0.838 baseline and vs the old 0.743 model
    base = "best_single_uncertainty(|corr|)"
    old = "OLD combined logistic (C=1)"
    report["winner_vs_best_single"] = paired_bootstrap_diff(
        yte, test_pred[win_key], test_pred[base], n=N_BOOT_TEST)
    report["winner_vs_old_combined"] = paired_bootstrap_diff(
        yte, test_pred[win_key], test_pred[old], n=N_BOOT_TEST)

    (OUT / "frozen_test_result.json").write_text(json.dumps(report, indent=2))

    print(f"\n================ FROZEN TEST (top-{TOPK} dev candidates + refs) ================")
    print(f"  pre-declared headline winner (top dev-CV): {win_key}")
    for name, m in sorted(report["test"].items(), key=lambda kv: -kv[1]["auroc"]):
        star = " *" if name == win_key else "  "
        dcv = f"devCV {m['dev_cv_auroc']:.3f}" if m['dev_cv_auroc'] is not None else "devCV   -  "
        print(f" {star}{name:38s} {dcv}  test {m['auroc']:.3f} [{m['auroc_lo']:.3f},{m['auroc_hi']:.3f}]"
              f"  retain@90 {m['retained_frac@90sens']:.0%}  resid {m['residual_error@90sens']:.1%}")
    d1 = report["winner_vs_best_single"]; d2 = report["winner_vs_old_combined"]
    print(f"\n  winner - best_single_uncertainty: {d1['diff']:+.3f} [{d1['lo']:+.3f},{d1['hi']:+.3f}] p={d1['p']:.3f}")
    print(f"  winner - OLD combined (0.743):    {d2['diff']:+.3f} [{d2['lo']:+.3f},{d2['hi']:+.3f}] p={d2['p']:.3f}")
    print(f"\nsaved: {OUT/'leaderboard_dev.csv'}\n       {OUT/'frozen_test_result.json'}")


if __name__ == "__main__":
    main()
