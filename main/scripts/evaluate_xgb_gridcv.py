from __future__ import annotations

import argparse
from importlib.metadata import version
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, confusion_matrix, roc_auc_score
from xgboost import XGBClassifier


PROJECT_ROOT = Path(__file__).resolve().parents[1]  # .../main
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.encounter_stack import EncounterStack, checked_summary, stack_manifest
from scripts.nested_xgb import nested_predictions, shrinkage_inputs
from src.utils.scoring import (
    apply_rt_low_evidence_downweight,
    compute_confidence_series,
    ensure_no_forbidden_features,
    load_calibrator,
    maybe_calibrate,
    risk_band_series,
    top_signal_titles,
)
from src.utils.project_paths import PROCESSED_ROOT
from src.utils.metrics import (
    demo_ranking_metrics,
    expected_calibration_error,
    grouped_bootstrap_ci,
)
from src.utils.sample_weights import build_sample_weights
from src.utils.feature_contract import artifact_digest, eligible_players
from src.utils.training_mode import (
    model_artifact_paths_for_stem,
    model_artifact_paths,
    player_features_path,
    report_artifact_paths,
    report_artifact_paths_for_suffix,
    resolve_train_data_mode,
)


MODELS_ROOT = PROCESSED_ROOT / "models"
REPORTS_ROOT = PROCESSED_ROOT / "reports"

THRESHOLDS = [0.2, 0.3, 0.4, 0.5]
TOPK = [1, 2, 3, 5]

def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train-data", default=None, help="Training data mode: local, cs2cd, or merged.")
    ap.add_argument("--method", choices=["auto", "sigmoid", "isotonic"], default="auto",
                    help="Fold-local calibration method, matching calibrate_model.py.")
    ap.add_argument("--min-isotonic-positives", type=int, default=25)
    ap.add_argument("--use-saved-model", action="store_true")
    ap.add_argument("--conditional-stack", action="store_true",
                    help="Diagnostic only: reuse the historical NN table instead of regenerating the stack. "
                         "Outputs go to reports/conditional and cannot be used for calibration.")
    ap.add_argument("--write-oof-parquet", action="store_true")
    ap.add_argument("--checkpoint-dir", type=Path)
    ap.add_argument("--rest-seconds", type=float, default=0.0)
    ap.add_argument("--search-jobs", type=int, default=1)
    ap.add_argument("--candidates", type=int, default=72)
    ap.add_argument("--ablation", action="store_true", help="Compare kill-only vs encounter+kill feature sets with grouped OOF.")
    ap.add_argument("--xgb-jobs", type=int, default=4, help="XGBoost internal parallel jobs for fold retraining.")
    ap.add_argument("--nn-device", choices=["cpu", "cuda"],
                    help="Device for nested encounter fits. Defaults to --device. Use cpu with CPU-only PyTorch.")
    ap.add_argument("--device", default="cpu", choices=["cpu", "cuda"], help="XGBoost device for fold retraining or saved-model scoring.")
    ap.add_argument("--artifact-stem", default=None, help="Optional artifact stem to evaluate instead of the mode default.")
    ap.add_argument(
        "--feature-list-path",
        default=None,
        help="Optional feature-list override. Defaults to the evaluated artifact stem's <stem>_features.txt.",
    )
    ap.add_argument(
        "--upweight-positive-demos",
        default="",
        help="Comma-separated demo_id values whose positive rows should receive extra sample weight during fold retraining.",
    )
    ap.add_argument(
        "--positive-demo-weight",
        type=float,
        default=1.0,
        help="Multiplier applied to positive rows from --upweight-positive-demos during fold retraining.",
    )
    return ap.parse_args()


def predict_with_saved_model(X, model_path: Path) -> np.ndarray:
    model = XGBClassifier()
    model.load_model(str(model_path))
    print(f"[INFO] loaded model from: {model_path}")
    return model.predict_proba(X)[:, 1]


