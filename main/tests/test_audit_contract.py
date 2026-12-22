"""Keep corrected evidence separate from the frozen desktop model's inputs."""
import json

import numpy as np
import pandas as pd
import polars as pl
import pytest

from scripts.export_review_bundle import _player_row
from src.features.aggregate_player_features import SHRINKAGE_COLUMNS, aggregate_kill_and_encounter_frames
from src.models.encounter_nn import encounter_model_artifacts
from src.utils.feature_contract import (
    LEGACY_THRESHOLD,
    LONG_RANGE_REASON,
    artifact_digest,
    encounter_version,
    model_feature_settings,
)
from src.utils.scoring import load_calibrator, top_signal_titles
from ui.api.desktop_result import read_result


def _kills(player="1"):
    return pd.DataFrame({
        "demo_id": "TEST_a", "map_name": "de_test", "label": 0,
        "attacker_steamid": player, "attacker_name": player,
        "victim_steamid": "v", "weapon": "ak47", "kill_tick": np.arange(12) * 100,
        "round_num": np.arange(12), "headshot": False, "is_thrusmoke": False,
        "is_micropeek_4": False,
        "distance": [38.1, 39, 40, 38.09, np.inf, np.nan, 45, 46, 3, 5, 10, 20],
        "rt_ticks": [-2, 6, 10, -3, -2, -2, np.inf, np.nan, 2, 3, 4, 5],
    })


@pytest.mark.parametrize("count", [1, 3, 10])
def test_only_timed_long_kills_contribute_and_ties_are_neutral(count):
    kills = pd.concat([_kills(str(i)) for i in range(count)] + [_kills("near").assign(distance=3)])
    players = aggregate_kill_and_encounter_frames(pl.from_pandas(kills, nan_to_null=False)).set_index("attacker_steamid")
    near = players.loc["near"]
    assert near.long_range_kills_with_rt == 0
    assert near[["prefire_long_range_rate", "long_range_fast_rt_rate", "long_range_fast_rt_rate_4",
                 "long_fast_rt_pct", "prefire_long_range_pct"]].isna().all()
    for _, row in players.drop("near").iterrows():
        assert row.long_range_kills_with_rt == 3
        assert row.prefire_long_range_rate == pytest.approx(2 / 5)
        assert row.long_range_fast_rt_rate == pytest.approx(3 / 5)
        assert row.long_range_fast_rt_rate_4 == pytest.approx(2 / 5)
        assert row.long_fast_rt_pct == row.prefire_long_range_pct == pytest.approx(0.5)
        assert LONG_RANGE_REASON not in [r["title"] for r in top_signal_titles(row, top_k=5)]


def test_legacy_inputs_preserved_while_unsupported_reasons_are_hidden():
    kills = pd.concat([_kills("1"), _kills("2")]).assign(distance=45, rt_ticks=1)
    players = aggregate_kill_and_encounter_frames(kills, feature_version=1, long_range_metres=LEGACY_THRESHOLD)
    row = players.iloc[0].copy()
    assert row.long_range_kills_with_rt == 0
    assert row.long_range_fast_rt_rate_4 == 0.5
    assert row.prefire_long_range_rate == pytest.approx(1 / 14)
    assert row.long_fast_rt_pct == 0.75
    assert LONG_RANGE_REASON not in [r["title"] for r in top_signal_titles(row, top_k=5)]
    keep = {"title": "High headshot percentile", "severity": "low"}
    row["top_reasons"] = json.dumps([{"title": LONG_RANGE_REASON, "severity": "medium"}, keep])
    exported = _player_row(row, "proba_cheater_infer", None)
    assert exported["top_reasons"] == [keep]
    assert exported["features_summary"]["long_range_fast_rt_rate_4"] is None
    row["long_range_kills_with_rt"] = 2
    assert LONG_RANGE_REASON in [r["title"] for r in top_signal_titles(row, top_k=5)]


def test_unknown_hp_and_visibility_do_not_add_negative_trials():
    kills = _kills().assign(distance=20, rt_ticks=3)
    keys = ["demo_id", "map_name", "label", "attacker_steamid", "attacker_name"]
    encounters = kills[keys].iloc[:3].assign(
        encounter_version=2, start_tick=[0, 100, 200], damage_total=[100, np.nan, 20],
        damage_count=[1, 2, 1], visible_ratio=np.nan,
        ended_in_kill_within_y=True, shot_before_aim_acquire=False,
    )
    row = aggregate_kill_and_encounter_frames(kills, encounters).iloc[0]
    assert row.enc_damage_total_mean == 60
    assert row.enc_damage_total_low_rate == row.enc_damage_total_high_rate == 0.5
    assert row[["enc_visible_ratio_low_rate", "enc_visible_ratio_high_rate",
                "enc_low_vis_kill_pressure", "enc_low_vis_preacquire_pressure",
                "enc_low_vis_precision_retention"]].isna().all()
    unknown = aggregate_kill_and_encounter_frames(kills, encounters.assign(damage_total=np.nan)).iloc[0]
    assert pd.isna(unknown.enc_damage_total_low_rate) and pd.isna(unknown.enc_damage_total_high_rate)


@pytest.mark.parametrize("frame", [pd.DataFrame, pl.DataFrame])
def test_encounter_version_rejects_mixed_or_unknown_units(frame):
    assert encounter_version(frame({"damage_total": [1]})) == 1
    assert encounter_version(frame({"encounter_version": [2, 2]})) == 2
    for versions in ([1, 2], [None, 2], [3]):
        with pytest.raises(ValueError):
            encounter_version(frame({"encounter_version": versions}))


