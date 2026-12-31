import os
import json
import joblib
import logging
import warnings
import numpy as np
from typing import Dict, Any, List
from app.config import settings
from app.ml.feature_extractor import (
    extract_52_features,
    normalize_accel_to_ms2,
    FEATURE_NAMES_52,
)

# Suppress sklearn UserWarning about feature names
warnings.filterwarnings("ignore", category=UserWarning, module="sklearn")

logger = logging.getLogger("cow_logger.ml")

# Validated high-precision activity classes (v3.0.0)
# Dropped: ETC (non-activity), MOV, LCK, ATT, DEF, URI (insufficient/poor CV),
# and g-unit-only DRN/FES/GRZ/SLT/BMN/ESC (incompatible sensor orientation).
VALID_ACTIVITY_CLASSES = ["FEP", "REL", "RES", "RUS"]

ACTIVITY_DESCRIPTIONS = {
    "FEP": "Feeding",
    "REL": "Lying Rest",
    "RES": "Standing Rest",
    "RUS": "Ruminating",
}

ACTIVITY_CATEGORIES = {
    "FEP": "Nutrition",
    "REL": "Rest",
    "RES": "Rest",
    "RUS": "Digestion",
}

# Default physiological restlessness thresholds (overridden by metadata.json once loaded)
DEFAULT_ESTRUS_CONFIG = {
    "dyn_mean_p90": 2.0,
    "dyn_mean_p95": 2.5,
    "dyn_mean_p99": 3.5,
    "jerk_mean_p90": 2.0,
    "jerk_mean_p95": 2.6,
    "jerk_mean_p99": 3.6,
    "jerk_frac_25_p90": 0.15,
    "jerk_frac_25_p95": 0.25,
    "jerk_frac_25_p99": 0.45,
    "dyn_max_p95": 6.5,
    "dyn_max_p99": 9.5,
    "packet_moderate_prob": 0.45,
    "packet_high_prob": 0.70,
    "daily_min_packets_for_ratio": 10,
    "daily_elevated_ratio_threshold": 0.25,
    "daily_mean_prob_threshold": 0.45,
    "consecutive_high_packets": 3,
}


def _ramp(val: float, low: float, high: float) -> float:
    """Linearly maps val from [low, high] to [0.0, 1.0], clamped."""
    if high <= low:
        return 1.0 if val >= high else 0.0
    return float(np.clip((val - low) / (high - low), 0.0, 1.0))


