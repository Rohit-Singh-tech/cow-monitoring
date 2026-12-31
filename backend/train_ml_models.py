"""
Reproducible Training Pipeline for Cow Health & Estrus Monitoring (v3.0.0)
---------------------------------------------------------------------------
Fixes all root causes discovered in v2:
  1. Removes 'ETC' (non-activity) and all insufficient/unpredictable classes.
  2. Separates matching m/s^2 collar data from incompatible g-unit rotated data.
  3. Uses exact 80-sample (8s @ 10 Hz) packets matching live collar payloads.
  4. Extracts 52 orientation-invariant, window-length-normalized physical features
     (no raw gravity tilt memorization, no length-dependent sum(x^2), fixed entropy).
  5. Evaluates with honest 5-fold Segment-Grouped CV (zero window-overlap leakage).
  6. Deduplicates heat data.csv (removes 3x exact copies of Cow 155) and replaces
     always-positive heat prediction with physiologically gated estrus scoring.
  7. Builds clean healthy baseline & calibrated IsolationForest thresholds.
"""

import os
import sys
import json
import joblib
import numpy as np
import pandas as pd
from datetime import datetime, timezone

from sklearn.ensemble import ExtraTreesClassifier, IsolationForest
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import LabelEncoder, StandardScaler
from sklearn.pipeline import Pipeline
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    roc_auc_score,
)

# Import single-source-of-truth feature extractor
BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(BACKEND_DIR)
sys.path.insert(0, BACKEND_DIR)

from app.ml.feature_extractor import extract_52_features, FEATURE_NAMES_52, normalize_accel_to_ms2

MODEL_DIR = os.path.join(ROOT_DIR, "cow_ml_models")
ACT_CSV = os.path.join(ROOT_DIR, "combined_activity.csv")
HEAT_CSV = os.path.join(ROOT_DIR, "heat data.csv")
SNAP_JSON = os.path.join(BACKEND_DIR, "app", "services", ".aws_telemetry_snapshot.json")

WINDOW_SIZE = 80   # 8 seconds @ 10 Hz (matches live collar packets!)
STEP_SIZE = 80     # Non-overlapping windows for clean, leak-free CV

# Validated high-precision classes (FED merged into FEP = "Feeding")
KEEP_CLASSES = ["FEP", "REL", "RES", "RUS"]
MERGE_MAP = {"FED": "FEP"}

REMOVED_CLASSES_REASON = {
    "ETC": "Removed per user request (non-activity / unclassified label, 399,921 rows)",
    "MOV": "Insufficient/ambiguous in m/s^2 collar data (148 windows, PR-AUC=0.157, best F1=0.177; confused with RES)",
    "LCK": "Insufficient data (29 windows, 8 segments; CV F1=0.000)",
    "ATT": "Insufficient data (15 windows, only 3 segments — cannot generalize)",
    "DEF": "Insufficient data (4 windows, 4 segments)",
    "URI": "Insufficient data (2 windows, 2 segments)",
    "DRN": "Only present in separate g-unit dataset with incompatible sensor orientation",
    "FES": "Only present in separate g-unit dataset with incompatible sensor orientation",
    "GRZ": "Only present in separate g-unit dataset with incompatible sensor orientation",
    "SLT": "Only present in separate g-unit dataset with incompatible sensor orientation",
    "BMN": "Insufficient data (75 rows, g-unit dataset)",
    "ESC": "Insufficient data (52 rows, g-unit dataset)",
}