def _training_manifest(root, **fields):
    summary = {"filters": {"feature_contract_version": 2, "long_range_metres": 38.1}, **fields}
    manifest = {"aggregate_summary": summary}
    for key, name in (("model_sha256", "xgb.json"), ("feature_list_sha256", "xgb_features.txt")):
        if (root / name).exists():
            manifest[key] = artifact_digest(root / name)
    (root / "xgb_training_manifest.json").write_text(json.dumps(manifest))


def test_distance_does_not_select_window_semantics(tmp_path):
    model = tmp_path / "xgb.json"
    assert model_feature_settings(model) == (1, 1500)
    _training_manifest(tmp_path, filters={"long_range_metres": 38.1})
    assert model_feature_settings(model) == (1, 38.1)
    _training_manifest(tmp_path)
    assert model_feature_settings(model) == (2, 38.1)
    for version, distance in ((2, 1500), (3, 38.1), (1, 0)):
        _training_manifest(tmp_path, filters={"feature_contract_version": version, "long_range_metres": distance})
        with pytest.raises(ValueError):
            model_feature_settings(model)


def test_v2_rejects_stale_calibration_before_loading(tmp_path):
    model = tmp_path / "xgb.json"
    model.write_text("model")
    _training_manifest(tmp_path)
    calibration = tmp_path / "xgb_calibration.pkl"
    calibration.write_bytes(b"original")
    (tmp_path / "xgb_calibration_summary.json").write_text(json.dumps({
        "model_sha256": artifact_digest(model), "calibration_sha256": artifact_digest(calibration),
    }))
    calibration.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="Calibration"):
        load_calibrator(model_path=model)


def test_v2_serving_requires_the_trained_encounter_stack(tmp_path):
    from scripts.run_infer_pipeline import _validated_v2_inputs

    model = tmp_path / "xgb.json"
    model.write_text("model")
    features = tmp_path / "xgb_features.txt"
    features.write_text("enn_score_mean\n")
    files = encounter_model_artifacts(tmp_path, "cs2cd")
    digests = {}
    for key in ("model", "features", "preproc"):
        files[key].write_text(key)
        digests[key] = artifact_digest(files[key])
    files["manifest"].write_text(json.dumps({"encounter_version": 2, "artifacts_sha256": digests}))
    refs = {key: 3.5 for key in SHRINKAGE_COLUMNS}
    _training_manifest(tmp_path, shrinkage_references=refs, encounter_manifest_sha256=artifact_digest(files["manifest"]))
    assert _validated_v2_inputs(model, features, tmp_path, "cs2cd") == refs
    for artifact in (model, features):
        original = artifact.read_bytes()
        artifact.write_bytes(b"replacement")
        with pytest.raises(ValueError, match="Model or feature list"):
            _validated_v2_inputs(model, features, tmp_path, "cs2cd")
        artifact.write_bytes(original)
    files["preproc"].write_text("other preprocessing")
    with pytest.raises(ValueError, match="preproc"):
        _validated_v2_inputs(model, features, tmp_path, "cs2cd")
    files["manifest"].write_text("{}")
    with pytest.raises(ValueError, match="manifest"):
        _validated_v2_inputs(model, features, tmp_path, "cs2cd")


def test_desktop_identifies_frozen_reports_without_rescoring(tmp_path):
    pd.DataFrame([dict(demo_id="TEST_a", map_name="de_test", attacker_steamid="76561198000000001",
                       risk=0.1, proba_cheater_infer=0.2)]).to_csv(tmp_path / "ranked_players_infer.csv", index=False)
    (tmp_path / "debug_score_trace.json").write_text("{}")
    for fields, expected in (({}, 1), ({"feature_contract_version": 2}, 2)):
        (tmp_path / "infer_manifest.json").write_text(json.dumps({"demo_id": "TEST_a", **fields}))
        result = read_result(tmp_path, "TEST_a", "game.dem")
        assert result["feature_contract_version"] == expected
        assert any("historical hit windows" in w for w in result["warnings"]) == (expected == 1)
        assert result["players"][0]["review_score"] == 0.1


def test_inference_selects_contract_from_model_override(tmp_path, monkeypatch):
    from scripts.run_infer_pipeline import _selected_train_mode

    for stem in ("override", "explicit"):
        (tmp_path / f"{stem}.json").write_text("{}")
        (tmp_path / f"{stem}_features.txt").write_text("rt_n")
    monkeypatch.setenv("NULLCS_MODEL_ARTIFACT", "override.json")
    assert _selected_train_mode(tmp_path, None)[0].name == "override.json"
    assert _selected_train_mode(tmp_path, "explicit.json")[0].name == "explicit.json"


def test_no_low_visibility_nn_mean_without_observations():
    from src.models.encounter_nn import aggregate_encounter_scores

    rows = pd.DataFrame(dict(demo_id=["a"], attacker_steamid=["1"], encounter_version=[2],
                             encounter_nn_score=[0.6], encounter_nn_hard=[0.0],
                             encounter_nn_low_vis=[0.0], encounter_nn_kill_end=[1.0]))
    assert pd.isna(aggregate_encounter_scores(rows).iloc[0].enn_low_vis_mean)
    old = aggregate_encounter_scores(rows.drop(columns="encounter_version"))
    assert old.iloc[0].enn_low_vis_mean == pytest.approx(0.6)
