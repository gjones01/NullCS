from __future__ import annotations

import argparse
import json
import subprocess
from datetime import datetime
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from sklearn.model_selection import ParameterGrid, ParameterSampler


PROJECT_ROOT = Path(__file__).resolve().parents[1]  # .../main
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.utils.project_paths import PROCESSED_ROOT
from src.utils.sample_weights import build_sample_weights
from scripts.encounter_stack import EncounterStack, checked_summary, stack_manifest
from scripts.nested_xgb import RANDOM_STATE, fit_candidate, score_candidates, search_space, shrinkage_inputs
from src.utils.feature_contract import artifact_digest, eligible_players
from src.utils.scoring import ensure_no_forbidden_features
from src.utils.training_mode import (
    default_feature_list_path,
    model_artifact_paths_for_stem,
    model_artifact_paths,
    player_features_path,
    player_features_summary_path,
    resolve_train_data_mode,
)


MODELS_ROOT = PROCESSED_ROOT / "models"

N_SPLITS = 5


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Train grouped-CV XGBoost model for a selected training data mode.")
    ap.add_argument(
        "--train-data",
        default=None,
        help="Training data mode: local, cs2cd, or merged. Default resolves from env or merged.",
    )
    ap.add_argument("--search-jobs", type=int, default=1, help="Number of simultaneous XGBoost candidates.")
    ap.add_argument("--checkpoint-dir", type=Path, help="Resume identical split features and search candidates.")
    ap.add_argument("--xgb-jobs", type=int, default=4, help="XGBoost internal parallel jobs.")
    ap.add_argument("--nn-device", choices=["cpu", "cuda"],
                    help="Device for nested encounter fits. Defaults to --device. Use cpu with CPU-only PyTorch.")
    ap.add_argument("--device", default="cpu", choices=["cpu", "cuda"], help="XGBoost device for model fitting.")
    ap.add_argument("--search-kind", default="random", choices=["random", "grid"], help="Hyperparameter search strategy.")
    ap.add_argument("--random-iters", type=int, default=72, help="Candidates when --search-kind=random.")
    ap.add_argument("--artifact-stem", default=None, help="Optional output artifact stem. Defaults to the mode stem.")
    ap.add_argument(
        "--exclude-features",
        default="",
        help="Comma-separated feature names to exclude from training.",
    )
    ap.add_argument(
        "--upweight-positive-demos",
        default="",
        help="Comma-separated demo_id values whose positive rows should receive extra sample weight.",
    )
    ap.add_argument(
        "--positive-demo-weight",
        type=float,
        default=1.0,
        help="Multiplier applied to positive rows from --upweight-positive-demos.",
    )
    ap.add_argument(
        "--feature-list-path",
        default=None,
        help=(
            "Optional path to a newline-delimited feature list. Defaults to the mode/stem contract file "
            "(e.g. xgb_player_level_cs2cd_features.txt) when one exists."
        ),
    )
    ap.add_argument(
        "--no-feature-list-lock",
        action="store_true",
        help="Disable the default feature-list lock and auto-select all numeric columns (legacy behaviour).",
    )
    ap.add_argument(
        "--fixed-params-json",
        default=None,
        help="Optional JSON object of XGBoost params. When provided, skip hyperparameter search and fit a single candidate.",
    )
    return ap.parse_args()


def current_commit_hash() -> str | None:
    try:
        res = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
        return res.stdout.strip() or None
    except Exception:
        return None