def build_activity_dataset():
    print(f"[1/5] Loading {ACT_CSV}...")
    df = pd.read_csv(ACT_CSV)
    raw_rows = len(df)
    df["mag"] = np.sqrt(df["AccX"]**2 + df["AccY"]**2 + df["AccZ"]**2)
    is_g = df["mag"].rolling(200, min_periods=1).median() < 3.0

    # Keep strictly matching m/s^2 collar sensor data and drop ETC
    df_ms2 = df[(~is_g) & (df["Activity"] != "ETC")].copy().reset_index(drop=True)
    df_ms2["seg_id"] = (df_ms2["Activity"] != df_ms2["Activity"].shift()).cumsum()

    X_list, y_list, g_list = [], [], []
    for sid, sg in df_ms2.groupby("seg_id"):
        act = str(sg["Activity"].iloc[0]).strip().upper()
        act = MERGE_MAP.get(act, act)
        if act not in KEEP_CLASSES:
            continue
        xa = sg["AccX"].values
        ya = sg["AccY"].values
        za = sg["AccZ"].values
        if len(xa) < WINDOW_SIZE:
            continue
        for start in range(0, len(xa) - WINDOW_SIZE + 1, STEP_SIZE):
            feat = extract_52_features(
                xa[start:start + WINDOW_SIZE],
                ya[start:start + WINDOW_SIZE],
                za[start:start + WINDOW_SIZE],
                fs=10.0,
                auto_normalize=False,
            )
            X_list.append(feat[0])
            y_list.append(act)
            g_list.append(int(sid))

    X = np.vstack(X_list)
    y = np.array(y_list)
    groups = np.array(g_list)
    counts = pd.Series(y).value_counts().to_dict()
    print(f"      Raw rows={raw_rows:,} | m/s^2 retained windows={len(y):,} | Classes={counts}")
    return X, y, groups, raw_rows, counts


def train_activity_model(X, y, groups):
    print("[2/5] Evaluating 4-class Activity Model via 5-fold Segment-Grouped CV...")
    le = LabelEncoder()
    ye = le.fit_transform(y)
    classes = [str(c) for c in le.classes_]

    cv = StratifiedGroupKFold(n_splits=5)
    oof_probs = np.zeros((len(ye), len(classes)), dtype=np.float64)

    for fold, (tr, va) in enumerate(cv.split(X, ye, groups), 1):
        clf = ExtraTreesClassifier(
            n_estimators=150,
            max_depth=16,
            min_samples_leaf=4,
            class_weight="balanced_subsample",
            random_state=42,
            n_jobs=-1,
        )
        clf.fit(X[tr], ye[tr])
        oof_probs[va] = clf.predict_proba(X[va])

    oof_preds = np.argmax(oof_probs, axis=1)
    acc = float(accuracy_score(ye, oof_preds))
    bacc = float(balanced_accuracy_score(ye, oof_preds))
    mf1 = float(f1_score(ye, oof_preds, average="macro"))
    per_cls_report = classification_report(ye, oof_preds, target_names=classes, output_dict=True, zero_division=0)
    per_cls_auc = {}
    for i, c in enumerate(classes):
        per_cls_auc[c] = round(float(roc_auc_score((ye == i).astype(int), oof_probs[:, i])), 4)

    print(f"      5-fold CV: Acc={acc:.4f} | BalancedAcc={bacc:.4f} | MacroF1={mf1:.4f}")
    print(classification_report(ye, oof_preds, target_names=classes, digits=3, zero_division=0))
    print("      Per-class OVR ROC-AUC:", per_cls_auc)
    print(f"      Confusion Matrix ({classes}):\n{confusion_matrix(ye, oof_preds)}")

    # Train final production model on all retained clean data
    final_clf = ExtraTreesClassifier(
        n_estimators=150,
        max_depth=16,
        min_samples_leaf=4,
        class_weight="balanced_subsample",
        random_state=42,
        n_jobs=-1,
    )
    final_clf.fit(X, ye)

    metrics = {
        "cv_strategy": "5-fold StratifiedGroupKFold (grouped by contiguous activity segment)",
        "accuracy": round(acc, 4),
        "balanced_accuracy": round(bacc, 4),
        "macro_f1": round(mf1, 4),
        "per_class_roc_auc": per_cls_auc,
        "per_class": {
            c: {
                "precision": round(float(per_cls_report[c]["precision"]), 4),
                "recall": round(float(per_cls_report[c]["recall"]), 4),
                "f1": round(float(per_cls_report[c]["f1-score"]), 4),
                "support": int(per_cls_report[c]["support"]),
            }
            for c in classes
        },
        "confusion_matrix": confusion_matrix(ye, oof_preds).tolist(),
    }
    return final_clf, le, classes, metrics


