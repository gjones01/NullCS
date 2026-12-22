from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from src.utils.project_paths import MODELS_ROOT
from src.utils.feature_contract import (
    LONG_RANGE_REASON, artifact_digest, has_long_range_evidence, model_feature_settings,
)
from src.utils.model_registry import default_model_stem


MODELS_DIR = MODELS_ROOT
CALIBRATOR_PATH = MODELS_DIR / f"{default_model_stem()}_calibration.pkl"
CALIBRATION_SUMMARY_PATH = MODELS_DIR / f"{default_model_stem()}_calibration_summary.json"

FORBIDDEN_FEATURE_COLS = {
    "label",
    "demo_id",
    "attacker_steamid",
    "cheater_steamid",
    "is_cdemo",
    "is_cheater_demo",
    "is_target_player",
    "demo_label_any_cheater",
}


def clamp01(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def compute_confidence(
    n_kills_with_rt: float,
    rt_n: float,
    rounds_played: float,
    w1: float = 0.45,
    w2: float = 0.35,
    w3: float = 0.20,
) -> float:
    nk = max(0.0, float(n_kills_with_rt if pd.notna(n_kills_with_rt) else 0.0))
    rn = max(0.0, float(rt_n if pd.notna(rt_n) else 0.0))
    rp = max(0.0, float(rounds_played if pd.notna(rounds_played) else 0.0))
    score = (
        w1 * (math.log1p(nk) / math.log1p(30.0))
        + w2 * (math.log1p(rn) / math.log1p(30.0))
        + w3 * (math.log1p(rp) / math.log1p(24.0))
    )
    return clamp01(score)


def compute_confidence_series(df: pd.DataFrame) -> pd.Series:
    return pd.Series(
        [
            compute_confidence(nk, rn, rp)
            for nk, rn, rp in zip(
                df.get("n_kills_with_rt", pd.Series([0] * len(df))),
                df.get("rt_n", pd.Series([0] * len(df))),
                df.get("rounds_played", pd.Series([0] * len(df))),
            )
        ],
        index=df.index,
        dtype=float,
    )


def apply_rt_low_evidence_downweight(risk: pd.Series, rt_n: pd.Series, min_rt: int = 8, factor: float = 0.85) -> pd.Series:
    out = risk.astype(float).copy()
    low = rt_n.fillna(0).astype(float) < float(min_rt)
    out.loc[low] = out.loc[low] * float(factor)
    return out


def risk_band(
    r: float,
    rt_n: float | None = None,
    n_kills_with_rt: float | None = None,
    confidence: float | None = None,
) -> str:
    x = float(r)
    rt = float(rt_n) if rt_n is not None and pd.notna(rt_n) else 0.0
    nk = float(n_kills_with_rt) if n_kills_with_rt is not None and pd.notna(n_kills_with_rt) else 0.0
    conf = float(confidence) if confidence is not None and pd.notna(confidence) else 0.0

    low_evidence = rt < 8.0 or nk < 5.0
    if x < 0.20:
        return "low"
    if x >= 0.55 and conf >= 0.55 and not low_evidence:
        return "high_priority"
    return "review"


def risk_band_series(
    risk: pd.Series,
    rt_n: pd.Series | None = None,
    n_kills_with_rt: pd.Series | None = None,
    confidence: pd.Series | None = None,
) -> pd.Series:
    rt_series = rt_n if rt_n is not None else pd.Series([np.nan] * len(risk), index=risk.index)
    nk_series = n_kills_with_rt if n_kills_with_rt is not None else pd.Series([np.nan] * len(risk), index=risk.index)
    conf_series = confidence if confidence is not None else pd.Series([np.nan] * len(risk), index=risk.index)
    return pd.Series(
        [risk_band(r, rt, nk, conf) for r, rt, nk, conf in zip(risk.astype(float), rt_series, nk_series, conf_series)],
        index=risk.index,
        dtype="object",
    )


def top_signal_titles(row: pd.Series, top_k: int = 3) -> list[dict]:
    # Positive means "more suspicious", and rt_median_pct is inverted.
    candidates: list[tuple[str, float]] = []
    for key, title, invert in [
        ("prefire_pct", "High prefire percentile", False),
        ("thrusmoke_pct", "High through-smoke percentile", False),
        ("hs_pct", "High headshot percentile", False),
        ("long_fast_rt_pct", LONG_RANGE_REASON, False),
        ("rt_median_pct", "Low RT-median percentile", True),
    ]:
        if key == "long_fast_rt_pct" and not has_long_range_evidence(row):
            continue
        v = row.get(key, np.nan)
        if pd.isna(v):
            continue
        val = float(v)
        suspicious = (1.0 - val) if invert else val
        if key == "long_fast_rt_pct" and suspicious <= 0.5:
            continue  # sole observation or a tie at the midpoint
        candidates.append((title, suspicious))
    candidates.sort(key=lambda x: x[1], reverse=True)
    out = []
    for title, sev in candidates[:top_k]:
        out.append({"title": title, "severity": _severity_from_score(sev)})
    return out


def _severity_from_score(s: float) -> str:
    if s >= 0.90:
        return "high"
    if s >= 0.75:
        return "medium"
    return "low"


def load_calibrator(path: Path = CALIBRATOR_PATH, model_path: Path | None = None):
    if model_path is not None:
        sibling = Path(model_path).with_name(f"{Path(model_path).stem}_calibration.pkl")
        if sibling.exists():
            path = sibling
        else:
            return None
    if not path.exists():
        return None
    if model_path is not None and model_feature_settings(Path(model_path))[0] >= 2:
        summary_path = path.with_name(f"{Path(model_path).stem}_calibration_summary.json")
        summary = json.loads(summary_path.read_text(encoding="utf8")) if summary_path.exists() else {}
        if (summary.get("model_sha256") != artifact_digest(Path(model_path)) or
                summary.get("calibration_sha256") != artifact_digest(path)):
            raise ValueError("Calibration does not match this model. Recalibrate from its nested predictions.")
    from joblib import load

    return load(path)


def maybe_calibrate(raw: pd.Series, calibrator) -> pd.Series:
    if calibrator is None:
        return raw.astype(float)
    arr = np.asarray(raw.fillna(0.0), dtype=float)
    # Backward/forward compatibility:
    # - direct sklearn calibrator with .predict(arr)
    # - payload dict {"method": "...", "model": ...}
    if isinstance(calibrator, dict):
        model = calibrator.get("model")
        method = str(calibrator.get("method", "")).lower()
        if method == "sigmoid" and hasattr(model, "predict_proba"):
            cal = model.predict_proba(arr.reshape(-1, 1))[:, 1]
        elif hasattr(model, "predict"):
            cal = model.predict(arr)
        else:
            cal = arr
    else:
        cal = calibrator.predict(arr)
    return pd.Series(np.clip(cal, 0.0, 1.0), index=raw.index, dtype=float)


def ensure_no_forbidden_features(feature_cols: list[str], where: str) -> None:
    bad = sorted(set(feature_cols) & FORBIDDEN_FEATURE_COLS)
    for c in feature_cols:
        lc = str(c).lower()
        if (
            "steamid" in lc
            or lc == "demo_id"
            or lc == "label"
            or "cheater_map" in lc
            or ("cheater" in lc and "rate" not in lc and "pct" not in lc and "score" not in lc)
        ):
            if c not in bad:
                bad.append(c)
    bad = sorted(set(bad))
    if bad:
        raise ValueError(
            f"Leakage guardrail: forbidden feature columns detected in {where}: {bad}. "
            "Remove identity/label-derived columns before scoring."
        )
