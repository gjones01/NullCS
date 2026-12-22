"""Use synthetic CS2CD events so the encounter contract is testable without replays."""
import json

import pandas as pd
import pytest

from src.adapters import cs2cd_adapter as cs2cd
from src.features import build_cs2cd_engagement_features as builder


def _events(ticks, hp):
    return {
        "bullet_damage": [
            {"tick": t, "attacker_steamid": "1", "victim_steamid": "2"} for t in ticks
        ],
        "player_hurt": [
            {"tick": t, "attacker_steamid": "1", "user_steamid": "2", "dmg_health": amount, "weapon": "nova"}
            for t, amount in zip(ticks, hp)
        ],
    }


def _match(ticks, hp):
    fatal = ticks[-1]
    events = _events(ticks, hp)
    frames = pd.DataFrame([
        {"tick": t, "steamid": sid, "X": x, "Y": 0, "Z": 0, "yaw": 0, "pitch": 0,
         "is_alive": sid == "1" or t < fatal}
        for t in range(fatal + 1) for sid, x in (("1", 0), ("2", 200))
    ])
    return cs2cd.CS2CDMatch(
        split="test", match_id="1", demo_id="TEST_1", ticks_df=frames, events_json=events,
        map_name="map", cheater_ids=set(), rounds=pd.DataFrame(),
        damages=cs2cd._damages_table(events),
        shots=pd.DataFrame([{"attacker_steamid": "1", "shot_tick": t, "weapon": "nova"}
                            for t in sorted(set(ticks))]),
        kills=pd.DataFrame([{"attacker_steamid": "1", "victim_steamid": "2",
                             "round_num": 1, "kill_tick": fatal, "weapon": "nova"}]),
    )


def test_pellets_and_fatal_hit_count_once_and_frozen_model_retains_legacy_windows():
    match = _match([150, 150, 155, 161], [10, 15, 32, 57])
    kills, current = builder.build_match_outputs(match)
    assert len(current) == 1
    row = current.iloc[0]
    assert row.encounter_version == builder.ENCOUNTER_VERSION
    assert (row.damage_count, row.damage_total, row.shot_count) == (4, 114, 3)
    assert row.end_tick == row.kill_tick == 161
    assert row.ended_in_kill_within_y
    assert row.front_cone_tick_count == row.exposure_duration - 1
    assert pd.isna(row.visible_ratio)

    old_kills, legacy = builder.build_match_outputs(match, legacy_encounters=True)
    pd.testing.assert_frame_equal(kills, old_kills)
    assert "encounter_version" not in legacy
    assert legacy.start_tick.tolist() == [22, 27, 33]
    assert legacy.end_tick.tolist() == [160] * 3
    assert legacy.damage_total.tolist() == legacy.damage_count.tolist() == [3] * 3
    assert legacy.visible_ratio.eq(1).all()


def test_timeout_partitions_continuous_fire_without_leaking_the_kill_backward():
    match = _match([150, 240, 342, 350], [5, 10, 15, 75])
    _, rows = builder.build_match_outputs(match)
    assert rows.damage_count.tolist() == [3, 1]
    assert rows.damage_total.tolist() == [30, 75]
    assert rows.ended_in_kill_within_y.tolist() == [False, True]
    assert rows.end_tick.iloc[0] < rows.start_tick.iloc[1]
    assert (rows.end_tick - rows.start_tick).le(builder.ENCOUNTER_TIMEOUT_TICKS).all()


def test_damage_matching_ignores_utility_and_other_players_on_the_same_tick():
    events = _events([100, 100], [10, 20])
    hit = events["player_hurt"][0]
    events["player_hurt"].extend([
        {**hit, "weapon": "weapon_hegrenade"}, {**hit, "user_steamid": "3"},
        {**hit, "attacker_steamid": "4"}, {**hit, "tick": 101},
    ])
    rows = cs2cd._damages_table(events)
    assert len(rows) == 2
    assert builder._damage_total(rows) == 30


@pytest.mark.parametrize("hp", [[20], [20, 30], [20, 30, None], [20, -1, 30], [20, 1.5, 30]])
def test_partial_missing_or_malformed_hp_is_unknown(hp):
    rows = cs2cd._damages_table(_events([100, 101, 101], hp))
    assert rows.dmg_health.iloc[0] == 20
    assert rows.dmg_health.iloc[1:].isna().all()
    assert pd.isna(builder._damage_total(rows))
    assert builder._damage_total(rows.iloc[:0]) == 0


def test_default_cli_rejects_legacy_and_mismatched_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, "OUT_ROOT", tmp_path)
    monkeypatch.setattr(cs2cd, "list_match_ids", lambda split: ["1"])
    _, folder, kills, encounters, meta = builder._demo_paths("test", "1")
    folder.mkdir()
    kills.touch()
    builder.empty_encounters_df(legacy_encounters=True).to_parquet(encounters)
    with pytest.raises(ValueError, match="stale"):
        builder.process_split("test", None, overwrite=False, workers=1)
    meta.write_text(json.dumps({"encounter_version": builder.ENCOUNTER_VERSION}))
    with pytest.raises(ValueError, match="stale"):
        builder.process_split("test", None, overwrite=False, workers=1)
    assert not builder._current_cache(kills, encounters, meta, overwrite=True)
    builder.empty_encounters_df().to_parquet(encounters)
    assert builder.process_split("test", None, overwrite=False, workers=1) == (0, 1, 0)


def test_older_demo_uses_only_firearm_hurts_when_bullet_stream_is_absent():
    from src.adapters.demoparser2_local import _damage_events

    hurts = pd.DataFrame([
        dict(tick=10, attacker_steamid="1", user_steamid="2", dmg_health=amount, weapon=weapon)
        for weapon, amount in [("nova", 8), ("weapon_nova", 7), ("knife", 90), ("", 10),
                               ("hegrenade", 60), ("inferno", 4), ("planted_c4", 500)]
    ])
    out = _damage_events(pd.DataFrame(), hurts, [1])
    assert out["dmg_health"].tolist() == [8, 7]
    assert out["victim_steamid"].tolist() == ["2", "2"]
    # With a bullet stream, an ambiguous alignment stays unknown.
    bullets = pd.DataFrame([dict(tick=10, attacker_steamid="1", victim_steamid="2")])
    matched = _damage_events(bullets, hurts, [1])
    assert len(matched) == 1 and matched["dmg_health"].isna().all()
    with pytest.raises(ValueError, match="player_hurt"):
        _damage_events(pd.DataFrame(), pd.DataFrame(), [1])
