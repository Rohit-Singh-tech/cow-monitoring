import numpy as np
import scipy.stats as stats
from typing import List, Tuple, Union

# LIS3DH ±2g left-justified 8-bit scale factor verified against combined_activity.csv
# (max value 19.53125 = 125 * 0.15625; step size = 0.15625 m/s^2 per LSB)
LIS3DH_INT8_TO_MS2 = 0.15625
GRAVITY_MS2 = 9.80665

# Exact ordered list of 52 orientation-invariant, window-length-normalized features
FEATURE_NAMES_52 = [
    # Magnitude AC stats (8)
    "Mag_std", "Mag_min_ac", "Mag_max_ac", "Mag_range", "Mag_q25_ac", "Mag_q75_ac", "Mag_skew", "Mag_kurtosis",
    # Dynamic acceleration magnitude stats (8)
    "Dyn_mean", "Dyn_std", "Dyn_p10", "Dyn_p50", "Dyn_p90", "Dyn_max", "Dyn_skew", "Dyn_kurtosis",
    # Gravity-aligned vertical dynamic stats (6)
    "Vert_std", "Vert_abs_mean", "Vert_abs_p90", "Vert_abs_max", "Vert_skew", "Vert_kurtosis",
    # Horizontal dynamic stats (5)
    "Horiz_mean", "Horiz_std", "Horiz_p90", "Horiz_max", "Horiz_to_Vert_ratio",
    # Vector jerk & magnitude diff stats (8)
    "Jerk_mean", "Jerk_std", "Jerk_p90", "Jerk_max", "Jerk_frac_gt_1_0", "Jerk_frac_gt_2_5", "MagDiff_mean", "MagDiff_max",
    # Normalized global energy & proper entropy (4)
    "Dyn_SMA", "Dyn_RMS", "Jerk_RMS", "Dyn_Entropy",
    # Spectral, periodicity & gait features (10)
    "Spec_DomFreq", "Spec_Centroid", "Spec_BandLow", "Spec_BandMid", "Spec_BandHigh",
    "Spec_Flatness", "Vert_ZCR", "AC_Peak", "AC_PeakLag_s", "PeaksPerSec",
    # Axis-order-invariant dynamic anisotropy (3)
    "AxisStd_Max", "AxisStd_MidRatio", "AxisStd_MinRatio",
]


def normalize_accel_to_ms2(
    x: Union[List[float], np.ndarray],
    y: Union[List[float], np.ndarray],
    z: Union[List[float], np.ndarray],
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, str]:
    """
    Auto-detect and convert raw accelerometer buffers from any device format into m/s^2:
      1. Unsigned 8-bit two's complement (0..255) from AWS CowNeck API -> signed int8 -> * 0.15625
      2. Signed 8-bit raw counts (-128..127) from BLE SPI Flash packets -> * 0.15625
      3. g-unit floats (|mag| ~ 0.3..2.5) -> * 9.80665
      4. Already in m/s^2 (|mag| ~ 4.0..25.0) -> unchanged
    Returns (x_ms2, y_ms2, z_ms2, detected_format).
    """
    xa = np.asarray(x, dtype=np.float64)
    ya = np.asarray(y, dtype=np.float64)
    za = np.asarray(z, dtype=np.float64)

    if xa.size == 0 or ya.size == 0 or za.size == 0:
        return np.array([], dtype=np.float64), np.array([], dtype=np.float64), np.array([], dtype=np.float64), "empty"

    # Align lengths safely
    n = min(xa.size, ya.size, za.size)
    xa, ya, za = xa[:n], ya[:n], za[:n]

    # Replace non-finite values
    xa = np.nan_to_num(xa, nan=0.0, posinf=0.0, neginf=0.0)
    ya = np.nan_to_num(ya, nan=0.0, posinf=0.0, neginf=0.0)
    za = np.nan_to_num(za, nan=0.0, posinf=0.0, neginf=0.0)

    all_vals = np.concatenate([xa, ya, za])
    vmin, vmax = float(np.min(all_vals)), float(np.max(all_vals))
    raw_mag = float(np.median(np.sqrt(xa**2 + ya**2 + za**2)))

    # Case 1: Unsigned 8-bit two's complement (e.g. AWS API sends 0..255)
    # Check both range [0, 255] and magnitude well above physical m/s^2 (> 25)
    if vmin >= 0.0 and vmax <= 255.0 and (vmax > 127.0 or raw_mag > 25.0):
        # Decode unsigned byte -> signed int8 (-128..127)
        xs = np.where(xa > 127.0, xa - 256.0, xa)
        ys = np.where(ya > 127.0, ya - 256.0, ya)
        zs = np.where(za > 127.0, za - 256.0, za)
        decoded_mag = float(np.median(np.sqrt(xs**2 + ys**2 + zs**2)))
        if 20.0 <= decoded_mag <= 160.0:
            return xs * LIS3DH_INT8_TO_MS2, ys * LIS3DH_INT8_TO_MS2, zs * LIS3DH_INT8_TO_MS2, "uint8_twos_complement"
        # Fallback if uint8 was centered at 128
        return (xa - 128.0) * LIS3DH_INT8_TO_MS2, (ya - 128.0) * LIS3DH_INT8_TO_MS2, (za - 128.0) * LIS3DH_INT8_TO_MS2, "uint8_offset128"

    # Case 2: Signed 8-bit raw counts (-128..127) from BLE packets
    if vmin >= -128.0 and vmax <= 127.0 and raw_mag > 25.0:
        return xa * LIS3DH_INT8_TO_MS2, ya * LIS3DH_INT8_TO_MS2, za * LIS3DH_INT8_TO_MS2, "int8_counts"

    # Case 3: g-units (1g ~ 1.0)
    if 0.25 <= raw_mag <= 2.5:
        return xa * GRAVITY_MS2, ya * GRAVITY_MS2, za * GRAVITY_MS2, "g_units"

    # Case 4: Already in m/s^2 (or zero/quiet buffer)
    return xa, ya, za, "ms2"