def main():
    args = parse_args()
    train_mode = resolve_train_data_mode(args.train_data)
    data_path = player_features_path(PROCESSED_ROOT, train_mode)
    summary_path = player_features_summary_path(PROCESSED_ROOT, train_mode)
    artifact_stem = str(args.artifact_stem or "").strip()
    artifact_paths = model_artifact_paths_for_stem(MODELS_ROOT, artifact_stem) if artifact_stem else model_artifact_paths(MODELS_ROOT, train_mode)

    if not data_path.exists():
        raise FileNotFoundError(f"Training table not found for mode={train_mode}: {data_path}")

    aggregate_summary = checked_summary(data_path, train_mode)
    df = pd.read_parquet(data_path)

    df = df[df["label"].notna()].copy()
    df["label"] = df["label"].astype(int)
    before_n_players_rows = len(df)
    before_n_players_demos = df["demo_id"].nunique()
    df = eligible_players(df)
    if len(df) < before_n_players_rows:
        print(
            f"[INFO] eligibility filter: rows {before_n_players_rows}->{len(df)} "
            f"demos {before_n_players_demos}->{df['demo_id'].nunique()}"
        )

    groups = df["demo_id"].values
    exclude = {"label", "demo_id", "map_name", "attacker_name", "attacker_steamid", "dataset_source"}
    if args.feature_list_path:
        feature_list_path = Path(args.feature_list_path)
    elif args.no_feature_list_lock:
        feature_list_path = None
    else:
        # Default lock: the stem's own list if an experiment published one, else
        # the mode contract (CS2CD -> 449 features). See AUDIT.md F3.
        feature_list_path = default_feature_list_path(MODELS_ROOT, train_mode, artifact_stem or None)
    if feature_list_path is not None:
        feature_cols = [line.strip() for line in feature_list_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        missing = [c for c in feature_cols if c not in df.columns]
        if missing:
            raise KeyError(f"Requested feature list has columns missing from training table: {missing[:20]}")
        origin = "explicit" if args.feature_list_path else "mode/stem default"
        print(f"[INFO] locked feature list ({origin}) from {feature_list_path} count={len(feature_cols)}")
        if not args.feature_list_path and artifact_stem:
            stem_feat = MODELS_ROOT / f"{artifact_stem}_features.txt"
            if stem_feat.exists() and stem_feat != feature_list_path:
                print(
                    f"[WARN] {stem_feat.name} exists but was NOT used (mode contract takes precedence); "
                    "pass --feature-list-path to pin it explicitly."
                )
    else:
        feature_cols = [c for c in df.columns if c not in exclude and pd.api.types.is_numeric_dtype(df[c])]
        print("[INFO] feature list NOT locked: auto-selecting numeric columns (legacy behaviour)")
    excluded_features = [x.strip() for x in str(args.exclude_features or "").split(",") if x.strip()]
    if excluded_features:
        feature_cols = [c for c in feature_cols if c not in set(excluded_features)]
        print(f"[INFO] excluded features={excluded_features}")
    ensure_no_forbidden_features(feature_cols, "training feature list")

    stacked = any(c.startswith("enn_") for c in feature_cols)
    nn_manifest = stack_manifest(PROCESSED_ROOT, train_mode, aggregate_summary, final_training=True) if stacked else None
    X = df[feature_cols].fillna(0.0).astype(float)
    y = df["label"].values

    n_neg = int((y == 0).sum())
    n_pos = int((y == 1).sum())
    scale_pos_weight = n_neg / max(1, n_pos)
    upweight_positive_demos = [x.strip() for x in str(args.upweight_positive_demos or "").split(",") if x.strip()]
    sample_weights, weight_stats = build_sample_weights(df, upweight_positive_demos, float(args.positive_demo_weight))
    print(f"[INFO] train_mode={train_mode} rows={len(df)} neg={n_neg} pos={n_pos} scale_pos_weight={scale_pos_weight:.3f}")
    print(f"[INFO] demos={df['demo_id'].nunique()} features={len(feature_cols)}")
    if upweight_positive_demos and float(args.positive_demo_weight) != 1.0:
        print(
            f"[INFO] upweight_positive_demos={upweight_positive_demos} positive_demo_weight={float(args.positive_demo_weight):.3f} "
            f"weighted_positive_rows={weight_stats['weighted_positive_rows']} weighted_demos_found={weight_stats['weighted_demos_found']}"
        )

    rows = np.arange(len(y))
    fixed_params = None
    if args.fixed_params_json:
        fixed_params = json.loads(str(args.fixed_params_json))
        if not isinstance(fixed_params, dict) or not fixed_params:
            raise ValueError("--fixed-params-json must decode to a non-empty JSON object.")
        best_params = dict(fixed_params)
        best_score = None
        results = pd.DataFrame([{"mode": "fixed_params", "param_set": json.dumps(best_params, sort_keys=True)}])
    else:
        stack = (EncounterStack.load(df, train_mode, aggregate_summary, nn_manifest, args.nn_device or args.device, args.checkpoint_dir)
                 if stacked else None)
        params = list(ParameterGrid(search_space()) if args.search_kind == "grid" else
                      ParameterSampler(search_space(), n_iter=args.random_iters, random_state=RANDOM_STATE))
        best, aps, _ = score_candidates(
            X, y, groups, sample_weights, args.xgb_jobs, args.device, params, rows,
            shrinkage=shrinkage_inputs(df, aggregate_summary, feature_cols),
            n_splits=N_SPLITS, search_jobs=args.search_jobs, stack=stack, checkpoint_dir=args.checkpoint_dir,
        )
        best_params = params[best]
        best_score = float(aps[best].mean())
        print(f"[RESULT] Best PR-AUC (CV): {best_score}, parameters: {best_params}")
        results = pd.DataFrame({
            "params": params, "mean_test_score": aps.mean(axis=1), "std_test_score": aps.std(axis=1),
            **{f"param_{k}": [p[k] for p in params] for k in best_params},
            **{f"split{i}_test_score": aps[:, i] for i in range(N_SPLITS)},
        })
        results["rank_test_score"] = results.mean_test_score.rank(ascending=False, method="min").astype(int)
        results = results.sort_values("rank_test_score")

    # The verified global OOF columns are appropriate only for this final fit.
    best_model = fit_candidate(X, y, rows, sample_weights, args.xgb_jobs, args.device, best_params)
    MODELS_ROOT.mkdir(parents=True, exist_ok=True)
    best_model.save_model(artifact_paths["model"])
    feature_text = "\n".join(feature_cols)
    artifact_paths["features"].write_text(feature_text, encoding="utf-8")
    results.to_csv(artifact_paths["grid_results"], index=False)

    best_params_payload = {
        "train_data_mode": train_mode,
        "best_score_average_precision": best_score,
        "best_params": best_params,
        "search_kind": "fixed" if fixed_params is not None else args.search_kind,
        "artifact_stem": artifact_stem or None,
        "excluded_features": excluded_features,
        "upweight_positive_demos": upweight_positive_demos,
        "positive_demo_weight": float(args.positive_demo_weight),
        "weight_stats": weight_stats,
        "feature_list_path": str(feature_list_path) if feature_list_path is not None else None,
    }
    artifact_paths["best_params"].write_text(json.dumps(best_params_payload, indent=2), encoding="utf-8")

    manifest = {
        "train_data_mode": train_mode,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "code_commit_hash": current_commit_hash(),
        "training_script": str(Path(__file__)),
        "data_path": str(data_path),
        "table_sha256": artifact_digest(data_path),
        "model_sha256": artifact_digest(artifact_paths["model"]),
        "device": args.device,
        "nn_device": (args.nn_device or args.device) if stacked and not fixed_params else None,
        "stack_selection": "none" if not stacked else ("fixed" if fixed_params else "nested"),
        "aggregate_summary_path": str(summary_path),
        "artifact_paths": {k: str(v) for k, v in artifact_paths.items()},
        "row_counts": {
            "raw_player_rows_from_table": int(before_n_players_rows),
            "rows_after_n_players_filter": int(len(df)),
            "demos_after_n_players_filter": int(df["demo_id"].nunique()),
        },
        "class_balance_after_n_players_filter": {
            "positive": n_pos,
            "negative": n_neg,
        },
        "filters": {
            "n_players": ">= 8",
            "n_kills_with_rt": ">= 5",
            "group_split": "GroupKFold by demo_id",
        },
        "feature_count": len(feature_cols),
        "feature_list_sha256": artifact_digest(artifact_paths["features"]),
        "feature_columns": feature_cols,
        "best_score_average_precision": best_score,
        "best_params": best_params,
        "search_kind": "fixed" if fixed_params is not None else args.search_kind,
        "random_iters": int(args.random_iters) if fixed_params is None and args.search_kind == "random" else None,
        "artifact_stem": artifact_stem or None,
        "excluded_features": excluded_features,
        "upweight_positive_demos": upweight_positive_demos,
        "positive_demo_weight": float(args.positive_demo_weight),
        "weight_stats": weight_stats,
        "feature_list_path": str(feature_list_path) if feature_list_path is not None else None,
        "aggregate_summary": aggregate_summary,
    }
    artifact_paths["training_manifest"].write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(f"\n[OK] saved model: {artifact_paths['model']}")
    print(f"[OK] saved features: {artifact_paths['features']}")
    print(f"[OK] saved results: {artifact_paths['grid_results']}")
    print(f"[OK] saved best params: {artifact_paths['best_params']}")
    print(f"[OK] saved training manifest: {artifact_paths['training_manifest']}")


if __name__ == "__main__":
    main()