def update_training_report(eval_summary_path: Path, train_mode: str) -> None:
    models_root = eval_summary_path.parent
    summaries = []
    for p in sorted(models_root.glob("xgb_player_level_*_eval_summary.json")):
        payload = json.loads(p.read_text(encoding="utf-8"))
        summaries.append(payload)
    if not summaries:
        return

    lines = [
        "# Training Report",
        "",
        "This report summarizes evaluation runs that exist on disk for the current training modes.",
        "",
        "| Mode | Rows | Pos | Neg | ROC-AUC | PR-AUC | Top1 | Top3 | FP@0.50 non-cheater demos | ECE raw | ECE calibrated |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for summary in summaries:
        lines.append(
            "| {mode} | {rows} | {pos} | {neg} | {roc:.4f} | {pr:.4f} | {top1:.4f} | {top3:.4f} | {fp} | {ece_raw:.4f} | {ece_cal:.4f} |".format(
                mode=summary["train_data_mode"],
                rows=summary["rows"],
                pos=summary["positive"],
                neg=summary["negative"],
                roc=summary["roc_auc"],
                pr=summary["pr_auc"],
                top1=summary["cdemo_top1_rate"],
                top3=summary["cdemo_top3_rate"],
                fp=summary["false_positive_non_cheater_demos_at_0_50"],
                ece_raw=summary["ece_raw"],
                ece_cal=summary["ece_calibrated"],
            )
        )
    lines.extend(
        [
            "",
            f"Latest updated mode: `{train_mode}`",
            "",
            "Source files:",
        ]
    )
    for summary in summaries:
        lines.append(f"- `{summary['summary_path']}`")
    (models_root / "TRAINING_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def infer_numeric_feature_cols(df: pd.DataFrame) -> list[str]:
    exclude = {"label", "demo_id", "map_name", "attacker_name", "attacker_steamid", "dataset_source"}
    cols = [c for c in df.columns if c not in exclude and pd.api.types.is_numeric_dtype(df[c])]
    ensure_no_forbidden_features(cols, "dynamic feature inference")
    return cols


def unique_preserve_order(cols: list[str]) -> list[str]:
    return list(dict.fromkeys(cols))


def build_demo_level_summary(
    out: pd.DataFrame,
    score_col: str = "proba_raw_oof",
    tie_col: str | None = "risk",
) -> dict[str, object]:
    """Demo-level summary. Ranking metrics use the raw score, not the calibrated one.

    Isotonic calibration collapses thousands of rows into a handful of plateaus
    (measured: 93 distinct risk values for 6,886 rows), so the calibrated value is
    a display probability, never the ranking key.
    """
    tie = tie_col if tie_col and tie_col in out.columns else None
    ranking = demo_ranking_metrics(out, score_col=score_col, tie_col=tie, demo_score_col="risk" if "risk" in out else None)
    max_risk = out.groupby("demo_id")["risk"].max() if "risk" in out.columns else out.groupby("demo_id")[score_col].max()
    any_cheater = out.groupby("demo_id")["label"].max().astype(int)
    clean = max_risk[any_cheater == 0]
    return {
        "ranking_score_column": score_col,
        "false_positive_non_cheater_demos_at_0_50": int((clean >= 0.50).sum()) if not clean.empty else 0,
        "cdemo_top1_rate": float(ranking.get("top1_rate", float("nan"))),
        "cdemo_top3_rate": float(ranking.get("top3_rate", float("nan"))),
        "ranking": ranking,
    }


def run_ablation_eval(
    df: pd.DataFrame,
    y: np.ndarray,
    groups: np.ndarray,
    search_jobs: int,
    candidates: int,
    xgb_jobs: int,
    device: str,
    train_mode: str,
    *,
    stack=None,
    conditional_stack=False,
    checkpoint_dir=None,
    report_root=REPORTS_ROOT,
    aggregate=None,
    calibration_method="auto",
    min_isotonic_positives=25,
) -> int:
    base_cols = infer_numeric_feature_cols(df)
    feature_sets = {
        "kill_only": [c for c in base_cols if not c.startswith(("enc_", "enn_")) and c != "aim_process_global_score"],
        "encounter_plus_kill": base_cols,
    }
    results: dict[str, dict[str, float | int | list[str]]] = {}

    for name, feature_cols in feature_sets.items():
        X = df[feature_cols].fillna(0.0).astype(float)
        scores, calibrated, fold_ids, _ = nested_predictions(
            X, y, groups, None, xgb_jobs, device, search_jobs, candidates,
            stack=stack if name == "encounter_plus_kill" else None,
            shrinkage=shrinkage_inputs(df, aggregate or {}, feature_cols),
            conditional_stack=conditional_stack, checkpoint_dir=checkpoint_dir,
            calibration_method=calibration_method, min_isotonic_positives=min_isotonic_positives,
        )
        out = df[["demo_id", "map_name", "attacker_steamid", "attacker_name", "label"]].copy()
        out["attacker_steamid"] = out["attacker_steamid"].astype(str).str.strip()
        out["proba_raw_oof"] = scores
        out["fold_id"] = fold_ids
        out["confidence"] = compute_confidence_series(df)
        out["risk"] = apply_rt_low_evidence_downweight(pd.Series(calibrated, index=df.index), df.get("rt_n", pd.Series([0] * len(df))))
        out["risk_band"] = risk_band_series(out["risk"], df.get("rt_n"), df.get("n_kills_with_rt"), out.get("confidence"))

        results[name] = {
            "feature_count": len(feature_cols),
            "feature_columns": feature_cols,
            "pr_auc": float(average_precision_score(y, scores)),
            "roc_auc": float(roc_auc_score(y, scores)),
            "ece_raw": expected_calibration_error(y, np.asarray(scores, dtype=float)),
            **build_demo_level_summary(out),
        }

    base = results.get("kill_only", {})
    combo = results.get("encounter_plus_kill", {})
    deltas = {}
    for metric in ["pr_auc", "roc_auc", "cdemo_top1_rate", "cdemo_top3_rate", "false_positive_non_cheater_demos_at_0_50", "ece_raw"]:
        if metric in base and metric in combo:
            deltas[metric] = float(combo[metric]) - float(base[metric])

    out_path = report_root / f"feature_ablation_{train_mode}.json"
    payload = {
        "stack_evaluation": "conditional" if conditional_stack else ("nested" if stack else "none"),
        "feature_sets": results,
        "delta_encounter_plus_kill_vs_kill_only": deltas,
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    md_lines = [
        "# Feature Ablation",
        "",
        f"Mode: `{train_mode}`",
        "",
        "| Feature Set | Features | PR-AUC | ROC-AUC | Top1 | Top3 | FP@0.50 | ECE |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, metrics in results.items():
        md_lines.append(
            "| {name} | {feature_count} | {pr_auc:.4f} | {roc_auc:.4f} | {cdemo_top1_rate:.4f} | {cdemo_top3_rate:.4f} | {false_positive_non_cheater_demos_at_0_50} | {ece_raw:.4f} |".format(
                name=name,
                **metrics,
            )
        )
    if deltas:
        md_lines.extend(
            [
                "",
                "Delta (`encounter_plus_kill` minus `kill_only`):",
            ]
        )
        for metric, value in deltas.items():
            md_lines.append(f"- `{metric}`: {value:+.4f}")
    (report_root / f"feature_ablation_{train_mode}.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print(f"[OK] wrote {out_path}")
    for name, payload in results.items():
        print(
            "[ABLATION] {name} features={feature_count} PR-AUC={pr_auc:.4f} ROC-AUC={roc_auc:.4f} "
            "Top1={cdemo_top1_rate:.4f} Top3={cdemo_top3_rate:.4f} FP@0.50={false_positive_non_cheater_demos_at_0_50}".format(
                name=name,
                **payload,
            )
        )
    if deltas:
        print("[ABLATION] deltas vs kill_only:")
        for metric, value in deltas.items():
            print(f"  {metric}: {value:+.4f}")
    return 0


def main():
    args = parse_args()
    train_mode = resolve_train_data_mode(args.train_data)
    data_path = player_features_path(PROCESSED_ROOT, train_mode)
    artifact_stem = str(args.artifact_stem or "").strip()
    artifact_paths = model_artifact_paths_for_stem(MODELS_ROOT, artifact_stem) if artifact_stem else model_artifact_paths(MODELS_ROOT, train_mode)
    report_suffix = f"_{artifact_stem}" if artifact_stem else ("" if train_mode == "merged" else f"_{train_mode}")
    report_root = REPORTS_ROOT
    report_root.mkdir(parents=True, exist_ok=True)
    if args.use_saved_model and (args.conditional_stack or args.ablation):
        raise ValueError("--use-saved-model cannot be combined with a retraining diagnostic")
    if args.use_saved_model or args.conditional_stack:
        # Conditional and in-sample diagnostics must never overwrite honest OOF results.
        report_root = REPORTS_ROOT / ("insample" if args.use_saved_model else "conditional")
        report_root.mkdir(exist_ok=True)
        artifact_paths["eval_summary"] = report_root / artifact_paths["eval_summary"].name
    report_paths = report_artifact_paths_for_suffix(report_root, report_suffix)

    if not data_path.exists():
        raise FileNotFoundError(f"Training table not found for mode={train_mode}: {data_path}")

    df = pd.read_parquet(data_path)
    df = df[df["label"].notna()].copy()
    df["label"] = df["label"].astype(int)
    before_rows = len(df)
    before_demos = df["demo_id"].nunique()
    df = eligible_players(df).reset_index(drop=True)
    if len(df) < before_rows:
        print(f"[INFO] eligibility filter: rows {before_rows}->{len(df)} demos {before_demos}->{df['demo_id'].nunique()}")

    feature_list_path = Path(args.feature_list_path) if args.feature_list_path else artifact_paths["features"]
    feature_cols = feature_list_path.read_text(encoding="utf-8").strip().splitlines()
    ensure_no_forbidden_features(feature_cols, str(feature_list_path))
    print(f"[INFO] feature list: {feature_list_path} count={len(feature_cols)}")
    X = df[feature_cols].fillna(0.0).astype(float)
    y = df["label"].values
    groups = df["demo_id"].values

    n_neg = int((y == 0).sum())
    n_pos = int((y == 1).sum())
    upweight_positive_demos = [x.strip() for x in str(args.upweight_positive_demos or "").split(",") if x.strip()]
    sample_weight, weight_stats = build_sample_weights(df, upweight_positive_demos, float(args.positive_demo_weight))
    if upweight_positive_demos and float(args.positive_demo_weight) != 1.0:
        print(
            f"[INFO] upweight_positive_demos={upweight_positive_demos} positive_demo_weight={float(args.positive_demo_weight):.3f} "
            f"weighted_positive_rows={weight_stats['weighted_positive_rows']} weighted_demos_found={weight_stats['weighted_demos_found']}"
        )

    stack = None
    aggregate = checked_summary(data_path, train_mode)
    stacked_cols = [c for c in (infer_numeric_feature_cols(df) if args.ablation else feature_cols) if c.startswith("enn_")]
    if args.conditional_stack:
        print("[WARN] Conditional evaluation uses a fixed encounter stack. Test demos may influence "
              "training features. These are diagnostic scores only.")
    elif stacked_cols and not args.use_saved_model:
        manifest = stack_manifest(PROCESSED_ROOT, train_mode, aggregate, final_training=False)
        stack = EncounterStack.load(df, train_mode, aggregate, manifest, args.nn_device or args.device, args.checkpoint_dir)
    if args.ablation:
        return run_ablation_eval(df, y, groups, args.search_jobs, args.candidates, args.xgb_jobs, args.device, train_mode,
                                 stack=stack, conditional_stack=args.conditional_stack,
                                 checkpoint_dir=args.checkpoint_dir, report_root=report_root, aggregate=aggregate,
                                 calibration_method=args.method, min_isotonic_positives=args.min_isotonic_positives)

    fold_records = []
    if args.use_saved_model:
        scores = predict_with_saved_model(X, artifact_paths["model"])
        fold_ids = np.full(len(y), -1, dtype=int)
        mode = "insample"
        raw_score_col = "proba_cheater_insample"
    else:
        print("[INFO] Default mode: computing grouped OOF predictions with fold retraining.")
        shrinkage = shrinkage_inputs(df, aggregate, feature_cols)
        changed_cols = (stacked_cols if stack is not None else []) + list(shrinkage)
        held = pd.DataFrame(index=df.index, columns=changed_cols, dtype=float) if changed_cols else None
        scores, calibrated, fold_ids, fold_records = nested_predictions(
            X, y, groups, sample_weight, args.xgb_jobs, args.device, args.search_jobs, args.candidates,
            checkpoint_dir=args.checkpoint_dir, rest_seconds=args.rest_seconds, stack=stack,
            conditional_stack=args.conditional_stack, held_out_features=held, shrinkage=shrinkage,
            calibration_method=args.method, min_isotonic_positives=args.min_isotonic_positives,
        )
        if held is not None:
            if held.isna().any().any():
                raise RuntimeError("Missing fold-specific features")
            # Report the scores actually used in each outer fold.
            df[changed_cols] = held
        mode = "oof"
        raw_score_col = "proba_raw_oof"

    pr = float(average_precision_score(y, scores))
    roc = float(roc_auc_score(y, scores))
    print(f"\n[{mode.upper()}] PR-AUC={pr:.4f} ROC-AUC={roc:.4f}")

    out_cols = unique_preserve_order(
        ["demo_id", "map_name", "attacker_steamid", "attacker_name", "label",
         *[c for c in ("rt_n", "n_kills_with_rt", "rounds_played") if c in df], *feature_cols]
    )
    out = df[out_cols].copy()
    out["attacker_steamid"] = out["attacker_steamid"].astype(str).str.strip()
    out[raw_score_col] = scores
    out["fold_id"] = fold_ids
    out["y_true"] = out["label"].astype(int)
    out["confidence"] = compute_confidence_series(out)

    if mode == "oof":
        out["proba_calibrated"] = calibrated
    else:
        calibrator = load_calibrator(model_path=artifact_paths["model"])
        out["proba_calibrated"] = maybe_calibrate(out[raw_score_col], calibrator) if calibrator is not None else np.nan

    risk_base = out["proba_calibrated"].copy()
    missing = risk_base.isna()
    risk_base.loc[missing] = out.loc[missing, raw_score_col].astype(float)
    out["risk"] = apply_rt_low_evidence_downweight(risk_base, out.get("rt_n", pd.Series([0] * len(out))))
    out["risk_band"] = risk_band_series(out["risk"], out.get("rt_n"), out.get("n_kills_with_rt"), out.get("confidence"))
    out["rt_reason_confidence"] = np.where(out.get("rt_n", pd.Series([0] * len(out))).fillna(0).astype(float) < 8, "low", "normal")
    out["top_reasons"] = out.apply(lambda r: json.dumps(top_signal_titles(r, top_k=3)), axis=1)

    out_sorted = out.sort_values([raw_score_col, "risk"], ascending=False, kind="stable")
    out_sorted.to_csv(report_paths["ranked_player_oof"], index=False)
    print(f"[OK] wrote {report_paths['ranked_player_oof']}")

    oof_cols = unique_preserve_order(
        [
            c
            for c in ["demo_id", "attacker_steamid", "y_true", raw_score_col, "fold_id", "n_kills", "rt_n", "hs_n", "smoke_n", "rounds_played", "map_name", "attacker_name", *feature_cols]
            if c in out.columns
        ]
    )
    oof_rows = out[oof_cols].copy()
    oof_sha256 = {}
    if mode == "oof":
        oof_rows.to_csv(report_paths["player_oof_csv"], index=False)
        oof_sha256["csv"] = artifact_digest(report_paths["player_oof_csv"])
        print(f"[OK] wrote {report_paths['player_oof_csv']}")
        if args.write_oof_parquet:
            oof_rows.to_parquet(report_paths["player_oof_parquet"], index=False)
            oof_sha256["parquet"] = artifact_digest(report_paths["player_oof_parquet"])
            print(f"[OK] wrote {report_paths['player_oof_parquet']}")

    demo_rows = []
    for demo_id, group in out.groupby("demo_id"):
        probs = np.sort(group["risk"].values)[::-1]
        labels_sorted = group.sort_values([raw_score_col, "risk"], ascending=False, kind="stable")["label"].values
        row = {
            "demo_id": demo_id,
            "map_name": group["map_name"].iloc[0],
            "demo_label_any_cheater": int(group["label"].max()),
            "n_players": int(len(group)),
            "max_proba": float(probs[0]) if len(probs) else 0.0,
            "top1_has_cheater": int(labels_sorted[0] == 1) if len(labels_sorted) else 0,
            "top2_has_cheater": int((labels_sorted[:2] == 1).any()) if len(labels_sorted) else 0,
            "top3_has_cheater": int((labels_sorted[:3] == 1).any()) if len(labels_sorted) else 0,
        }
        for k in TOPK:
            row[f"top{k}_mean"] = float(probs[:k].mean()) if len(probs) >= k else (float(probs.mean()) if len(probs) else 0.0)
        demo_rows.append(row)

    demo_df = pd.DataFrame(demo_rows).sort_values("top3_mean", ascending=False)
    demo_df.to_csv(report_paths["ranked_demo_oof"], index=False)
    print(f"[OK] wrote {report_paths['ranked_demo_oof']}")

    misses = []
    for demo_id in [d for d in demo_df["demo_id"].tolist() if str(d).lower().startswith(("cdemo", "cs2cd_with_cheater_present", "cs2cd_with_"))]:
        group = out[out["demo_id"] == demo_id].sort_values([raw_score_col, "risk"], ascending=False, kind="stable").copy()
        if group.empty or int((group["label"] == 1).any()) == 0:
            continue
        top1 = group.iloc[0]
        if int(top1["label"]) == 1:
            continue
        cheater = group[group["label"] == 1].iloc[0]
        misses.append(
            {
                "demo_id": str(demo_id),
                "cheater_steamid": str(cheater["attacker_steamid"]),
                "pred_top1_steamid": str(top1["attacker_steamid"]),
                "pred_top1_risk": float(top1["risk"]),
                "cheater_risk": float(cheater["risk"]),
            }
        )
    misses_df = pd.DataFrame(misses)
    misses_df.to_csv(report_paths["top1_misses"], index=False)
    print(f"[OK] wrote {report_paths['top1_misses']}")

    non_cheater_demos = demo_df[demo_df["demo_label_any_cheater"] == 0].copy()
    false_positive_non_cheater_demos = int((non_cheater_demos["max_proba"] >= 0.50).sum()) if not non_cheater_demos.empty else 0

    raw_probs = np.asarray(out[raw_score_col].astype(float))
    cal_probs = np.asarray(out["proba_calibrated"].fillna(out[raw_score_col]).astype(float))
    ranking = demo_ranking_metrics(out, score_col=raw_score_col, tie_col="risk", demo_score_col="risk")
    ranking_ci = grouped_bootstrap_ci(out, score_col=raw_score_col, n_boot=500, tie_col="risk", demo_score_col="risk")
    top1_rate = float(ranking.get("top1_rate", float("nan")))
    top3_rate = float(ranking.get("top3_rate", float("nan")))
    print(
        f"[RANK] top1={top1_rate:.3f} (chance {ranking.get('top1_random_baseline', float('nan')):.3f}) "
        f"mrr={ranking.get('mrr', float('nan')):.3f} demo_auc={ranking.get('demo_auc', float('nan')):.3f}"
    )
    for stratum_name, stratum in (ranking.get("stratified") or {}).items():
        print(
            f"  positives={stratum_name}: demos={stratum['demos']} "
            f"top1={stratum['top1_rate']:.3f} chance={stratum['top1_random_baseline']:.3f}"
        )

    summary = {
        "train_data_mode": train_mode,
        "summary_path": str(artifact_paths["eval_summary"]),
        "rows": int(len(out)),
        "demos": int(out["demo_id"].nunique()),
        "positive": n_pos,
        "negative": n_neg,
        "roc_auc": roc,
        "pr_auc": pr,
        "cdemo_top1_rate": top1_rate,
        "cdemo_top3_rate": top3_rate,
        "false_positive_non_cheater_demos_at_0_50": false_positive_non_cheater_demos,
        "ranking": ranking,
        "ranking_ci": ranking_ci,
        "ece_raw": expected_calibration_error(y, raw_probs),
        "ece_calibrated": expected_calibration_error(y, cal_probs),
        "calibration_method_eval": f"outer-fold {args.method} on inner OOF scores" if mode == "oof" else "saved calibrator (in-sample)",
        "evaluation_mode": "conditional" if args.conditional_stack else mode,
        "stack_evaluation": ("conditional" if args.conditional_stack else "insample" if args.use_saved_model
                             else "nested" if stack is not None else "none"),
        "fold_local_shrinkage": list(shrinkage) if mode == "oof" else [],
        "oof_sha256": oof_sha256,
        "encounter_manifest_sha256": aggregate.get("encounter_manifest_sha256"),
        "model_sha256": artifact_digest(artifact_paths["model"]) if artifact_paths["model"].exists() else None,
        "folds": fold_records,
        "feature_count": len(feature_cols),
        "feature_list_sha256": artifact_digest(feature_list_path),
        "table_sha256": artifact_digest(data_path),
        "environment": {pkg: version(pkg) for pkg in ("xgboost", "scikit-learn", "torch", "numpy", "pandas")},
        "candidates": args.candidates,
        "device": args.device,
        "nn_device": (args.nn_device or args.device) if stack is not None else None,
        "xgb_jobs": args.xgb_jobs,
        "upweight_positive_demos": upweight_positive_demos,
        "positive_demo_weight": float(args.positive_demo_weight),
        "weight_stats": weight_stats,
        "thresholds_score_column": "risk",
        "thresholds": {},
    }
    for thr in THRESHOLDS:
        # Thresholds describe the score the product actually ranks by (`risk`),
        # not the raw model output.
        pred = (out["risk"].to_numpy(dtype=float) >= thr).astype(int)
        tn, fp, fn, tp = confusion_matrix(y, pred, labels=[0, 1]).ravel()
        summary["thresholds"][str(thr)] = {
            "tp": int(tp),
            "fp": int(fp),
            "fn": int(fn),
            "tn": int(tn),
            "precision": float(tp / max(1, tp + fp)),
            "recall": float(tp / max(1, tp + fn)),
        }
        print(
            f"  thr={thr:.2f} TP={tp} FP={fp} FN={fn} TN={tn} "
            f"prec={summary['thresholds'][str(thr)]['precision']:.3f} rec={summary['thresholds'][str(thr)]['recall']:.3f}"
        )

    artifact_paths["eval_summary"].write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"[OK] wrote {artifact_paths['eval_summary']}")
    update_training_report(artifact_paths["eval_summary"], train_mode)
    print(f"[OK] wrote {artifact_paths['eval_summary'].parent / 'TRAINING_REPORT.md'}")


if __name__ == "__main__":
    main()
