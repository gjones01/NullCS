"""Real, tiny CPU exercises of the two-level grouped learner and its artifacts."""
import json
import sys
from argparse import Namespace

import numpy as np
import pandas as pd
import pytest
import torch

from scripts import calibrate_model as calibration
from scripts import evaluate_xgb_gridcv as evaluate
from scripts import nested_xgb
from scripts import train_encounter_nn as nn
from scripts import train_xgb_gridcv as train
from scripts.encounter_stack import EncounterStack, stack_manifest
from src.utils.feature_contract import LONG_RANGE_METRES, artifact_digest
from src.utils.scoring import load_calibrator
from src.utils.training_mode import (
    model_artifact_paths, player_features_path, player_features_summary_path, report_artifact_paths,
)


@pytest.fixture
def cohort(tmp_path, monkeypatch):
    threads = torch.get_num_threads()
    torch.set_num_threads(1)
    for module in (nn, evaluate, train, calibration):
        monkeypatch.setattr(module, "PROCESSED_ROOT", tmp_path)
        monkeypatch.setattr(module, "MODELS_ROOT", tmp_path / "models")
        if hasattr(module, "REPORTS_ROOT"):
            monkeypatch.setattr(module, "REPORTS_ROOT", tmp_path / "reports")
    monkeypatch.setattr(nn, "DEMOS_ROOT", tmp_path / "demos")
    monkeypatch.setattr(nn, "CHEATER_CSV", tmp_path / "unused.csv")
    rows = []
    for i in range(15):
        demo = f"CS2CD_example_{i:02d}"
        path = nn.DEMOS_ROOT / demo
        path.mkdir(parents=True)
        df = pd.DataFrame(dict(
            demo_id=demo, attacker_steamid=["11", "22"], victim_steamid=["22", "11"],
            attacker_name=["A", "B"], map_name="de_fixture", label=[0, 1],
            round_num=1, start_tick=12, end_tick=22, encounter_version=2,
            distance_mean=[1000., 600.], visible_ratio=.6, relative_speed_mean=4.,
            ended_in_kill_within_y=[True, False],
        ))
        df.to_parquet(path / "encounters.parquet", index=False)
        rows.append(df[["demo_id", "attacker_steamid", "attacker_name", "map_name", "label"]])
    players = pd.concat(rows, ignore_index=True).assign(n_kills_with_rt=6, n_players=8, rt_n=6)
    encounters = nn._load_labeled_encounters("cs2cd")
    columns = nn.temporal_channel_columns()
    raw = np.random.default_rng(42).normal(size=(len(encounters), len(columns), 8)).astype("float32")
    nn._save_temporal_cache(encounters, "cs2cd", 8, columns, raw)
    try:
        yield players, encounters, columns, raw
    finally:
        torch.set_num_threads(threads)


def test_held_out_labels_cannot_affect_nn_or_split_checkpoints(cohort, tmp_path):
    players, encounters, columns, raw = cohort
    X = players[["rt_n"]].assign(enn_score_mean=-100.0)
    fit, hold = np.arange(6, 30), np.arange(6)
    args = Namespace(**{**nn.NN_DEFAULTS, "epochs": 1}, device="cpu", pilot_summary=None,
                     seq_len=8, model_type="temporal_cnn")
    stack = EncounterStack(players, encounters, columns, raw, args, tmp_path)
    frame, epochs = stack.frame(X, fit, hold)
    assert epochs == 1
    assert frame.enn_score_mean.between(0, 1).all()
    assert (X.enn_score_mean == -100).all()
    with pytest.raises(ValueError, match="overlap"):
        stack.frame(X, fit, np.array([6]))
    with pytest.raises(ValueError, match="split-specific"):
        nested_xgb.nested_predictions(X, players.label.values, players.demo_id.values, None, 1, "cpu")
    players.loc[hold, "label"] = 1 - players.loc[hold, "label"]
    with pytest.raises(ValueError, match="labels"):
        EncounterStack(players, encounters, columns, raw, args)
    encounters.loc[hold, "label"] = players.loc[hold, "label"]
    changed = EncounterStack(players, encounters, columns, raw, args, tmp_path)
    assert stack.checkpoint_dir != changed.checkpoint_dir
    repeated, _ = changed.frame(X, fit, hold)
    pd.testing.assert_frame_equal(frame, repeated, check_exact=True)
    encounters.loc[0, "end_tick"] += 1
    assert nn._load_temporal_cache(encounters, "cs2cd", 8, columns) is None


