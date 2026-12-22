"""Review and bootstrap paths must respect timing and visibility evidence."""

import numpy as np
import pandas as pd
import pytest

from src.features.aggregate_player_features import aggregate_kill_and_encounter_frames
from src.utils.behavioral_context import build_demo_interpretations, build_demo_player_summary, interpretation_from_summary
from src.utils.bootstrap_demo_ci import _aggregate_one_player_from_events


def _kills(sid="111"):
    return pd.DataFrame({
        "demo_id": "TEST_match", "map_name": "de_test", "attacker_steamid": sid,
        "attacker_name": sid, "label": 0, "victim_steamid": "v", "round_num": 2,
        "rt_ticks": [-2, 4, 10, np.nan, 1, 3, 5, 8, 9, 1],
        "distance": [38.1, 39, 42, 90, np.inf, 38, 37, 31, 12, 1],
        "kill_tick": range(10), "weapon": "ak47", "headshot": False,
        "is_micropeek_4": False, "is_thrusmoke": False,
    })


def test_summary_derives_metres_from_finite_timed_kills_and_centers_ties():
    kills = pd.concat([_kills(), _kills("222"), _kills("333").assign(distance=15)], ignore_index=True)
    # An older cached flag must never override the measurements.
    summary = build_demo_player_summary(kills.assign(is_long_range_fast_rt_4=True))
    assert summary["long_range_kills_with_rt"].tolist() == [3, 3, 0]
    assert summary["long_range_fast_rt_rate_4"].iloc[0] == pytest.approx(3 / 5)
    assert summary["long_fast_rt_pct"].iloc[:2].tolist() == [0.5, 0.5]
    assert pd.isna(summary["long_fast_rt_pct"].iloc[2])


@pytest.mark.parametrize("visibility", [[1.0] * 3, [np.nan] * 3])
def test_unobserved_visibility_has_no_precision_or_breadth(visibility):
    encounters = pd.DataFrame({
        "demo_id": "TEST_match", "attacker_steamid": "111", "visible_ratio": visibility,
    })
    row = build_demo_player_summary(_kills(), encounters).iloc[0]
    for key in ("visible_ratio_median", "low_visibility_encounter_rate", "low_visibility_kill_end_rate",
                "low_visibility_pct", "low_vis_precision_retention", "low_vis_precision_pct"):
        assert pd.isna(row[key])
    metrics = interpretation_from_summary(row)["durability"]["metrics"]
    assert next(m for m in metrics if m["key"] == "visibility")["value"] is None


def test_partial_visibility_only_counts_observed_windows():
    encounters = pd.DataFrame({
        "demo_id": "TEST_match", "attacker_steamid": "111", "visible_ratio": [0.2, np.nan, 1.0],
        "ended_in_kill_within_y": [True, False, False],
    })
    row = build_demo_player_summary(_kills(), encounters).iloc[0]
    assert row["low_visibility_encounter_rate"] == 0.5
    assert row["low_visibility_kill_end_rate"] == pytest.approx(2 / 3)


def test_historical_lobby_columns_cannot_replace_recomputed_context():
    ranked = _kills()[["demo_id", "attacker_steamid"]].iloc[:1]
    historical = ranked.assign(long_range_kills_with_rt=0, long_fast_rt_pct=1.0, rt_n=0, n_kills=0)
    assert build_demo_interpretations(historical, _kills()) == build_demo_interpretations(ranked, _kills())


def test_bootstrap_respects_version_independently_of_distance():
    events = _kills().assign(distance=15)
    base = events.iloc[0].copy()
    modern = _aggregate_one_player_from_events(events, "TEST_match", base).iloc[0]
    for key in ("prefire_long_range_rate", "long_range_fast_rt_rate", "long_range_fast_rt_rate_4",
                "long_fast_rt_pct", "prefire_long_range_pct", "long_fast_rt_z", "prefire_long_range_z"):
        assert pd.isna(modern[key])
    legacy = _aggregate_one_player_from_events(events, "TEST_match", base, feature_version=1).iloc[0]
    assert legacy["long_range_fast_rt_rate_4"] == 0.5
    assert legacy["prefire_long_range_rate"] == pytest.approx(1 / 12)
    assert "long_fast_rt_pct" not in legacy.index


def test_bootstrap_matches_training_rates_for_timed_distant_kills():
    events = _kills()
    actual = _aggregate_one_player_from_events(events, "TEST_match", events.iloc[0]).iloc[0]
    expected = aggregate_kill_and_encounter_frames(events).iloc[0]
    for key in ("long_range_kills_with_rt", "long_range_fast_rt_rate", "long_range_fast_rt_rate_4",
                "prefire_long_range_rate"):
        assert actual[key] == pytest.approx(expected[key])