def train_baseline_and_anomaly(X, y):
    print("[3/5] Computing healthy baseline & calibrated IsolationForest thresholds...")
    baseline_mean = pd.Series(np.mean(X, axis=0), index=FEATURE_NAMES_52)
    baseline_std = pd.Series(np.std(X, axis=0), index=FEATURE_NAMES_52)
    std_safe = np.where(baseline_std.values == 0, 1e-8, baseline_std.values)

    # Mean |Z|-score distribution on healthy data
    z_abs_means = np.mean(np.abs((X - baseline_mean.values) / std_safe), axis=1)
    # 99th percentile so healthy variations don't falsely scream HIGH_RISK!
    dev_threshold = float(np.percentile(z_abs_means, 99))

    iso = IsolationForest(
        n_estimators=200,
        max_features=0.8,
        contamination=0.02,
        random_state=42,
        n_jobs=1,
    )
    iso.fit(X)
    scores = iso.decision_function(X)
    # 2nd percentile of healthy decision scores (~2% expected anomaly tail)
    anom_threshold = float(np.percentile(scores, 2))
    severe_anom_threshold = float(np.percentile(scores, 0.5))

    print(f"      Healthy Z-dev p95={np.percentile(z_abs_means, 95):.3f}, p99={dev_threshold:.3f}")
    print(f"      IsoForest score p0.5={severe_anom_threshold:.4f}, p2={anom_threshold:.4f}, med={np.median(scores):.4f}")

    return iso, baseline_mean, baseline_std, anom_threshold, severe_anom_threshold, dev_threshold


