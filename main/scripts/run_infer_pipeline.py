from __future__ import annotations

import argparse
import importlib.util
import hashlib
import json
import shutil
import sys
from pathlib import Path
import os
from importlib import metadata

import numpy as np
import pandas as pd
from xgboost import XGBClassifier

# Ensure "main/" is importable.
MAIN_ROOT = Path(__file__).resolve().parents[1]
# Keep environment site-packages, including release venvs located under main/.
# The explicit src bootstrap below handles source-package selection.
if str(MAIN_ROOT) in sys.path:
    sys.path.remove(str(MAIN_ROOT))
sys.path.insert(0, str(MAIN_ROOT))
for mod_name in list(sys.modules):
    if mod_name == "src" or mod_name.startswith("src."):
        sys.modules.pop(mod_name, None)
src_init = MAIN_ROOT / "src" / "__init__.py"
src_spec = importlib.util.spec_from_file_location("src", src_init, submodule_search_locations=[str(MAIN_ROOT / "src")])
if src_spec is None or src_spec.loader is None:
    raise RuntimeError(f"Could not bootstrap local src package from {src_init}")
src_module = importlib.util.module_from_spec(src_spec)
sys.modules["src"] = src_module
src_spec.loader.exec_module(src_module)

from src.features import build_cs2cd_engagement_features as cs2cd_build_mod
from src.features import aggregate_player_features as agg_mod
from src.adapters.demoparser2_local import load_demo as load_demoparser2_demo
from src.utils.scoring import (
    ensure_no_forbidden_features,
    compute_confidence_series,
    apply_rt_low_evidence_downweight,
    load_calibrator,
    maybe_calibrate,
    risk_band_series,
    top_signal_titles,
)
from src.utils.model_registry import resolve_model_artifacts
from src.utils.feature_contract import (
    LONG_RANGE_METRES, FEATURE_CONTRACT_VERSION, artifact_digest, eligible_players, encounter_version,
    has_long_range_evidence, inference_eligibility, model_feature_settings,
)
from src.utils.project_paths import RAW_UPLOADS_ROOT
from src.models.encounter_nn import (
    INLINE_DEMO_ID_PREFIXES,
    demo_id_loader_supported,
    encounter_infer_player_feature_path,
    encounter_model_artifacts,
    load_trained_encounter_model,
    score_encounter_frame,
    aggregate_encounter_scores,
)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Inference-only pipeline for one demo.")
    ap.add_argument("--dem_path", required=True, help="Path to input .dem file")
    ap.add_argument(
        "--demo_id",
        required=True,
        help=(
            "Demo ID. The temporal (encounter-NN) loader resolves only these prefixes directly: "
            f"{', '.join(INLINE_DEMO_ID_PREFIXES)} - e.g. TEST_YYYYMMDD_HHMMSS_abcd1234, the desktop "
            "app upload convention. Any other id is accepted only when "
            "processed/demos/<demo_id>/meta.json points at an existing source demo, otherwise the "
            "run is rejected before parsing."
        ),
    )
    ap.add_argument(
        "--out_dir",
        required=True,
        help="Processed root output directory, e.g. C:\\ClarityCS\\main\\data\\processed",
    )
    ap.add_argument(
        "--model-artifact",
        default=None,
        help="Optional model artifact filename/path. Defaults to the configured model or the pinned CS2CD model.",
    )
    return ap.parse_args()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _feature_vector_hash(row: pd.Series, feature_cols: list[str]) -> str:
    vals = []
    for c in feature_cols:
        v = row.get(c, np.nan)
        if pd.isna(v):
            vals.append(None)
        else:
            vals.append(float(v))
    payload = json.dumps(vals, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _write_table(df, path: Path) -> None:
    if hasattr(df, "write_parquet"):
        df.write_parquet(path)
        return
    if hasattr(df, "to_parquet"):
        df.to_parquet(path, index=False)
        return
    raise TypeError(f"Unsupported table type for parquet write: {type(df).__name__}")


def _high_tag_flags(row: pd.Series) -> dict[str, bool]:
    out = {}
    for c in ["prefire_pct", "thrusmoke_pct", "hs_pct", "long_fast_rt_pct"]:
        v = row.get(c, np.nan)
        supported = c != "long_fast_rt_pct" or has_long_range_evidence(row)
        out[c] = bool(supported and pd.notna(v) and float(v) >= 0.90)
    return out


def _ensure_demo_copy(src_dem: Path, demo_id: str, raw_uploads_root: Path) -> Path:
    if src_dem.suffix.lower() != ".dem":
        raise ValueError(f"Input must be a .dem file: {src_dem}")
    if not src_dem.exists():
        raise FileNotFoundError(f"Demo file not found: {src_dem}")

    dst_dir = raw_uploads_root / demo_id
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_dem = dst_dir / f"{demo_id}.dem"
    if src_dem.resolve() != dst_dem.resolve():
        shutil.copy2(src_dem, dst_dem)
    return dst_dem


def _build_player_features_for_demo(
    engagement_path: Path,
    demo_id: str,
    encounter_path: Path | None = None,
    *, shrinkage_references: dict[str, float] | None = None,
    long_range_metres: float = LONG_RANGE_METRES,
    feature_version: int = FEATURE_CONTRACT_VERSION,
) -> pd.DataFrame:
    df = pd.read_parquet(engagement_path)
    if df.empty:
        raise RuntimeError(f"Engagement features are empty for demo: {demo_id}")

    if "attacker_steamid" not in df.columns:
        raise ValueError(f"Missing attacker_steamid in engagement features: {engagement_path}")

    df = df.copy()
    df["demo_id"] = demo_id
    df["label"] = -1  # placeholder for inference-only rows
    df["attacker_steamid"] = df["attacker_steamid"].astype(str).str.strip()
    if "attacker_name" not in df.columns:
        df["attacker_name"] = ""

    encounter_df = pd.DataFrame()
    if encounter_path is not None and encounter_path.exists():
        encounter_df = pd.read_parquet(encounter_path)
        if not encounter_df.empty:
            encounter_df = encounter_df.copy()
            encounter_df["demo_id"] = demo_id
            encounter_df["label"] = -1
            encounter_df["attacker_steamid"] = encounter_df["attacker_steamid"].astype(str).str.strip()
            if "attacker_name" not in encounter_df.columns:
                encounter_df["attacker_name"] = ""

    agg = agg_mod.aggregate_kill_and_encounter_frames(
        df, encounter_df, shrinkage_references=shrinkage_references, long_range_metres=long_range_metres,
        feature_version=feature_version,
    )
    agg = eligible_players(agg)
    audit = inference_eligibility(df, agg)
    eligibility_path = engagement_path.with_name("eligibility.json")
    eligibility_path.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    if audit["dropped_players"]:
        print(f"[INFO] eligibility: {json.dumps(audit)}")
    if agg.empty:
        raise RuntimeError(f"No eligible players (need 8 distinct attackers and 5 kills with timing per ranked player) for demo: {demo_id}")
    return agg


def _merge_encounter_features_for_demo(player_df: pd.DataFrame, encounter_path: Path) -> pd.DataFrame:
    if not encounter_path.exists():
        return player_df

    encounters = pd.read_parquet(encounter_path)
    if encounters.empty:
        return player_df

    encounters = encounters.copy()
    for col, default in [
        ("demo_id", player_df["demo_id"].iloc[0] if not player_df.empty else ""),
        ("map_name", ""),
        ("attacker_steamid", ""),
        ("attacker_name", ""),
        ("label", -1),
        ("start_tick", np.nan),
        ("exposure_duration", np.nan),
        ("visible_ratio", np.nan),
        ("time_to_first_shot", np.nan),
        ("time_to_first_damage", np.nan),
        ("aim_error_at_first_visible", np.nan),
        ("aim_error_min", np.nan),
        ("aim_acquire_time", np.nan),
        ("aim_dwell_ticks", np.nan),
        ("shot_before_aim_acquire", False),
        ("shot_count", np.nan),
        ("shot_rate_per_128", np.nan),
        ("mean_shot_gap", np.nan),
        ("damage_count", np.nan),
        ("damage_total", np.nan),
        ("ended_in_damage", False),
        ("angular_velocity_mean", np.nan),
        ("angular_jerk_mean", np.nan),
        ("los_angular_velocity_mean", np.nan),
        ("los_angular_jerk_mean", np.nan),
        ("distance_mean", np.nan),
        ("closing_speed_mean", np.nan),
        ("attacker_speed_mean", np.nan),
        ("victim_speed_mean", np.nan),
        ("relative_speed_mean", np.nan),
        ("ended_in_kill_within_y", False),
    ]:
        if col not in encounters.columns:
            encounters[col] = default
    encounters["label"] = -1

    encounters["attacker_steamid"] = encounters["attacker_steamid"].astype(str).str.strip()
    # Do not key on attacker_name for inference merges. Name encoding / normalization can differ
    # between kill and encounter paths even when the SteamID is the same.
    key_cols = ["demo_id", "map_name", "attacker_steamid", "label"]
    enc_rows = [agg_mod.build_encounter_row(g) for _, g in encounters.groupby(key_cols, sort=False)]
    enc_agg = pd.DataFrame(enc_rows)
    if enc_agg.empty:
        return player_df
    if "attacker_name" in enc_agg.columns:
        enc_agg = enc_agg.drop(columns=["attacker_name"])
    return player_df.merge(enc_agg, on=key_cols, how="left")


def _merge_encounter_nn_features_for_demo(
    player_df: pd.DataFrame,
    encounter_df: pd.DataFrame,
    processed_root: Path,
    train_mode: str,
    *, semantics: str | None = None,
    indexes=None,
) -> pd.DataFrame:
    artifacts = encounter_model_artifacts(processed_root / "models", train_mode)
    if not artifacts["model"].exists() or not artifacts["manifest"].exists():
        return player_df
    if encounter_df.empty:
        return player_df
    manifest = json.loads(artifacts["manifest"].read_text(encoding="utf-8"))
    if manifest.get("encounter_version", 1) != encounter_version(encounter_df):
        raise ValueError("Encounter windows do not match the trained NN version")
    try:
        if manifest.get("max_demos") not in (None, ""):
            print("[WARN] encounter NN artifact came from a capped smoke run; skipping stack features in inference")
            return player_df
        model, preproc, feature_cols, device_name = load_trained_encounter_model(
            artifacts["model"], artifacts["preproc"], artifacts["features"]
        )
        scored = score_encounter_frame(encounter_df, model, preproc, feature_cols, device=device_name, indexes=indexes)
        player_scores = aggregate_encounter_scores(scored, semantics=semantics)
        if player_scores.empty:
            return player_df
        out_path = encounter_infer_player_feature_path(processed_root, str(player_df["demo_id"].iloc[0]))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        player_scores.to_parquet(out_path, index=False)
        merged = player_df.merge(player_scores, on=["demo_id", "attacker_steamid"], how="left")
        print(f"[OK] wrote {out_path}")
        return merged
    except Exception as exc:
        if semantics == "aligned-v2":
            raise RuntimeError("Corrected encounter model scoring failed") from exc
        print(f"[WARN] encounter NN scoring skipped: {exc}")
        return player_df


def _validated_v2_inputs(model_path: Path, features_path: Path, models_dir: Path, mode: str) -> dict:
    """Validate the training-time references and serving stack before parsing."""
    training = json.loads(model_path.with_name(model_path.stem + "_training_manifest.json").read_text(encoding="utf8"))
    if (artifact_digest(model_path) != training.get("model_sha256")
            or artifact_digest(features_path) != training.get("feature_list_sha256")):
        raise ValueError("Model or feature list does not match its training manifest")
    summary = training["aggregate_summary"]
    refs = summary.get("shrinkage_references") or {}
    if (set(refs) != set(agg_mod.SHRINKAGE_COLUMNS)
            or not all(np.isfinite(float(v)) for v in refs.values())):
        raise ValueError("Missing or invalid training shrinkage references")
    if any(c.strip().startswith("enn_") for c in features_path.read_text(encoding="utf8").splitlines()):
        files = encounter_model_artifacts(models_dir, mode)
        if artifact_digest(files["manifest"]) != summary.get("encounter_manifest_sha256"):
            raise ValueError("Encounter NN manifest does not match XGBoost training")
        manifest = json.loads(files["manifest"].read_text(encoding="utf8"))
        if manifest.get("encounter_version") != FEATURE_CONTRACT_VERSION:
            raise ValueError("Encounter NN window version mismatch")
        for key in ("model", "features", "preproc"):
            if artifact_digest(files[key]) != manifest.get("artifacts_sha256", {}).get(key):
                raise ValueError(f"Encounter NN {key} does not match the training manifest")
    return refs


def _selected_train_mode(models_dir: Path, model_artifact: str | None) -> tuple[Path, Path, str]:
    requested_model = model_artifact or os.environ.get("NULLCS_MODEL_ARTIFACT") or os.environ.get("CLARITY_MODEL_ARTIFACT")
    model_path, feats_path = resolve_model_artifacts(models_dir, requested_model)
    manifest_path = model_path.with_name(f"{model_path.stem}_training_manifest.json")
    train_mode = "merged"
    if manifest_path.exists():
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            train_mode = str(payload.get("train_data_mode", train_mode)).strip().lower() or train_mode
        except Exception:
            pass
    return model_path, feats_path, train_mode


def _build_demo_feature_frames_demoparser2(
    demo_file: Path, demo_id: str, *, legacy_encounters: bool = False
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, object], dict, tuple]:
    print("[NULLCS_STAGE] parsing", flush=True)
    match = load_demoparser2_demo(demo_file, demo_id=demo_id, include_damage_amounts=not legacy_encounters)
    print("[NULLCS_STAGE] feature_processing", flush=True)
    prepared = cs2cd_build_mod.prepare_match_indexes(match)
    kill_df, encounter_df = cs2cd_build_mod.build_match_outputs(match, prepared=prepared, legacy_encounters=legacy_encounters)
    provenance = dict(getattr(match, "parser_provenance", None) or {})
    from src.utils.player_coverage import collect_coverage
    from src.features.aggregate_player_features import MIN_KILLS
    coverage = collect_coverage(match, kill_df, encounter_df, MIN_KILLS)
    return kill_df, encounter_df, provenance, coverage, prepared[1]