def extract_52_features(
    x: Union[List[float], np.ndarray],
    y: Union[List[float], np.ndarray],
    z: Union[List[float], np.ndarray],
    fs: float = 10.0,
    auto_normalize: bool = True,
) -> np.ndarray:
    """
    Extracts 52 orientation-invariant, window-length-normalized physical features
    from tri-axial 10 Hz accelerometer data. Works accurately for 80-sample (8s)
    packets as well as arbitrary window lengths >= 8 samples.

    Returns shape (1, 52) float64 array.
    """
    if auto_normalize:
        xa, ya, za, _ = normalize_accel_to_ms2(x, y, z)
    else:
        xa = np.asarray(x, dtype=np.float64)
        ya = np.asarray(y, dtype=np.float64)
        za = np.asarray(z, dtype=np.float64)
        n = min(xa.size, ya.size, za.size)
        xa, ya, za = xa[:n], ya[:n], za[:n]

    n = xa.size
    if n < 8:
        return np.zeros((1, 52), dtype=np.float64)

    mag = np.sqrt(xa**2 + ya**2 + za**2)

    # Dynamic (AC) acceleration with window gravity vector removed
    gx, gy, gz = float(np.mean(xa)), float(np.mean(ya)), float(np.mean(za))
    gm = float(np.sqrt(gx**2 + gy**2 + gz**2)) + 1e-8
    dx_g = xa - gx
    dy_g = ya - gy
    dz_g = za - gz
    dyn_mag = np.sqrt(dx_g**2 + dy_g**2 + dz_g**2)

    # Gravity-aligned vertical & horizontal projections (collar-orientation invariant!)
    ux, uy, uz = gx / gm, gy / gm, gz / gm
    vert_dyn = dx_g * ux + dy_g * uy + dz_g * uz
    horiz_dyn = np.sqrt(np.maximum(0.0, dyn_mag**2 - vert_dyn**2))

    # Instantaneous vector jerk (rate of acceleration change per 0.1s sample)
    jx = np.diff(xa)
    jy = np.diff(ya)
    jz = np.diff(za)
    jerk_vec = np.sqrt(jx**2 + jy**2 + jz**2)
    mag_diff = np.abs(np.diff(mag))

    # Light smoothing (0.3s moving average) for peak & zero-crossing extraction
    kernel = np.ones(3, dtype=np.float64) / 3.0
    dyn_smooth = np.convolve(dyn_mag, kernel, mode="same")
    vert_smooth = np.convolve(vert_dyn, kernel, mode="same")

    # Autocorrelation periodicity (chewing rhythm / walking stride)
    sig_ac = dyn_mag - np.mean(dyn_mag)
    denom = float(np.dot(sig_ac, sig_ac)) + 1e-10
    ac = np.correlate(sig_ac, sig_ac, mode="full")[n - 1:] / denom
    max_lag = min(25, n - 1)
    ac_band = ac[3:max_lag + 1] if max_lag >= 3 else np.array([0.0])
    ac_peak = float(np.max(ac_band))
    ac_peak_lag = float(np.argmax(ac_band) + 3) / fs

    # Motion peaks per second
    thresh_p = float(np.mean(dyn_smooth) + 0.5 * np.std(dyn_smooth))
    peaks_per_sec = float(np.sum(np.diff((dyn_smooth > thresh_p).astype(int)) == 1)) / (n / fs)

    mag_ac = mag - np.mean(mag)
    s_mag = float(np.std(mag))
    s_dyn = float(np.std(dyn_mag))
    s_vert = float(np.std(vert_dyn))
    s_horiz = float(np.std(horiz_dyn))

    def safe_skew(arr: np.ndarray, s: float) -> float:
        if s <= 1e-6:
            return 0.0
        v = float(stats.skew(arr))
        return 0.0 if not np.isfinite(v) else v

    def safe_kurt(arr: np.ndarray, s: float) -> float:
        if s <= 1e-6:
            return 0.0
        v = float(stats.kurtosis(arr))
        return 0.0 if not np.isfinite(v) else v

    f_mag = [
        s_mag,
        float(np.min(mag_ac)),
        float(np.max(mag_ac)),
        float(np.max(mag) - np.min(mag)),
        float(np.percentile(mag_ac, 25)),
        float(np.percentile(mag_ac, 75)),
        safe_skew(mag, s_mag),
        safe_kurt(mag, s_mag),
    ]
    f_dyn = [
        float(np.mean(dyn_mag)),
        s_dyn,
        float(np.percentile(dyn_mag, 10)),
        float(np.percentile(dyn_mag, 50)),
        float(np.percentile(dyn_mag, 90)),
        float(np.max(dyn_mag)),
        safe_skew(dyn_mag, s_dyn),
        safe_kurt(dyn_mag, s_dyn),
    ]
    f_vert = [
        s_vert,
        float(np.mean(np.abs(vert_dyn))),
        float(np.percentile(np.abs(vert_dyn), 90)),
        float(np.max(np.abs(vert_dyn))),
        safe_skew(vert_dyn, s_vert),
        safe_kurt(vert_dyn, s_vert),
    ]
    f_horiz = [
        float(np.mean(horiz_dyn)),
        s_horiz,
        float(np.percentile(horiz_dyn, 90)),
        float(np.max(horiz_dyn)),
        float(np.mean(horiz_dyn) / (np.mean(np.abs(vert_dyn)) + 1e-4)),
    ]
    f_jerk = [
        float(np.mean(jerk_vec)),
        float(np.std(jerk_vec)),
        float(np.percentile(jerk_vec, 90)),
        float(np.max(jerk_vec)),
        float(np.mean(jerk_vec > 1.0)),
        float(np.mean(jerk_vec > 2.5)),
        float(np.mean(mag_diff)),
        float(np.max(mag_diff)),
    ]

    # Normalized energy metrics (window-length independent!)
    dyn_sma = float(np.mean(np.abs(dx_g) + np.abs(dy_g) + np.abs(dz_g)))
    dyn_rms = float(np.sqrt(np.mean(dyn_mag**2)))
    jerk_rms = float(np.sqrt(np.mean(jerk_vec**2)))

    # Proper discrete Shannon entropy (probabilities sum to 1.0, never negative!)
    counts, _ = np.histogram(dyn_mag, bins=10)
    total_counts = float(np.sum(counts))
    if total_counts > 0:
        probs = counts[counts > 0] / total_counts
        entropy = float(-np.sum(probs * np.log2(probs)))
    else:
        entropy = 0.0
    f_glob = [dyn_sma, dyn_rms, jerk_rms, entropy]

    # Spectral features
    fft_vals = np.abs(np.fft.rfft(sig_ac))[1:]
    fft_pow = fft_vals**2
    freqs = np.fft.rfftfreq(n, d=1.0 / fs)[1:]
    total_pow = float(np.sum(fft_pow)) + 1e-10
    dom_freq = float(freqs[np.argmax(fft_pow)]) if fft_pow.size > 0 else 0.0
    spec_centroid = float(np.sum(freqs * fft_pow) / total_pow) if fft_pow.size > 0 else 0.0
    b_low = float(np.sum(fft_pow[(freqs >= 0.125) & (freqs < 0.625)]) / total_pow)
    b_mid = float(np.sum(fft_pow[(freqs >= 0.625) & (freqs < 1.5)]) / total_pow)
    b_high = float(np.sum(fft_pow[freqs >= 1.5]) / total_pow)
    spec_flat = float(np.exp(np.mean(np.log(fft_pow + 1e-12))) / (np.mean(fft_pow) + 1e-12)) if fft_pow.size > 0 else 0.0
    zcr_v = float(np.mean(np.diff(np.sign(vert_smooth)) != 0))
    f_spec = [dom_freq, spec_centroid, b_low, b_mid, b_high, spec_flat, zcr_v, ac_peak, ac_peak_lag, peaks_per_sec]

    # Axis-order-invariant dynamic anisotropy
    axis_stds = np.sort([float(np.std(dx_g)), float(np.std(dy_g)), float(np.std(dz_g))])
    f_aniso = [
        float(axis_stds[2]),
        float(axis_stds[1] / (axis_stds[2] + 1e-4)),
        float(axis_stds[0] / (axis_stds[2] + 1e-4)),
    ]

    feats = f_mag + f_dyn + f_vert + f_horiz + f_jerk + f_glob + f_spec + f_aniso
    arr = np.array([feats], dtype=np.float64)
    return np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)


def extract_67_features(x, y, z):
    """Backward-compatible alias redirecting callers to the v3 52-feature extractor."""
    return extract_52_features(x, y, z, fs=10.0, auto_normalize=True)


def extract_78_features(*args, **kwargs):
    """Kept for backward compatibility."""
    if len(args) >= 3:
        return extract_52_features(args[0], args[1], args[2], fs=10.0, auto_normalize=True)
    return np.zeros((1, 52), dtype=np.float64)