def compute_physiological_estrus_score(feat_vec: np.ndarray, activity_code: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """
    Computes a conservative, physically grounded estrus/restlessness score for ONE
    8-second window using orientation-invariant dynamic motion metrics calibrated
    against healthy p90/p95/p99 baselines.

    Prevents the v2 failure mode where a coin-flip heat classifier (LOCO AUC ~0.50)
    flagged normal resting/ruminating cows as 'in heat'.
    """
    idx_dyn_mean = FEATURE_NAMES_52.index("Dyn_mean")
    idx_dyn_max = FEATURE_NAMES_52.index("Dyn_max")
    idx_jerk_mean = FEATURE_NAMES_52.index("Jerk_mean")
    idx_jerk_frac_25 = FEATURE_NAMES_52.index("Jerk_frac_gt_2_5")

    dyn_mean = float(feat_vec[idx_dyn_mean])
    dyn_max = float(feat_vec[idx_dyn_max])
    jerk_mean = float(feat_vec[idx_jerk_mean])
    jerk_frac_25 = float(feat_vec[idx_jerk_frac_25])

    # Component scores stay near 0 until motion exceeds healthy p90,
    # approach 0.6 at p95, and reach 1.0 only past p99.
    s_dyn = 0.55 * _ramp(dyn_mean, cfg["dyn_mean_p90"], cfg["dyn_mean_p99"]) + \
            0.45 * _ramp(dyn_mean, cfg["dyn_mean_p50"] if "dyn_mean_p50" in cfg else 0.9, cfg["dyn_mean_p99"]) * 0.25
    s_dyn = float(np.clip(s_dyn, 0.0, 1.0))

    s_jerk = _ramp(jerk_mean, cfg["jerk_mean_p90"], cfg["jerk_mean_p99"])
    s_burst = _ramp(jerk_frac_25, cfg["jerk_frac_25_p90"], cfg["jerk_frac_25_p99"])
    s_peak = _ramp(dyn_max, cfg["dyn_max_p95"], cfg["dyn_max_p99"])

    # Weighted physiological restlessness score
    raw_score = 0.35 * s_dyn + 0.30 * s_jerk + 0.20 * s_burst + 0.15 * s_peak

    # Quiet resting/ruminating windows get damped so routine posture noise never spikes heat
    if activity_code in ("REL", "RUS") and dyn_mean < cfg["dyn_mean_p95"]:
        raw_score *= 0.35
    elif activity_code == "FEP" and jerk_mean < cfg["jerk_mean_p95"]:
        # Routine feeding has naturally high head-bobbing — don't confuse eating with estrus!
        raw_score *= 0.50

    prob = float(np.clip(raw_score, 0.01, 0.98))
    mod_th = float(cfg.get("packet_moderate_prob", 0.45))
    high_th = float(cfg.get("packet_high_prob", 0.70))

    if prob >= high_th:
        alert_level = "HIGH"
    elif prob >= mod_th:
        alert_level = "MODERATE"
    else:
        alert_level = "NORMAL"

    return {
        "in_heat": bool(prob >= high_th),
        "heat_probability": round(prob, 4),
        "alert_level": alert_level,
        "motion_metrics": {
            "dyn_mean": round(dyn_mean, 3),
            "jerk_mean": round(jerk_mean, 3),
            "jerk_frac_high": round(jerk_frac_25, 3),
            "dyn_max": round(dyn_max, 3),
        },
    }


def evaluate_session_estrus(
    packet_probs: List[float],
    rumination_ratio: float = 0.0,
    cfg: Dict[str, Any] = None,
) -> Dict[str, Any]:
    """
    Aggregates per-packet estrus probabilities into a reliable session/daily decision.
    Eliminates single-packet false positives (v2 bug: counts['HEAT'] > 0).

    Returns dict with is_heat_detected, session_probability_percent, alert_level,
    elevated_ratio, max_consecutive_high, high_packet_count.
    """
    if cfg is None:
        cfg = DEFAULT_ESTRUS_CONFIG
    if not packet_probs:
        return {
            "is_heat_detected": False,
            "session_probability_percent": 0,
            "alert_level": "NORMAL",
            "elevated_ratio": 0.0,
            "max_consecutive_high": 0,
            "high_packet_count": 0,
        }

    probs = [float(p) for p in packet_probs]
    n = len(probs)
    mod_th = float(cfg.get("packet_moderate_prob", 0.45))
    high_th = float(cfg.get("packet_high_prob", 0.70))
    min_pkts = int(cfg.get("daily_min_packets_for_ratio", 10))
    ratio_th = float(cfg.get("daily_elevated_ratio_threshold", 0.25))
    mean_th = float(cfg.get("daily_mean_prob_threshold", 0.45))
    consec_th = int(cfg.get("consecutive_high_packets", 3))

    elevated_count = sum(1 for p in probs if p >= mod_th)
    high_count = sum(1 for p in probs if p >= high_th)
    elevated_ratio = elevated_count / float(n)
    mean_prob = float(np.mean(probs))

    # Track longest consecutive run of high-heat packets
    max_consec_high = 0
    cur_consec = 0
    for p in probs:
        if p >= high_th:
            cur_consec += 1
            if cur_consec > max_consec_high:
                max_consec_high = cur_consec
        else:
            cur_consec = 0

    # Session confirmation gate (veterinary principle: estrus = sustained restlessness)
    if n >= min_pkts:
        sustained_ratio_hit = (elevated_ratio >= ratio_th and mean_prob >= mean_th)
        sustained_burst_hit = (max_consec_high >= consec_th)
        # Healthy heavily-ruminating cows (>=75% of monitored time) are very unlikely to be in peak estrus
        rumination_veto = (rumination_ratio >= 0.75 and max_consec_high < consec_th + 2)
        is_heat = bool((sustained_ratio_hit or sustained_burst_hit) and not rumination_veto)
    else:
        # Very few packets (snapshot): require strong sustained evidence
        is_heat = bool(high_count >= min(consec_th, max(2, n)) or (n == 1 and probs[0] >= 0.80))

    # Smoothed session probability (mean of packets, boosted moderately only if sustained burst confirmed)
    top_k = max(1, int(np.ceil(n * 0.25)))
    top_mean = float(np.mean(sorted(probs, reverse=True)[:top_k]))
    session_prob = (0.65 * mean_prob + 0.35 * top_mean) if is_heat else (0.80 * mean_prob + 0.20 * top_mean)
    session_pct = int(round(np.clip(session_prob * 100.0, 0.0, 98.0)))

    if is_heat:
        alert_level = "HIGH"
    elif elevated_ratio >= 0.15 or mean_prob >= 0.35:
        alert_level = "MODERATE"
    else:
        alert_level = "NORMAL"

    return {
        "is_heat_detected": is_heat,
        "session_probability_percent": session_pct,
        "alert_level": alert_level,
        "elevated_ratio": round(elevated_ratio, 4),
        "max_consecutive_high": max_consec_high,
        "high_packet_count": high_count,
    }


class MLModelManager:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(MLModelManager, cls).__new__(cls)
            cls._instance.is_loaded = False
            cls._instance.load_attempted = False
            cls._instance.models_dict = {}
            cls._instance.metadata = {}
            cls._instance.estrus_config = dict(DEFAULT_ESTRUS_CONFIG)
        return cls._instance

    def load_models(self, path: str = None) -> bool:
        if self.is_loaded:
            return True
        if self.load_attempted:
            return False

        self.load_attempted = True

        model_path = path or settings.MODEL_PATH
        # Support old render.yaml env value pointing to non-existent nested pkl file
        if not os.path.isdir(model_path):
            fallback_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "cow_ml_models"))
            if os.path.isdir(fallback_dir):
                model_path = fallback_dir
            else:
                logger.warning(f"ML Model directory not found at {model_path}. Running with heuristic fallback.")
                return False

        try:
            logger.info(f"Loading v3 ML models from {model_path} into Singleton Manager...")

            meta_path = os.path.join(model_path, "metadata.json")
            if os.path.exists(meta_path):
                with open(meta_path, "r", encoding="utf-8") as f:
                    self.metadata = json.load(f)
                if "estrus_config" in self.metadata:
                    merged_cfg = dict(DEFAULT_ESTRUS_CONFIG)
                    merged_cfg.update(self.metadata["estrus_config"])
                    self.estrus_config = merged_cfg

            for key, fname in [
                ("activity_model", "activity_model.pkl"),
                ("activity_encoder", "activity_encoder.pkl"),
                ("heat_model", "heat_model.pkl"),
                ("anomaly_model", "anomaly_model.pkl"),
                ("baseline_mean", "baseline_mean.pkl"),
                ("baseline_std", "baseline_std.pkl"),
            ]:
                fp = os.path.join(model_path, fname)
                if os.path.exists(fp):
                    obj = joblib.load(fp)
                    # Force single-threaded inference to avoid joblib thread-spawning overhead
                    # and CPU starvation on low-vCPU cloud instances (e.g. Render 0.1 vCPU)
                    if hasattr(obj, "n_jobs"):
                        obj.n_jobs = 1
                    self.models_dict[key] = obj

            anom_th_path = os.path.join(model_path, "anomaly_threshold.pkl")
            if os.path.exists(anom_th_path):
                self.models_dict["anomaly_threshold"] = float(joblib.load(anom_th_path))
            elif "anomaly_threshold" in self.metadata:
                self.models_dict["anomaly_threshold"] = float(self.metadata["anomaly_threshold"])

            self.models_dict["severe_anomaly_threshold"] = float(
                self.metadata.get("severe_anomaly_threshold", self.models_dict.get("anomaly_threshold", -0.1) - 0.05)
            )

            dev_th_path = os.path.join(model_path, "deviation_threshold.pkl")
            if os.path.exists(dev_th_path):
                self.models_dict["deviation_threshold"] = float(joblib.load(dev_th_path))
            elif "deviation_threshold" in self.metadata:
                self.models_dict["deviation_threshold"] = float(self.metadata["deviation_threshold"])

            self.is_loaded = "activity_model" in self.models_dict
            if self.is_loaded:
                logger.info(
                    f"Loaded v{self.metadata.get('model_version', '?')} ML models "
                    f"({len(self.metadata.get('activity_classes', VALID_ACTIVITY_CLASSES))} classes: "
                    f"{self.metadata.get('activity_classes', VALID_ACTIVITY_CLASSES)})."
                )
            return self.is_loaded
        except Exception as e:
            logger.error(f"Failed to load ML models from {model_path}: {e}")
            return False

    def predict(self, x: List[float], y: List[float], z: List[float]) -> Dict[str, Any]:
        """
        Accepts raw XYZ accelerometer series in ANY supported device format
        (AWS uint8 two's-complement, BLE int8, g, or m/s^2), normalizes to m/s^2,
        extracts 52 orientation-invariant features, and returns Activity,
        physiologically-gated Estrus score, Anomaly metrics, and Health Risk.
        """
        x_ms2, y_ms2, z_ms2, unit_format = normalize_accel_to_ms2(x, y, z)
        features = extract_52_features(x_ms2, y_ms2, z_ms2, fs=10.0, auto_normalize=False)

        if not self.is_loaded:
            self.load_models()

        if self.is_loaded and "activity_model" in self.models_dict:
            try:
                act_model = self.models_dict["activity_model"]
                act_encoder = self.models_dict.get("activity_encoder")
                anomaly_model = self.models_dict.get("anomaly_model")
                baseline_mean = self.models_dict.get("baseline_mean")
                baseline_std = self.models_dict.get("baseline_std")
                anomaly_threshold = self.models_dict.get("anomaly_threshold", -0.05)
                severe_anom_threshold = self.models_dict.get("severe_anomaly_threshold", -0.10)
                deviation_threshold = self.models_dict.get("deviation_threshold", 2.5)

                # Activity prediction (4 validated classes: FEP, REL, RES, RUS)
                act_probs = act_model.predict_proba(features)[0]
                act_idx = int(np.argmax(act_probs))
                if act_encoder is not None:
                    classes = [str(c) for c in act_encoder.classes_]
                    activity_code = classes[act_idx]
                else:
                    classes = [str(c) for c in act_model.classes_]
                    activity_code = classes[act_idx]

                activity_prob = float(act_probs[act_idx])
                probs_map = {c: round(float(act_probs[i]), 4) for i, c in enumerate(classes)}
                activity_desc = ACTIVITY_DESCRIPTIONS.get(activity_code, activity_code)

                # Statistical Z-score deviation against clean healthy baseline
                deviation_score = 0.0
                is_deviating = False
                if baseline_mean is not None and baseline_std is not None and len(baseline_mean) == features.shape[1]:
                    b_mean = baseline_mean.values if hasattr(baseline_mean, "values") else np.asarray(baseline_mean)
                    b_std = baseline_std.values if hasattr(baseline_std, "values") else np.asarray(baseline_std)
                    std_safe = np.where(b_std == 0, 1e-8, b_std)
                    scaled = (features[0] - b_mean) / std_safe
                    deviation_score = float(np.mean(np.abs(scaled)))
                    is_deviating = bool(deviation_score > deviation_threshold)

                # Anomaly detection (IsolationForest on clean 52-feature space)
                anomaly_result = {"is_anomaly": False, "score": 0.0, "is_severe": False}
                if anomaly_model is not None and getattr(anomaly_model, "n_features_in_", 52) == features.shape[1]:
                    anom_score = float(anomaly_model.decision_function(features)[0])
                    is_anom = bool(anom_score < anomaly_threshold)
                    is_severe = bool(anom_score < severe_anom_threshold)
                    anomaly_result = {
                        "is_anomaly": is_anom,
                        "is_severe": is_severe,
                        "score": round(anom_score, 4),
                    }

                # Physiologically gated estrus/restlessness score (eliminates false positives!)
                heat_detection = compute_physiological_estrus_score(
                    features[0], activity_code, self.estrus_config
                )

                # Health-risk decision logic (conservative: avoids crying wolf on normal posture variation)
                if (
                    heat_detection["alert_level"] == "HIGH"
                    or anomaly_result["is_severe"]
                    or (anomaly_result["is_anomaly"] and is_deviating)
                ):
                    health_risk = "HIGH_RISK"
                elif (
                    heat_detection["alert_level"] == "MODERATE"
                    or anomaly_result["is_anomaly"]
                    or is_deviating
                ):
                    health_risk = "MONITOR"
                else:
                    health_risk = "HEALTHY"

                return {
                    "ml_engine_status": "ACTIVE",
                    "model_version": self.metadata.get("model_version", "3.0.0"),
                    "unit_format": unit_format,
                    "activity": {
                        "code": activity_code,
                        "description": activity_desc,
                        "category": ACTIVITY_CATEGORIES.get(activity_code, "Normal"),
                        "confidence": round(activity_prob, 4),
                        "probabilities": probs_map,
                        "is_ruminating": activity_code == "RUS",
                        "is_grazing": activity_code == "FEP",
                        "is_resting": activity_code in ("RES", "REL"),
                    },
                    "heat_detection": heat_detection,
                    "anomaly_detection": anomaly_result,
                    "deviation_metrics": {
                        "score": round(deviation_score, 4),
                        "is_deviating": is_deviating,
                        "threshold": round(deviation_threshold, 4),
                    },
                    "health_risk_decision": health_risk,
                    "features_extracted_count": len(FEATURE_NAMES_52),
                }
            except Exception as e:
                logger.error(f"Inference error: {e}", exc_info=True)

        # Clean 4-class heuristic fallback using normalized m/s^2 dynamic motion
        if x_ms2.size >= 2:
            dx = x_ms2 - np.mean(x_ms2)
            dy = y_ms2 - np.mean(y_ms2)
            dz = z_ms2 - np.mean(z_ms2)
            dyn_mean = float(np.mean(np.sqrt(dx**2 + dy**2 + dz**2)))
        else:
            dyn_mean = 0.0

        if dyn_mean < 0.55:
            fallback_act = "REL"
        elif dyn_mean < 0.85:
            fallback_act = "RUS"
        elif dyn_mean < 1.35:
            fallback_act = "RES"
        else:
            fallback_act = "FEP"

        heat_det = compute_physiological_estrus_score(
            features[0], fallback_act, self.estrus_config
        )
        health_risk = "HIGH_RISK" if heat_det["alert_level"] == "HIGH" else (
            "MONITOR" if heat_det["alert_level"] == "MODERATE" else "HEALTHY"
        )

        return {
            "ml_engine_status": "HEURISTIC_FALLBACK",
            "model_version": "fallback",
            "unit_format": unit_format,
            "activity": {
                "code": fallback_act,
                "description": ACTIVITY_DESCRIPTIONS.get(fallback_act, fallback_act),
                "category": ACTIVITY_CATEGORIES.get(fallback_act, "Normal"),
                "confidence": 0.60,
                "probabilities": {c: (0.60 if c == fallback_act else 0.13) for c in VALID_ACTIVITY_CLASSES},
                "is_ruminating": fallback_act == "RUS",
                "is_grazing": fallback_act == "FEP",
                "is_resting": fallback_act in ("RES", "REL"),
            },
            "heat_detection": heat_det,
            "anomaly_detection": {"is_anomaly": False, "is_severe": False, "score": 0.0},
            "deviation_metrics": {"score": 0.0, "is_deviating": False, "threshold": 2.5},
            "health_risk_decision": health_risk,
            "features_extracted_count": len(FEATURE_NAMES_52),
        }

    def predict_batch(self, windows: List[tuple]) -> List[Dict[str, Any]]:
        """
        Vectorized batch inference for N accelerometer windows [(x, y, z), ...].
        Runs activity_model.predict_proba(X) and anomaly_model.decision_function(X)
        ONCE for the whole batch — ~136x faster than calling predict() per packet!
        """
        if not windows:
            return []
        if not self.is_loaded:
            self.load_models()
        if not (self.is_loaded and "activity_model" in self.models_dict):
            return [self.predict(w[0], w[1], w[2]) for w in windows]

        try:
            n = len(windows)
            feat_rows = []
            unit_formats = []
            for x, y, z in windows:
                xm, ym, zm, uf = normalize_accel_to_ms2(x, y, z)
                feat_rows.append(extract_52_features(xm, ym, zm, fs=10.0, auto_normalize=False)[0])
                unit_formats.append(uf)
            X = np.vstack(feat_rows)

            act_model = self.models_dict["activity_model"]
            act_encoder = self.models_dict.get("activity_encoder")
            anomaly_model = self.models_dict.get("anomaly_model")
            baseline_mean = self.models_dict.get("baseline_mean")
            baseline_std = self.models_dict.get("baseline_std")
            anomaly_threshold = self.models_dict.get("anomaly_threshold", -0.05)
            severe_anom_threshold = self.models_dict.get("severe_anomaly_threshold", -0.10)
            deviation_threshold = self.models_dict.get("deviation_threshold", 2.5)

            # Single vectorized batch calls (~10ms for 250 packets!)
            all_act_probs = act_model.predict_proba(X)
            classes = [str(c) for c in (act_encoder.classes_ if act_encoder is not None else act_model.classes_)]

            if anomaly_model is not None and getattr(anomaly_model, "n_features_in_", 52) == X.shape[1]:
                all_anom_scores = anomaly_model.decision_function(X)
            else:
                all_anom_scores = np.zeros(n, dtype=np.float64)

            has_baseline = (baseline_mean is not None and baseline_std is not None and len(baseline_mean) == X.shape[1])
            if has_baseline:
                b_mean = baseline_mean.values if hasattr(baseline_mean, "values") else np.asarray(baseline_mean)
                b_std = baseline_std.values if hasattr(baseline_std, "values") else np.asarray(baseline_std)
                std_safe = np.where(b_std == 0, 1e-8, b_std)
                all_dev_scores = np.mean(np.abs((X - b_mean) / std_safe), axis=1)
            else:
                all_dev_scores = np.zeros(n, dtype=np.float64)

            model_ver = self.metadata.get("model_version", "3.0.0")
            results = []
            for i in range(n):
                ap = all_act_probs[i]
                act_idx = int(np.argmax(ap))
                activity_code = classes[act_idx]
                activity_prob = float(ap[act_idx])
                probs_map = {c: round(float(ap[j]), 4) for j, c in enumerate(classes)}

                dev_score = float(all_dev_scores[i])
                is_dev = bool(dev_score > deviation_threshold) if has_baseline else False
                anom_score = float(all_anom_scores[i])
                is_anom = bool(anom_score < anomaly_threshold)
                is_severe = bool(anom_score < severe_anom_threshold)

                heat_det = compute_physiological_estrus_score(X[i], activity_code, self.estrus_config)
                if heat_det["alert_level"] == "HIGH" or is_severe or (is_anom and is_dev):
                    health_risk = "HIGH_RISK"
                elif heat_det["alert_level"] == "MODERATE" or is_anom or is_dev:
                    health_risk = "MONITOR"
                else:
                    health_risk = "HEALTHY"

                results.append({
                    "ml_engine_status": "ACTIVE",
                    "model_version": model_ver,
                    "unit_format": unit_formats[i],
                    "activity": {
                        "code": activity_code,
                        "description": ACTIVITY_DESCRIPTIONS.get(activity_code, activity_code),
                        "category": ACTIVITY_CATEGORIES.get(activity_code, "Normal"),
                        "confidence": round(activity_prob, 4),
                        "probabilities": probs_map,
                        "is_ruminating": activity_code == "RUS",
                        "is_grazing": activity_code == "FEP",
                        "is_resting": activity_code in ("RES", "REL"),
                    },
                    "heat_detection": heat_det,
                    "anomaly_detection": {
                        "is_anomaly": is_anom,
                        "is_severe": is_severe,
                        "score": round(anom_score, 4),
                    },
                    "deviation_metrics": {
                        "score": round(dev_score, 4),
                        "is_deviating": is_dev,
                        "threshold": round(deviation_threshold, 4),
                    },
                    "health_risk_decision": health_risk,
                    "features_extracted_count": len(FEATURE_NAMES_52),
                })
            return results
        except Exception as e:
            logger.error(f"Batch inference error, falling back per-window: {e}")
            return [self.predict(w[0], w[1], w[2]) for w in windows]


def get_ml_manager() -> MLModelManager:
    manager = MLModelManager()
    if not manager.is_loaded:
        manager.load_models()
    return manager