def _validate_demo_id(demo_id: str) -> None:
    """Fail fast on a --demo_id the temporal (encounter-NN) loader cannot resolve.

    Fixes the late failure mode where parsing and feature-building completed first and
    only encounter scoring raised "Unsupported demo source for temporal model", after a
    full demo parse. The accepted set mirrors src/models/encounter_nn.py.
    """
    if demo_id_loader_supported(demo_id):
        return
    raise ValueError(
        f"Unsupported --demo_id '{demo_id}': the temporal (encounter-NN) loader resolves only "
        f"{', '.join(INLINE_DEMO_ID_PREFIXES)} directly (e.g. TEST_YYYYMMDD_HHMMSS_abcd1234), "
        "or an id whose processed/demos/<demo_id>/meta.json points at an existing source demo. "
        "Refusing to run: parsing would succeed and then fail late in encounter scoring."
    )


def _package_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _series_max(df: pd.DataFrame, col: str) -> float:
    if col not in df.columns:
        return 0.0
    s = pd.to_numeric(df[col], errors="coerce")
    if s.dropna().empty:
        return 0.0
    return float(s.max(skipna=True))


def _validate_inference_feature_frame(player_df: pd.DataFrame, feature_cols: list[str]) -> dict[str, object]:
    if player_df.empty:
        raise RuntimeError("No player feature rows were produced; refusing to score an empty demo")

    original_cols = set(player_df.columns)
    missing_feature_cols = sorted(c for c in feature_cols if c not in original_cols)
    missing_ratio = len(missing_feature_cols) / max(1, len(feature_cols))

    support_cols = ["n_kills", "n_kills_with_rt", "rt_n", "rounds_played", "n_players"]
    missing_support = [c for c in support_cols if c not in original_cols]
    if missing_support:
        raise RuntimeError(f"Missing required inference support columns {missing_support}; parser/aggregation output is incomplete")

    if _series_max(player_df, "n_kills") <= 0 or _series_max(player_df, "rt_n") <= 0:
        raise RuntimeError("Parsed demo has no usable kill/reaction-time evidence; refusing to score")

    expects_encounter = any(c == "enc_n" or c.startswith("enc_") for c in feature_cols)
    if expects_encounter and ("enc_n" not in original_cols or _series_max(player_df, "enc_n") <= 0):
        raise RuntimeError(
            "Model expects encounter features, but no encounter rows were aggregated. "
            "This usually means parser output changed or visibility/aim feature extraction failed."
        )

    expects_encounter_nn = any(c.startswith("enn_") for c in feature_cols)
    if expects_encounter_nn:
        present_enn = [c for c in feature_cols if c.startswith("enn_") and c in original_cols]
        has_enn_signal = bool(present_enn) and any(_series_max(player_df, c) > 0 for c in present_enn)
        if not has_enn_signal:
            raise RuntimeError(
                "Model expects encounter neural-network features, but none were produced. "
                "Refusing to zero-fill stacked model signals."
            )

    if missing_ratio > 0.15:
        raise RuntimeError(
            f"Feature frame is missing {len(missing_feature_cols)}/{len(feature_cols)} model columns "
            f"({missing_ratio:.1%}); refusing to score with likely schema drift"
        )

    numeric = player_df[[c for c in feature_cols if c in player_df.columns]].apply(pd.to_numeric, errors="coerce")
    total_values = max(1, int(numeric.shape[0] * numeric.shape[1]))
    nan_ratio = float(numeric.isna().sum().sum() / total_values) if total_values else 0.0
    if nan_ratio > 0.80:
        raise RuntimeError(f"Model feature matrix is {nan_ratio:.1%} NaN before imputation; refusing to score")

    return {
        "feature_count": len(feature_cols),
        "missing_feature_count": len(missing_feature_cols),
        "missing_feature_ratio": missing_ratio,
        "missing_feature_sample": missing_feature_cols[:25],
        "pre_imputation_nan_ratio": nan_ratio,
        "expects_encounter_features": expects_encounter,
        "max_enc_n": _series_max(player_df, "enc_n"),
        "expects_encounter_nn_features": expects_encounter_nn,
        "max_rt_n": _series_max(player_df, "rt_n"),
        "max_n_kills": _series_max(player_df, "n_kills"),
        "demoparser2_version": _package_version("demoparser2"),
        "xgboost_version": _package_version("xgboost"),
        "pandas_version": _package_version("pandas"),
    }