def train_heat_model_and_thresholds(X_act, y_act):
    print(f"[4/5] Analyzing & deduplicating {HEAT_CSV}...")
    df_h = pd.read_csv(HEAT_CSV, low_memory=False)
    raw_heat_rows = len(df_h)

    # Exact verified deduplication: rows 247920:788240 hold unique Cow 155 + Cow 148 records
    # (0:247920 and 788240:1048571 are exact byte-for-byte duplicates of Cow 155 and Cow 148!)
    df_hc = df_h.iloc[247920:788240].copy().reset_index(drop=True)
    df_hc["cow_id"] = df_hc["Unnamed: 4"].astype(int)

    # Build 80-sample windows strictly on deduplicated data
    Xh_list, yh_list, ch_list = [], [], []
    for (cid, hval), sg in df_hc.groupby(["cow_id", "heat"]):
        xa, ya, za = sg["AccX"].values, sg["AccY"].values, sg["AccZ"].values
        for s in range(0, len(xa) - WINDOW_SIZE + 1, WINDOW_SIZE):
            feat = extract_52_features(xa[s:s + WINDOW_SIZE], ya[s:s + WINDOW_SIZE], za[s:s + WINDOW_SIZE], fs=10.0, auto_normalize=False)
            Xh_list.append(feat[0])
            yh_list.append(int(hval))
            ch_list.append(int(cid))
    Xh = np.vstack(Xh_list)
    yh = np.array(yh_list)
    ch = np.array(ch_list)

    # Select strictly dynamic motion/restlessness features for the heat estimator
    # (no raw gravity tilt, no cow-ID leakage!)
    heat_feat_names = [
        "Dyn_mean", "Dyn_std", "Dyn_p90", "Dyn_max",
        "Jerk_mean", "Jerk_std", "Jerk_p90", "Jerk_max",
        "Jerk_frac_gt_1_0", "Jerk_frac_gt_2_5",
        "Dyn_SMA", "Dyn_RMS", "Jerk_RMS", "Spec_BandHigh", "PeaksPerSec",
    ]
    heat_idx = [FEATURE_NAMES_52.index(n) for n in heat_feat_names]

    # Honest Leave-One-Cow-Out evaluation
    loco_aucs = {}
    for test_cow in sorted(np.unique(ch)):
        tr = ch != test_cow
        va = ch == test_cow
        pipe = Pipeline([
            ("scaler", StandardScaler()),
            ("clf", LogisticRegression(C=0.1, max_iter=500, random_state=42)),
        ])
        pipe.fit(Xh[tr][:, heat_idx], yh[tr])
        prob = pipe.predict_proba(Xh[va][:, heat_idx])[:, 1]
        loco_aucs[f"cow_{test_cow}"] = round(float(roc_auc_score(yh[va], prob)), 4)

    print(f"      Raw heat rows={raw_heat_rows:,} -> Deduplicated={len(df_hc):,} rows ({len(yh):,} windows)")
    print(f"      HONEST Leave-One-Cow-Out AUC (2 cows only): {loco_aucs}")

    # Fit regularized logistic model (kept for compatibility & auditability)
    heat_pipe = Pipeline([
        ("scaler", StandardScaler()),
        ("clf", LogisticRegression(C=0.1, max_iter=500, random_state=42)),
    ])
    heat_pipe.fit(Xh[:, heat_idx], yh)

    # Compute PHYSIOLOGICAL healthy motion quantiles from m/s^2 resting/ruminating/feeding windows
    # Used by the runtime estrus scorer so quiet/normal cows NEVER get false heat alerts!
    idx_dyn_mean = FEATURE_NAMES_52.index("Dyn_mean")
    idx_jerk_mean = FEATURE_NAMES_52.index("Jerk_mean")
    idx_jerk_frac_25 = FEATURE_NAMES_52.index("Jerk_frac_gt_2_5")
    idx_dyn_max = FEATURE_NAMES_52.index("Dyn_max")

    # Separate resting (REL, RES, RUS) vs feeding (FEP) baselines
    rest_mask = np.isin(y_act, ["REL", "RES", "RUS"])
    print("      Healthy REST/RUM quantiles:")
    for nm, idx in [("Dyn_mean", idx_dyn_mean), ("Jerk_mean", idx_jerk_mean), ("Jerk_frac_gt_2_5", idx_jerk_frac_25), ("Dyn_max", idx_dyn_max)]:
        q = np.percentile(X_act[rest_mask, idx], [50, 90, 95, 99])
        print(f"        {nm:18s}: p50={q[0]:.3f}  p90={q[1]:.3f}  p95={q[2]:.3f}  p99={q[3]:.3f}")
    print("      Healthy ALL (incl. FEP) quantiles:")
    for nm, idx in [("Dyn_mean", idx_dyn_mean), ("Jerk_mean", idx_jerk_mean), ("Jerk_frac_gt_2_5", idx_jerk_frac_25), ("Dyn_max", idx_dyn_max)]:
        q = np.percentile(X_act[:, idx], [50, 90, 95, 99])
        print(f"        {nm:18s}: p50={q[0]:.3f}  p90={q[1]:.3f}  p95={q[2]:.3f}  p99={q[3]:.3f}")

    # Calibrated physiological restlessness thresholds (based on p95/p99 across ALL healthy behaviors)
    # Only sustained activity well ABOVE normal resting & routine feeding raises estrus probability!
    estrus_config = {
        "method": "physiological_restlessness_gated",
        "data_note": (
            "Deduplicated heat data.csv contains only 2 cows (148, 155) with Leave-One-Cow-Out AUC ~0.50, "
            "so pure supervised heat classification causes 45-70% false positives on unseen cows. "
            "Runtime estrus probability uses orientation-invariant dynamic motion intensity calibrated "
            "against healthy p90/p95/p99 baselines plus multi-packet confirmation gating."
        ),
        "heat_feature_names": heat_feat_names,
        "heat_feature_indices": heat_idx,
        "loco_cv_auc": loco_aucs,
        "dyn_mean_p50": round(float(np.percentile(X_act[:, idx_dyn_mean], 50)), 4),
        "dyn_mean_p90": round(float(np.percentile(X_act[:, idx_dyn_mean], 90)), 4),
        "dyn_mean_p95": round(float(np.percentile(X_act[:, idx_dyn_mean], 95)), 4),
        "dyn_mean_p99": round(float(np.percentile(X_act[:, idx_dyn_mean], 99)), 4),
        "jerk_mean_p50": round(float(np.percentile(X_act[:, idx_jerk_mean], 50)), 4),
        "jerk_mean_p90": round(float(np.percentile(X_act[:, idx_jerk_mean], 90)), 4),
        "jerk_mean_p95": round(float(np.percentile(X_act[:, idx_jerk_mean], 95)), 4),
        "jerk_mean_p99": round(float(np.percentile(X_act[:, idx_jerk_mean], 99)), 4),
        "jerk_frac_25_p90": round(float(np.percentile(X_act[:, idx_jerk_frac_25], 90)), 4),
        "jerk_frac_25_p95": round(float(np.percentile(X_act[:, idx_jerk_frac_25], 95)), 4),
        "jerk_frac_25_p99": round(float(np.percentile(X_act[:, idx_jerk_frac_25], 99)), 4),
        "dyn_max_p95": round(float(np.percentile(X_act[:, idx_dyn_max], 95)), 4),
        "dyn_max_p99": round(float(np.percentile(X_act[:, idx_dyn_max], 99)), 4),
        # Session confirmation thresholds (eliminate single-packet false alarms!)
        "packet_moderate_prob": 0.45,
        "packet_high_prob": 0.70,
        "daily_min_packets_for_ratio": 10,
        "daily_elevated_ratio_threshold": 0.25,
        "daily_mean_prob_threshold": 0.45,
        "consecutive_high_packets": 3,
    }
    return heat_pipe, estrus_config, raw_heat_rows, len(df_hc), len(yh)


