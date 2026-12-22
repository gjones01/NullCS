from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from joblib import dump
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, log_loss, roc_auc_score


PROJECT_ROOT = Path(__file__).resolve().parents[1]  # .../main
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.utils.project_paths import PROCESSED_ROOT
from src.utils.feature_contract import artifact_digest
from src.utils.training_mode import (
    model_artifact_paths, model_artifact_paths_for_stem, player_features_path,
    report_artifact_paths, report_artifact_paths_for_suffix, resolve_train_data_mode,
)


MODELS_ROOT = PROCESSED_ROOT / "models"
REPORTS_ROOT = PROCESSED_ROOT / "reports"


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Fit probability calibrator from OOF-only predictions.")
    ap.add_argument("--train-data", default=None, help="Training data mode: local, cs2cd, or merged.")
    ap.add_argument("--artifact-stem", help="Same artifact stem as training and evaluation.")
    ap.add_argument("--oof-path", type=Path, help="Explicit CSV or Parquet predictions file. Required when both default files exist.")
    ap.add_argument("--bins", type=int, default=12)
    ap.add_argument("--min-isotonic-positives", type=int, default=25)
    ap.add_argument(
        "--method",
        choices=["auto", "sigmoid", "isotonic"],
        default="auto",
        help=(
            "Calibration map. 'auto' uses Platt scaling: isotonic on this score collapses "
            "thousands of rows into a few plateaus (measured 93 distinct values for 6,886 rows), "
            "which destroys ranking resolution. Isotonic stays available explicitly."
        ),
    )
    return ap.parse_args()


def oof_path(csv_path: Path, parquet_path: Path, explicit_path: Path | None = None) -> Path:
    if explicit_path is not None:
        if explicit_path.suffix.lower() not in (".csv", ".parquet"):
            raise ValueError("--oof-path must be a CSV or Parquet file.")
        return explicit_path
    if csv_path.exists() and parquet_path.exists():
        raise ValueError("Both CSV and Parquet predictions exist. Select a verified input with --oof-path.")
    for path in (csv_path, parquet_path):
        if path.exists():
            return path
    raise FileNotFoundError(f"Missing OOF predictions file. Expected {parquet_path} or {csv_path}.")


def load_oof(csv_path: Path, parquet_path: Path, explicit_path: Path | None = None) -> pd.DataFrame:
    path = oof_path(csv_path, parquet_path, explicit_path)
    return pd.read_parquet(path) if path.suffix.lower() == ".parquet" else pd.read_csv(path)


def verify_oof(artifacts, mode, source):
    """Conditional, in-sample and stale results must never become a serving calibrator."""
    training = json.loads(artifacts["training_manifest"].read_text(encoding="utf8"))
    evaluation = json.loads(artifacts["eval_summary"].read_text(encoding="utf8"))
    source_digest = artifact_digest(source)
    if (evaluation.get("evaluation_mode") != "oof"
            or evaluation.get("stack_evaluation") not in {"nested", "none"}
            or evaluation.get("oof_sha256", {}).get(source.suffix[1:].lower()) != source_digest):
        raise ValueError("Calibration requires the matching grouped OOF predictions from evaluate_xgb_gridcv.py")
    digests = dict(model_sha256=artifact_digest(artifacts["model"]),
                   feature_list_sha256=artifact_digest(artifacts["features"]),
                   table_sha256=artifact_digest(player_features_path(PROCESSED_ROOT, mode)))
    for record in (training, evaluation):
        if record.get("train_data_mode") != mode or any(record.get(k) != v for k, v in digests.items()):
            raise ValueError("Training, evaluation and current model, features or player table do not match")
    for key in ("upweight_positive_demos", "positive_demo_weight"):
        if training.get(key) != evaluation.get(key):
            raise ValueError("Training and evaluation sample weights do not match")
    expected_stack = "nested" if any(c.startswith("enn_") for c in training["feature_columns"]) else "none"
    if (evaluation["stack_evaluation"] != expected_stack or
            evaluation.get("encounter_manifest_sha256") != training["aggregate_summary"].get("encounter_manifest_sha256")):
        raise ValueError("Training and evaluation encounter stacks do not match")
    return {**digests, "oof_source_sha256": source_digest, "stack_evaluation": expected_stack,
            "eval_summary_sha256": artifact_digest(artifacts["eval_summary"])}