def test_nested_cnn_xgb_training_evaluation_and_calibration(cohort, tmp_path, monkeypatch):
    mode = "cs2cd"
    players, _, _, _ = cohort
    def run(module, *args):
        monkeypatch.setattr(sys, "argv", [module.__name__, "--train-data", mode, *map(str, args)])
        module.main()

    # Only the raw sequence extraction is replaced by the tiny cache above.
    run(nn, "--epochs", 1, "--seq-len", 8)
    nn_files = nn.encounter_model_artifacts(nn.MODELS_ROOT, mode)
    table = player_features_path(tmp_path, mode)
    scores = pd.read_parquet(nn.encounter_player_feature_path(tmp_path, mode))
    players.merge(scores, on=["demo_id", "attacker_steamid"]).to_parquet(table, index=False)
    summary = dict(train_data_mode=mode, table_sha256=artifact_digest(table),
                   filters=dict(feature_contract_version=2, long_range_metres=LONG_RANGE_METRES),
                   encounter_manifest_sha256=artifact_digest(nn_files["manifest"]))
    player_features_summary_path(tmp_path, mode).write_text(json.dumps(summary))
    files = model_artifact_paths(nn.MODELS_ROOT, mode)
    files["features"].write_text("rt_n\nenn_score_mean\nenn_score_max", encoding="utf8")
    reports = report_artifact_paths(nn.REPORTS_ROOT, mode)
    def tiny_grid():
        return dict(n_estimators=[2], max_depth=[2], min_child_weight=[1])
    for target in (nested_xgb, train):
        monkeypatch.setattr(target, "search_space", tiny_grid)
    checkpoints = tmp_path / "resume"
    common = ["--xgb-jobs", "1", "--checkpoint-dir", checkpoints]
    run(train, *common, "--random-iters", 1)
    assert len(list((checkpoints / "encounter").rglob("*.npz"))) == 5
    run(evaluate, *common, "--candidates", 1, "--write-oof-parquet")
    assert len(list((checkpoints / "encounter").rglob("*.npz"))) == 20
    eval_report = json.loads(files["eval_summary"].read_text())
    assert eval_report["stack_evaluation"] == "nested"
    assert [f["nn_refit_epochs"] for f in eval_report["folds"]] == [1] * 5
    oof = pd.read_parquet(reports["player_oof_parquet"])
    assert oof.groupby("demo_id").fold_id.nunique().eq(1).all()
    assert oof.fold_id.nunique() == 5 and len(oof) == len(players)
    assert oof.proba_raw_oof.between(0, 1).all()
    assert not np.allclose(oof.enn_score_mean, scores.enn_score_mean)
    with pytest.raises(ValueError, match="Both CSV and Parquet"):
        run(calibration)
    run(calibration, "--oof-path", reports["player_oof_parquet"])
    assert load_calibrator(model_path=files["model"])["method"] == "sigmoid"
    run(evaluate, *common, "--candidates", 1, "--conditional-stack")
    assert eval_report == json.loads(files["eval_summary"].read_text())
    conditional = nn.REPORTS_ROOT / "conditional" / reports["player_oof_csv"].name
    with pytest.raises(ValueError, match="grouped OOF"):
        run(calibration, "--oof-path", conditional)
    nn_files["preproc"].write_bytes(b"mismatch")
    with pytest.raises(ValueError, match="preproc"):
        stack_manifest(tmp_path, mode, summary, final_training=True)


def test_fold_local_shrinkage_ignores_held_measurements_and_masked_rt(monkeypatch):
    groups = np.repeat(np.arange(15), 2)
    y = np.tile([0, 1], 15)
    players = pd.DataFrame(dict(n_kills=10, rt_n=10, rt_median=groups + 1., dist_median=groups + 2.))
    players.loc[0, "rt_n"] = 6
    players.loc[1, "rt_median"] = np.nan
    X = pd.DataFrame(dict(rt_median_shrunk=-1., dist_median_shrunk=-2.), index=players.index)
    assert nested_xgb.shrinkage_inputs(players, {}, X.columns) == {}
    summary = {"filters": {"feature_contract_version": 2}}
    inputs = nested_xgb.shrinkage_inputs(players, summary, X.columns)
    empty, _ = nested_xgb.split_frame(X, np.array([0, 1]), np.array([2]), shrinkage=inputs)
    assert empty.rt_median_shrunk.iloc[:3].eq(0).all()
    assert empty.dist_median_shrunk.iloc[2] == pytest.approx(2.5)

    calls = []
    def check_fit(matrix, labels, fit, *args):
        calls.append(len(fit))
        rt = players.rt_median.where(players.rt_n >= 8)
        expected = ((rt + rt.iloc[fit].median()) / 2).fillna(0)
        np.testing.assert_allclose(matrix.rt_median_shrunk.iloc[fit], expected.iloc[fit])
        dist = players.dist_median
        expected_dist = (dist + dist.iloc[fit].median()) / 2
        def predict(frame):
            np.testing.assert_allclose(frame.rt_median_shrunk, expected.iloc[frame.index])
            np.testing.assert_allclose(frame.dist_median_shrunk, expected_dist.iloc[frame.index])
            p = frame.dist_median_shrunk.to_numpy() / 20
            return np.column_stack([1 - p, p])
        return Namespace(predict_proba=predict)
    monkeypatch.setattr(nested_xgb, "fit_candidate", check_fit)
    held = X.copy()
    raw, _, _, _ = nested_xgb.nested_predictions(
        X, y, groups, None, 1, "cpu", candidates=1, held_out_features=held, shrinkage=inputs,
    )
    assert calls.count(16) == 15 and calls.count(24) == 5
    np.testing.assert_allclose(held.dist_median_shrunk, 20 * raw)
    assert X.dist_median_shrunk.eq(-2).all()