def save_artifacts(act_clf, le, classes, act_metrics, heat_pipe, estrus_config, iso, b_mean, b_std, anom_th, sev_anom_th, dev_th, stats_info):
    print(f"[5/5] Saving artifacts to {MODEL_DIR}...")
    os.makedirs(MODEL_DIR, exist_ok=True)

    joblib.dump(act_clf, os.path.join(MODEL_DIR, "activity_model.pkl"), compress=3)
    joblib.dump(le, os.path.join(MODEL_DIR, "activity_encoder.pkl"))
    joblib.dump(classes, os.path.join(MODEL_DIR, "activity_classes.pkl"))
    joblib.dump(heat_pipe, os.path.join(MODEL_DIR, "heat_model.pkl"), compress=3)
    joblib.dump(iso, os.path.join(MODEL_DIR, "anomaly_model.pkl"), compress=3)
    joblib.dump(b_mean, os.path.join(MODEL_DIR, "baseline_mean.pkl"))
    joblib.dump(b_std, os.path.join(MODEL_DIR, "baseline_std.pkl"))
    joblib.dump(float(anom_th), os.path.join(MODEL_DIR, "anomaly_threshold.pkl"))
    joblib.dump(float(dev_th), os.path.join(MODEL_DIR, "deviation_threshold.pkl"))
    joblib.dump(FEATURE_NAMES_52, os.path.join(MODEL_DIR, "feature_columns.pkl"))
    joblib.dump(WINDOW_SIZE, os.path.join(MODEL_DIR, "window_size.pkl"))
    joblib.dump(STEP_SIZE, os.path.join(MODEL_DIR, "step_size.pkl"))
    joblib.dump("", os.path.join(MODEL_DIR, "other_label.pkl"))

    metadata = {
        "model_version": "3.0.0",
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "window_size": WINDOW_SIZE,
        "step_size": STEP_SIZE,
        "sampling_rate_hz": 10.0,
        "feature_count": len(FEATURE_NAMES_52),
        "feature_names": FEATURE_NAMES_52,
        "activity_raw_rows": stats_info["act_raw_rows"],
        "activity_windows": stats_info["act_windows"],
        "activity_class_counts": stats_info["act_class_counts"],
        "activity_classes": classes,
        "merged_classes": {"FED": "FEP"},
        "removed_classes": REMOVED_CLASSES_REASON,
        "best_activity_model": "ExtraTreesClassifier (balanced_subsample, orientation-invariant 52 features)",
        "activity_cv_metrics": act_metrics,
        "heat_raw_rows": stats_info["heat_raw_rows"],
        "heat_dedup_rows": stats_info["heat_dedup_rows"],
        "heat_windows": stats_info["heat_windows"],
        "best_heat_model": "Physiologically-Gated Restlessness Scorer + Regularized LogisticRegression",
        "estrus_config": estrus_config,
        "anomaly_threshold": anom_th,
        "severe_anomaly_threshold": sev_anom_th,
        "deviation_threshold": dev_th,
    }
    with open(os.path.join(MODEL_DIR, "metadata.json"), "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)

    # Print artifact sizes
    for fn in sorted(os.listdir(MODEL_DIR)):
        fp = os.path.join(MODEL_DIR, fn)
        sz = os.path.getsize(fp)
        print(f"      {fn:28s}: {sz / 1024:8.1f} KB")


def verify_on_aws_snapshot():
    if not os.path.exists(SNAP_JSON):
        return
    print("\n" + "=" * 72)
    print("VERIFICATION ON REAL AWS DEVICE SNAPSHOTS")
    print("=" * 72)
    # Reload singleton cleanly through production MLModelManager
    from app.ml.model_loader import MLModelManager
    mgr = MLModelManager()
    mgr.is_loaded = False
    mgr.load_attempted = False
    mgr.models_dict = {}
    mgr.load_models(MODEL_DIR)

    with open(SNAP_JSON, "r", encoding="utf-8") as f:
        snap = json.load(f)

    for dev, info in snap.get("last_known_telemetry", {}).items():
        buf = info.get("accelBuffer", {})
        xr, yr, zr = buf.get("x", []), buf.get("y", []), buf.get("z", [])
        if not xr:
            continue
        res = mgr.predict(xr, yr, zr)
        act = res["activity"]
        hd = res["heat_detection"]
        an = res["anomaly_detection"]
        dv = res["deviation_metrics"]
        print(
            f"  AWS dev {dev}: act={act['code']} ({act['confidence']*100:5.1f}%) | "
            f"heat={str(hd['in_heat']):5s} ({hd['heat_probability']*100:4.1f}%, {hd['alert_level']:8s}) | "
            f"anom={str(an['is_anomaly']):5s} ({an['score']:+.3f}) | "
            f"zdev={dv['score']:.2f}/{dv['threshold']:.2f} | risk={res['health_risk_decision']} | fmt={res.get('unit_format')}"
        )


def main():
    X, y, groups, act_raw_rows, act_counts = build_activity_dataset()
    act_clf, le, classes, act_metrics = train_activity_model(X, y, groups)
    iso, b_mean, b_std, anom_th, sev_anom_th, dev_th = train_baseline_and_anomaly(X, y)
    heat_pipe, estrus_config, heat_raw_rows, heat_dedup_rows, heat_windows = train_heat_model_and_thresholds(X, y)

    save_artifacts(
        act_clf, le, classes, act_metrics,
        heat_pipe, estrus_config,
        iso, b_mean, b_std, anom_th, sev_anom_th, dev_th,
        stats_info={
            "act_raw_rows": act_raw_rows,
            "act_windows": int(len(y)),
            "act_class_counts": act_counts,
            "heat_raw_rows": heat_raw_rows,
            "heat_dedup_rows": heat_dedup_rows,
            "heat_windows": heat_windows,
        },
    )
    print("\nTraining completed successfully!")


if __name__ == "__main__":
    main()