def fit_calibration(y, p_raw, method="auto", min_isotonic_positives=25):
    """Use the same mapping policy for fold-local and final calibration."""
    p_raw = np.clip(p_raw, 1e-6, 1 - 1e-6)
    if method == "isotonic" and np.sum(y == 1) >= min_isotonic_positives and len(y) >= 200:
        model = IsotonicRegression(out_of_bounds="clip").fit(p_raw, y)
        return {"method": "isotonic", "model": model}
    model = LogisticRegression(solver="lbfgs", max_iter=2000).fit(p_raw.reshape(-1, 1), y)
    return {"method": "sigmoid", "model": model}


def binned_curve(y: np.ndarray, p_raw: np.ndarray, p_cal: np.ndarray, bins: int) -> pd.DataFrame:
    q = pd.qcut(p_raw, q=bins, duplicates="drop")
    df = pd.DataFrame({"y_true": y, "proba_raw": p_raw, "proba_cal": p_cal, "bin": q})
    rows = []
    for idx, (bin_name, chunk) in enumerate(df.groupby("bin", dropna=True), start=1):
        rows.append(
            {
                "bin_id": idx,
                "bin": str(bin_name),
                "n": int(len(chunk)),
                "mean_pred_raw": float(chunk["proba_raw"].mean()),
                "mean_pred_calibrated": float(chunk["proba_cal"].mean()),
                "empirical_pos_rate": float(chunk["y_true"].mean()),
            }
        )
    return pd.DataFrame(rows)


def main() -> int:
    args = parse_args()
    train_mode = resolve_train_data_mode(args.train_data)
    stem = str(args.artifact_stem or "").strip()
    if stem:
        artifact_paths = model_artifact_paths_for_stem(MODELS_ROOT, stem)
        report_paths = report_artifact_paths_for_suffix(REPORTS_ROOT, f"_{stem}")
    else:
        artifact_paths = model_artifact_paths(MODELS_ROOT, train_mode)
        report_paths = report_artifact_paths(REPORTS_ROOT, train_mode)

    csv, parquet = report_paths["player_oof_csv"], report_paths["player_oof_parquet"]
    oof_source = oof_path(csv, parquet, args.oof_path)
    provenance = verify_oof(artifact_paths, train_mode, oof_source)
    df = load_oof(csv, parquet, oof_source)
    raw_col = "proba_raw_oof" if "proba_raw_oof" in df.columns else "proba_cheater_oof"
    if "y_true" not in df.columns or raw_col not in df.columns:
        raise ValueError(f"OOF file must contain y_true and {raw_col} columns.")

    y = df["y_true"].astype(int).to_numpy()
    p_raw = np.clip(df[raw_col].astype(float).to_numpy(), 1e-6, 1.0 - 1e-6)

    n = len(y)
    n_pos = int((y == 1).sum())
    n_neg = int((y == 0).sum())
    if n == 0 or n_pos == 0 or n_neg == 0:
        raise ValueError("Need both positive and negative OOF rows for calibration.")

    payload = fit_calibration(y, p_raw, args.method, args.min_isotonic_positives)
    method, model = payload["method"], payload["model"]
    p_cal = model.predict(p_raw) if method == "isotonic" else model.predict_proba(p_raw.reshape(-1, 1))[:, 1]

    dump(payload, artifact_paths["calibrator"])
    print(f"[OK] wrote calibrator: {artifact_paths['calibrator']}")

    summary = {
        "train_data_mode": train_mode,
        "n_rows": int(n),
        "n_pos": int(n_pos),
        "n_neg": int(n_neg),
        "method": method,
        "method_requested": args.method,
        "oof_source_path": str(oof_source),
        **provenance,
        "calibration_sha256": artifact_digest(artifact_paths["calibrator"]),
        "n_unique_raw": int(pd.Series(p_raw).nunique()),
        "n_unique_calibrated": int(pd.Series(p_cal).nunique()),
        "raw_brier": float(brier_score_loss(y, p_raw)),
        "calibrated_brier": float(brier_score_loss(y, p_cal)),
        "raw_logloss": float(log_loss(y, p_raw)),
        "calibrated_logloss": float(log_loss(y, p_cal)),
        "raw_roc_auc": float(roc_auc_score(y, p_raw)),
        "calibrated_roc_auc": float(roc_auc_score(y, p_cal)),
        "raw_pr_auc": float(average_precision_score(y, p_raw)),
        "calibrated_pr_auc": float(average_precision_score(y, p_cal)),
    }
    artifact_paths["calibration_summary"].write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"[OK] wrote summary: {artifact_paths['calibration_summary']}")

    curve = binned_curve(y, p_raw, p_cal, bins=max(4, int(args.bins)))
    curve.to_csv(artifact_paths["calibration_curve"], index=False)
    print(f"[OK] wrote calibration curve: {artifact_paths['calibration_curve']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