def _infer_scores(
    player_df: pd.DataFrame,
    processed_root: Path,
    model_artifact: str | None = None,
) -> tuple[pd.DataFrame, dict[str, object]]:
    models_dir = processed_root / "models"
    reports_dir = processed_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)

    model_path, feats_path, _ = _selected_train_mode(models_dir, model_artifact)
    model_hash = _sha256_file(model_path)
    feats_hash = _sha256_file(feats_path)

    feature_cols = [x for x in feats_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    ensure_no_forbidden_features(feature_cols, str(feats_path))
    feature_diagnostics = _validate_inference_feature_frame(player_df, feature_cols)
    for c in feature_cols:
        if c not in player_df.columns:
            player_df[c] = np.nan

    X = player_df[feature_cols].fillna(0.0).astype(float)
    model = XGBClassifier()
    model.load_model(str(model_path))
    scores = model.predict_proba(X)[:, 1]

    out = player_df.copy()
    out["model_artifact_path"] = str(model_path)
    out["model_artifact_sha256"] = model_hash
    out["feature_list_path"] = str(feats_path)
    out["feature_list_sha256"] = feats_hash
    out["feature_list_version"] = feats_hash[:12]
    out["proba_cheater_infer"] = scores
    out["confidence"] = compute_confidence_series(out)
    calibrator = load_calibrator(model_path=model_path)
    out["proba_calibrated"] = np.nan
    if calibrator is not None:
        out["proba_calibrated"] = maybe_calibrate(out["proba_cheater_infer"], calibrator)
    risk_base = out["proba_calibrated"].copy()
    miss = risk_base.isna()
    risk_base.loc[miss] = out.loc[miss, "proba_cheater_infer"].astype(float)
    out["risk"] = apply_rt_low_evidence_downweight(risk_base, out.get("rt_n", pd.Series([0] * len(out))))
    out["risk_band"] = risk_band_series(out["risk"], out.get("rt_n"), out.get("n_kills_with_rt"), out.get("confidence"))
    out["rt_reason_confidence"] = np.where(out.get("rt_n", pd.Series([0] * len(out))).fillna(0).astype(float) < 8, "low", "normal")
    out["ci_low"] = np.nan
    out["ci_high"] = np.nan
    out["top_reasons"] = out.apply(lambda r: json.dumps(top_signal_titles(r, top_k=3)), axis=1)
    out = out.sort_values("risk", ascending=False)

    trace_players: list[dict[str, object]] = []
    for _, r in out.iterrows():
        pct_cols = [c for c in out.columns if c.endswith("_pct")]
        z_cols = [c for c in out.columns if c.endswith("_z")]
        lobby_pct = {c: (None if pd.isna(r.get(c)) else float(r.get(c))) for c in pct_cols}
        if not has_long_range_evidence(r):
            lobby_pct["long_fast_rt_pct"] = None
            lobby_pct["prefire_long_range_pct"] = None
        lobby_z = {c: (None if pd.isna(r.get(c)) else float(r.get(c))) for c in z_cols}
        feat_row = {}
        for c in feature_cols:
            v = r.get(c, np.nan)
            feat_row[c] = None if pd.isna(v) else float(v)

        raw = float(r.get("proba_cheater_infer", 0.0))
        cal = None if pd.isna(r.get("proba_calibrated")) else float(r.get("proba_calibrated"))
        risk = float(r.get("risk", 0.0))
        rt_n = float(r.get("rt_n", 0.0) if pd.notna(r.get("rt_n")) else 0.0)
        nkrt = float(r.get("n_kills_with_rt", 0.0) if pd.notna(r.get("n_kills_with_rt")) else 0.0)
        n_players = float(r.get("n_players", 0.0) if pd.notna(r.get("n_players")) else 0.0)
        low_evidence_fired = bool(rt_n < 8.0)
        high_tags = _high_tag_flags(r)
        any_high_tag = any(high_tags.values())
        why_low = None
        if any_high_tag and risk < 0.20:
            reasons = []
            if low_evidence_fired:
                reasons.append("low RT evidence downweight fired (rt_n < 8)")
            if cal is not None and cal < raw:
                reasons.append("calibration reduced probability")
            if not reasons:
                reasons.append("model base probability is low despite high percentile tags")
            why_low = "; ".join(reasons)

        trace_players.append(
            {
                "steamid": str(r.get("attacker_steamid", "")),
                "attacker_name": str(r.get("attacker_name", "")),
                "model_artifact_path": str(model_path),
                "model_version": model_hash[:12],
                "model_sha256": model_hash,
                "feature_list_path": str(feats_path),
                "feature_list_version": feats_hash[:12],
                "feature_list_sha256": feats_hash,
                "feature_row": feat_row,
                "feature_vector_hash": _feature_vector_hash(r, feature_cols),
                "raw_proba": raw,
                "calibrated_proba": cal,
                "lobby_percentile": lobby_pct,
                "lobby_z": lobby_z,
                "risk_display_value": risk,
                "risk_display_value_pct": risk * 100.0,
                "confidence_value": float(r.get("confidence", 0.0)),
                "confidence_value_pct": float(r.get("confidence", 0.0)) * 100.0,
                "confidence_method": (
                    "compute_confidence = 0.45*log1p(n_kills_with_rt)/log1p(30)"
                    " + 0.35*log1p(rt_n)/log1p(30)"
                    " + 0.20*log1p(rounds_played)/log1p(24), clipped to [0,1]"
                ),
                "ci_p05": (None if pd.isna(r.get("ci_low")) else float(r.get("ci_low"))),
                "ci_p95": (None if pd.isna(r.get("ci_high")) else float(r.get("ci_high"))),
                "ci_method": "not computed in current inference path (ci_low/ci_high are NaN)",
                "gating_rules": {
                    "low_evidence_downweight_fired": low_evidence_fired,
                    "n_kills_with_rt_thresholding_applied": True,
                    "n_kills_with_rt_value": nkrt,
                    "n_players_filter_applied": True,
                    "n_players_filter_note": "At least 8 distinct attackers before the timed-kill filter",
                    "n_players_value": n_players,
                },
                "evidence_counts": {
                    "rt_n": rt_n,
                    "smoke_n": float(r.get("smoke_n", 0.0) if pd.notna(r.get("smoke_n")) else 0.0),
                    "hs_n": float(r.get("hs_n", 0.0) if pd.notna(r.get("hs_n")) else 0.0),
                    "prefire_n": float(r.get("prefire_count", 0.0) if pd.notna(r.get("prefire_count")) else 0.0),
                    "long_range_n": float(
                        r.get("long_range_kills_with_rt", 0.0) if pd.notna(r.get("long_range_kills_with_rt")) else 0.0
                    ),
                },
                "high_tag_flags": high_tags,
                "why_risk_low_despite_high_tags": why_low,
            }
        )

    debug_trace = {
        "demo_id": str(player_df["demo_id"].iloc[0]),
        "model_artifact_path": str(model_path),
        "model_sha256": model_hash,
        "feature_list_path": str(feats_path),
        "feature_list_sha256": feats_hash,
        "risk_formula": "risk = calibrated_proba if available else raw_proba; then downweight by 0.85 when rt_n < 8",
        "confidence_formula": (
            "0.45*log1p(n_kills_with_rt)/log1p(30) + "
            "0.35*log1p(rt_n)/log1p(30) + "
            "0.20*log1p(rounds_played)/log1p(24), clamp to [0,1]"
        ),
        "calibration_used": bool(calibrator is not None),
        "ci_method": "not computed in current inference path",
        "feature_diagnostics": feature_diagnostics,
        "players": trace_players,
    }

    infer_csv = reports_dir / "ranked_player_demo_suspicion_infer.csv"
    if infer_csv.exists():
        old = pd.read_csv(infer_csv)
        old = old[old["demo_id"].astype(str) != str(player_df["demo_id"].iloc[0])]
        out_all = pd.concat([old, out], ignore_index=True)
        sort_col = "risk" if "risk" in out_all.columns else "proba_cheater_infer"
        out_all = out_all.sort_values(sort_col, ascending=False)
    else:
        out_all = out
    out_all.to_csv(infer_csv, index=False)
    print(f"[OK] wrote {infer_csv}")
    return out, debug_trace


def main() -> int:
    args = parse_args()
    dem_path = Path(args.dem_path)
    demo_id = str(args.demo_id).strip()
    processed_root = Path(args.out_dir)
    if not demo_id:
        raise ValueError("demo_id cannot be empty")
    _validate_demo_id(demo_id)

    raw_uploads_root = Path(
        os.environ.get("NULLCS_UPLOAD_DIR")
        or os.environ.get("CLARITY_RAW_UPLOADS_DIR")
        or str(processed_root.parent / "raw_uploads")
    )
    demos_root = processed_root / "demos"
    reports_root = processed_root / "reports"
    models_dir = processed_root / "models"

    demo_file = _ensure_demo_copy(dem_path, demo_id, raw_uploads_root)
    print(f"[INFO] demo file: {demo_file}")
    model_path, _feats_path, train_mode = _selected_train_mode(models_dir, args.model_artifact)
    from src.utils.pipeline_contract import load_pipeline_contract
    pipeline_contract = load_pipeline_contract(model_path)
    print(f"[INFO] selected model: {model_path.name} train_mode={train_mode}")

    feature_version, threshold = model_feature_settings(model_path)
    references = agg_mod.load_shrinkage_stats(agg_mod.shrinkage_stats_path(processed_root, train_mode))
    if feature_version == FEATURE_CONTRACT_VERSION:
        references = _validated_v2_inputs(model_path, _feats_path, models_dir, train_mode)
    parse_warning = None
    encounter_warning = None
    parser_mode = "demoparser2_local"
    if train_mode != "cs2cd":
        print(f"[WARN] model train_mode={train_mode}; demo will still be parsed with demoparser2-local for schema parity")

    kill_df, encounter_df, parser_provenance, coverage, indexes = _build_demo_feature_frames_demoparser2(
        demo_file, demo_id=demo_id, legacy_encounters=feature_version == 1
    )
    print(
        "[INFO] parsed demo with demoparser2-local "
        f"(patch_version={parser_provenance.get('patch_version', 'unknown')}, "
        f"demoparser2={parser_provenance.get('demoparser2_version', 'unknown')})"
    )

    demo_dir = demos_root / demo_id
    demo_dir.mkdir(parents=True, exist_ok=True)
    eng_path = demo_dir / "engagement_features.parquet"
    encounter_path = demo_dir / "encounters.parquet"
    provenance_path = demo_dir / "parser_provenance.json"
    _write_table(kill_df, eng_path)
    _write_table(encounter_df, encounter_path)
    provenance_path.write_text(json.dumps(parser_provenance, indent=2), encoding="utf-8")
    # Persist diagnostics before aggregation, including when no one is eligible.
    coverage_path = demo_dir / "player_coverage.json"
    coverage_path.write_text(json.dumps(coverage, indent=2), encoding="utf-8")
    print(f"[OK] wrote {eng_path}")
    print(f"[OK] wrote {encounter_path}")
    print(f"[OK] wrote {provenance_path}")

    if pipeline_contract:
        references = pipeline_contract['shrinkage_references']
    player_df = _build_player_features_for_demo(eng_path, demo_id=demo_id, encounter_path=encounter_path,
        shrinkage_references=references, long_range_metres=threshold, feature_version=feature_version)
    print("[NULLCS_STAGE] inference", flush=True)
    uses_stack = any(c.strip().startswith("enn_") for c in _feats_path.read_text(encoding="utf8").splitlines())
    if uses_stack:
        player_df = _merge_encounter_nn_features_for_demo(player_df, encounter_df, processed_root, train_mode,
            indexes=indexes, semantics=pipeline_contract['encounter_aggregation'] if pipeline_contract else None)
        if "enn_score_mean" not in player_df or player_df["enn_score_mean"].isna().any():
            raise RuntimeError("The selected model requires encounter predictions for every eligible player")
    per_demo_player_path = demo_dir / "player_features_infer.parquet"
    player_df.to_parquet(per_demo_player_path, index=False)
    print(f"[OK] wrote {per_demo_player_path}")

    print("[NULLCS_STAGE] scoring", flush=True)
    infer_ranked, debug_trace = _infer_scores(player_df, processed_root=processed_root, model_artifact=str(model_path.resolve()))
    per_demo_report_dir = reports_root / demo_id
    per_demo_report_dir.mkdir(parents=True, exist_ok=True)
    from src.utils.player_coverage import finish_coverage
    finish_coverage(coverage, infer_ranked['attacker_steamid'], player_df['attacker_steamid'])
    coverage_path.write_text(json.dumps(coverage, indent=2), encoding="utf-8")
    (per_demo_report_dir / "player_coverage.json").write_text(json.dumps(coverage, indent=2), encoding="utf-8")
    per_demo_csv = per_demo_report_dir / "ranked_players_infer.csv"
    infer_ranked.to_csv(per_demo_csv, index=False)
    print(f"[OK] wrote {per_demo_csv}")
    debug_trace_path = per_demo_report_dir / "debug_score_trace.json"
    debug_trace_path.write_text(json.dumps(debug_trace, indent=2), encoding="utf-8")
    print(f"[OK] wrote {debug_trace_path}")

    manifest = {
        "pipeline_semantics": "corrected-v2" if pipeline_contract else "legacy-v1",
        "experimental_model": bool(pipeline_contract and pipeline_contract.get('experimental', False)),
        "demo_id": demo_id,
        "demo_file": str(demo_file),
        "eligibility": inference_eligibility(kill_df, player_df),
        "model_long_range_threshold_metres": threshold,
        "feature_contract_version": feature_version,
        "encounter_version": feature_version,
        "zip_path": "",
        "parser_mode": parser_mode,
        "demoparser2_version": parser_provenance.get("demoparser2_version") or _package_version("demoparser2"),
        "patch_version": parser_provenance.get("patch_version"),
        "demo_version_name": parser_provenance.get("demo_version_name"),
        "parser_provenance": parser_provenance,
        "parser_provenance_path": str(provenance_path),
        "parse_warning": parse_warning,
        "engagement_features": str(eng_path),
        "encounters": str(encounter_path),
        "encounter_build_warning": encounter_warning,
        "player_features_infer": str(per_demo_player_path),
        "ranked_players_infer": str(per_demo_csv),
        "debug_score_trace": str(debug_trace_path),
        "model_artifact_path": str(debug_trace.get("model_artifact_path", "")),
        "model_sha256": str(debug_trace.get("model_sha256", "")),
    }
    manifest_path = per_demo_report_dir / "infer_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"[OK] wrote {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
