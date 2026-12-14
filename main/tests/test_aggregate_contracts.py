import numpy as np
import pandas as pd

from src.features.aggregate_player_features import (
    aggregate_kill_and_encounter_frames,
)

KEYS = ["demo_id", "attacker_steamid"]


def _kills(demo_id: str, sid: str, label: int, n: int = 10, rt_offset: float = 0.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "demo_id": demo_id,
            "map_name": "de_test",
            "attacker_steamid": sid,
            "attacker_name": sid,
            "label": label,
            "victim_steamid": [f"v{i % 2}" for i in range(n)],
            "weapon": ["ak47"] * n,
            "kill_tick": np.arange(n) * 100 + 10,
            "rt_ticks": np.arange(n, dtype=float) + rt_offset,
            "distance": np.full(n, 500.0),
            "round_num": np.arange(n) % 3,
            "headshot": [i % 2 == 0 for i in range(n)],
            "is_thrusmoke": [False] * n,
            "is_micropeek_4": [False] * n,
        }
    )


def _table() -> pd.DataFrame:
    return pd.concat(
        [
            _kills("CDemo1", "111", 1, rt_offset=1.0),
            _kills("CDemo1", "222", 0, rt_offset=5.0),
            _kills("CDemo2", "333", 0, rt_offset=2.0),
        ],
        ignore_index=True,
    )


def test_label_does_not_change_any_feature():
    base = _table()
    flipped = base.copy()
    flipped["label"] = 1 - flipped["label"]
    left = aggregate_kill_and_encounter_frames(base)
    right = aggregate_kill_and_encounter_frames(flipped)
    left = left.drop(columns=["label"]).sort_values(KEYS).reset_index(drop=True)
    right = right.drop(columns=["label"]).sort_values(KEYS).reset_index(drop=True)
    pd.testing.assert_frame_equal(left, right)


def test_single_demo_matches_multi_demo_when_shrinkage_is_persisted():
    full = _table()
    stats = aggregate_kill_and_encounter_frames(full).attrs["shrinkage_references"]
    assert set(stats) == {"rt_median", "rt_p10", "rt_p90", "dist_median"}
    multi = aggregate_kill_and_encounter_frames(full, shrinkage_references=stats)
    single = aggregate_kill_and_encounter_frames(full[full["demo_id"] == "CDemo1"], shrinkage_references=stats)
    left = multi[multi["demo_id"] == "CDemo1"].sort_values(KEYS).reset_index(drop=True)
    right = single.sort_values(KEYS).reset_index(drop=True)
    common = [c for c in left.columns if c in right.columns]
    pd.testing.assert_frame_equal(left[common], right[common])


def test_without_persisted_stats_single_demo_differs():
    full = _table()
    multi = aggregate_kill_and_encounter_frames(full)
    single = aggregate_kill_and_encounter_frames(full[full["demo_id"] == "CDemo1"])
    left = multi[multi["demo_id"] == "CDemo1"].sort_values(KEYS).reset_index(drop=True)
    right = single.sort_values(KEYS).reset_index(drop=True)
    assert not np.allclose(left["rt_median_shrunk"].to_numpy(), right["rt_median_shrunk"].to_numpy())


def test_distance_boundary_preserves_metres_and_legacy_model():
    from src.utils.feature_contract import LONG_RANGE_METRES, LEGACY_THRESHOLD
    from src.features.aggregate_player_features import build_row

    assert LONG_RANGE_METRES == 38.1
    kills = _kills("test", "p", 0, n=8)
    kills["distance"] = [38.099, 38.1, 38.101, 1, 2, 3, 4, 5]
    row = aggregate_kill_and_encounter_frames(kills).iloc[0]
    assert row.long_range_kills_with_rt == 2
    assert build_row(kills)["long_range_kills_with_rt"] == 2
    assert row.dist_mean == kills.distance.mean()
    legacy = aggregate_kill_and_encounter_frames(kills, long_range_metres=LEGACY_THRESHOLD)
    assert legacy.long_range_kills_with_rt.item() == 0


def test_lobby_filter_counts_attackers_before_dropping_low_support():
    from src.utils.feature_contract import eligible_players, inference_eligibility

    kills = pd.concat([_kills("demo", str(i), 0, n=4 if i == 8 else 5) for i in range(1, 9)])
    ranked = eligible_players(aggregate_kill_and_encounter_frames(kills))
    assert len(ranked) == 7
    assert inference_eligibility(kills, ranked)["dropped_players"] == [
        {"attacker_steamid": "8", "kills_with_rt": 4}]
    smaller = kills[kills.attacker_steamid != "8"]
    smaller = pd.concat([smaller, _kills("demo", "nan", 0)])
    assert eligible_players(aggregate_kill_and_encounter_frames(smaller)).empty
