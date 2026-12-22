from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import sys

import pandas as pd

MAIN_ROOT = Path(__file__).resolve().parents[2]
if str(MAIN_ROOT) not in sys.path:
    sys.path.insert(0, str(MAIN_ROOT))

from src.utils.project_paths import HUGGFACE_DATA_ROOT


DATA_ROOT = HUGGFACE_DATA_ROOT
SPLITS = ("no_cheater_present", "with_cheater_present")


@dataclass
class CS2CDMatch:
    split: str
    match_id: str
    demo_id: str
    ticks_df: pd.DataFrame
    events_json: dict[str, Any]
    map_name: str
    cheater_ids: set[str]
    kills: pd.DataFrame
    damages: pd.DataFrame
    shots: pd.DataFrame
    rounds: pd.DataFrame
    # Parser provenance (patch_version, demo_version_name, demoparser2 version) for
    # demoparser2-backed matches. Empty for CS2CD dataset matches, which are already
    # parsed upstream and never touch a parser. run_infer_pipeline.py stamps this
    # into the per-demo infer artifacts so a stored score can be traced back to the
    # parser + CS2 patch that produced it.
    parser_provenance: dict[str, Any] = field(default_factory=dict)
    # Optional diagnostics, never a model input or a training eligibility rule.
    participant_info: pd.DataFrame = field(default_factory=pd.DataFrame)


def list_match_ids(split: str) -> list[str]:
    root = DATA_ROOT / split
    if not root.exists():
        return []
    ids = [p.stem for p in sorted(root.glob("*.parquet"))]
    return [i for i in ids if (root / f"{i}.json").exists()]


def _read_ticks(split: str, match_id: str) -> pd.DataFrame:
    return pd.read_parquet(DATA_ROOT / split / f"{match_id}.parquet")


def _read_events(split: str, match_id: str) -> dict[str, Any]:
    p = DATA_ROOT / split / f"{match_id}.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"Expected dict JSON at {p}, got {type(obj).__name__}")
    return obj


def _map_name(events_json: dict[str, Any]) -> str:
    info = events_json.get("CSstats_info")
    if isinstance(info, list) and info and isinstance(info[0], dict):
        return str(info[0].get("map", "unknown_map"))
    return "unknown_map"


def _extract_cheaters(events_json: dict[str, Any]) -> set[str]:
    raw = events_json.get("cheaters")
    if not isinstance(raw, list):
        return set()
    out: set[str] = set()
    for row in raw:
        if isinstance(row, dict):
            sid = str(row.get("steamid", "")).strip()
            if sid:
                out.add(sid)
        elif isinstance(row, str):
            sid = row.strip()
            if sid:
                out.add(sid)
    return out


def _round_table(events_json: dict[str, Any]) -> pd.DataFrame:
    starts = events_json.get("round_freeze_end")
    ends = events_json.get("round_officially_ended")

    start_ticks = []
    if isinstance(starts, list):
        for row in starts:
            if isinstance(row, dict) and "tick" in row:
                start_ticks.append(int(row["tick"]))
    end_ticks = []
    if isinstance(ends, list):
        for row in ends:
            if isinstance(row, dict) and "tick" in row:
                end_ticks.append(int(row["tick"]))

    start_ticks = sorted(start_ticks)
    end_ticks = sorted(end_ticks)
    n = max(len(start_ticks), len(end_ticks))
    rows = []
    for i in range(n):
        rows.append(
            {
                "round_num": i + 1,
                "start_tick": start_ticks[i] if i < len(start_ticks) else None,
                "end_tick": end_ticks[i] if i < len(end_ticks) else None,
            }
        )
    return pd.DataFrame(rows)


def _assign_round_num(tick: int, round_starts: list[int]) -> int:
    if not round_starts:
        return 1
    idx = 0
    lo, hi = 0, len(round_starts)
    while lo < hi:
        mid = (lo + hi) // 2
        if round_starts[mid] <= tick:
            lo = mid + 1
        else:
            hi = mid
    idx = max(1, lo)
    return idx


def _kills_table(events_json: dict[str, Any], map_name: str) -> pd.DataFrame:
    rows = events_json.get("player_death")
    if not isinstance(rows, list):
        return pd.DataFrame(
            columns=[
                "kill_tick",
                "round_num",
                "attacker_steamid",
                "victim_steamid",
                "headshot",
                "weapon",
                "distance",
                "is_thrusmoke",
                "map_name",
            ]
        )

    rounds_df = _round_table(events_json)
    round_starts = [int(x) for x in rounds_df["start_tick"].dropna().tolist()] if not rounds_df.empty else []

    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        tick = row.get("tick")
        if tick is None:
            continue
        attacker = str(row.get("attacker_steamid", "")).strip()
        victim = str(row.get("user_steamid", "")).strip()
        if not attacker:
            continue
        out.append(
            {
                "kill_tick": int(tick),
                "round_num": _assign_round_num(int(tick), round_starts),
                "attacker_steamid": attacker,
                "victim_steamid": victim,
                "headshot": bool(row.get("headshot", False)),
                "weapon": str(row.get("weapon", "")),
                "distance": float(row.get("distance", float("nan"))),
                "is_thrusmoke": bool(row.get("thrusmoke", False)),
                "map_name": map_name,
            }
        )
    return pd.DataFrame(out)


def _shots_table(events_json: dict[str, Any]) -> pd.DataFrame:
    rows = events_json.get("weapon_fire")
    if not isinstance(rows, list):
        return pd.DataFrame(columns=["shot_tick", "attacker_steamid", "weapon"])
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        tick = row.get("tick")
        sid = str(row.get("user_steamid", "")).strip()
        weapon = str(row.get("weapon", "")).lower()
        if tick is None or not sid:
            continue
        # Exclude utility "shots" so first-shot logic stays firearm-focused.
        if "grenade" in weapon or weapon in {"weapon_flashbang", "weapon_smokegrenade", "weapon_hegrenade"}:
            continue
        out.append({"shot_tick": int(tick), "attacker_steamid": sid, "weapon": weapon})
    return pd.DataFrame(out)


def attach_health_damage(bullets: pd.DataFrame, hurts: pd.DataFrame) -> pd.DataFrame:
    """Align player_hurt HP to bullet_damage, keeping one row per bullet hit.

    The two streams use the same match-global tick (which determines the round).
    Shotguns can produce several hits for one pair at the very same tick. Only
    the group sum is used, so order inside such a group does not affect features.
    Missing, ambiguous or malformed groups have unknown HP, never guessed damage.
    """
    out = bullets.copy()
    out["dmg_health"] = float("nan")
    required = {"tick", "attacker_steamid", "user_steamid", "dmg_health"}
    if out.empty or hurts.empty or not required.issubset(hurts.columns):
        return out

    # The attacker can also inflict grenade or fire damage on this exact tick.
    if "weapon" in hurts:
        weapon = hurts["weapon"].astype("string").str.strip().str.lower().str.removeprefix("weapon_")
        hurts = hurts[~weapon.str.contains("grenade|inferno|molotov|flashbang|knife|bayonet|decoy", na=False)]
    h = hurts[list(required)].rename(columns={"user_steamid": "victim_steamid"}).copy()
    for col in ("attacker_steamid", "victim_steamid"):
        h[col] = h[col].astype("string").str.strip()
    h["tick"] = pd.to_numeric(h["tick"], errors="coerce")
    h = h.dropna(subset=["tick", "attacker_steamid", "victim_steamid"])
    amount = pd.to_numeric(h["dmg_health"].astype("string"), errors="coerce")
    h["dmg_health"] = amount.where(amount.ge(0) & amount.mod(1).eq(0))

    keys = ["tick", "attacker_steamid", "victim_steamid"]
    groups = h.groupby(keys, sort=False)
    # Reject the entire key if *any* of its records is missing HP. Pairing by
    # occurrence then prevents a many-to-many join from multiplying pellet hits.
    h["_hits"] = groups["dmg_health"].transform("size")
    h["_slot"] = groups.cumcount()
    h = h[h["_hits"] == groups["dmg_health"].transform("count")]
    hits = out.groupby(keys, sort=False)
    left = out[keys].assign(_hits=hits["tick"].transform("size"), _slot=hits.cumcount())
    matched = left.merge(h, how="left", on=[*keys, "_hits", "_slot"], validate="1:1")
    out["dmg_health"] = matched["dmg_health"].to_numpy(dtype=float, na_value=float("nan"))
    return out


def _damages_table(events_json: dict[str, Any]) -> pd.DataFrame:
    rows = events_json.get("bullet_damage")
    if not isinstance(rows, list):
        return pd.DataFrame(
            columns=[
                "tick",
                "round_num",
                "attacker_steamid",
                "victim_steamid",
                "distance",
                "in_air",
                "no_scope",
                "num_penetrations",
                "dmg_health",
                "damage_dir_x",
                "damage_dir_y",
                "damage_dir_z",
            ]
        )

    rounds_df = _round_table(events_json)
    round_starts = [int(x) for x in rounds_df["start_tick"].dropna().tolist()] if not rounds_df.empty else []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        tick = row.get("tick")
        attacker = str(row.get("attacker_steamid", "")).strip()
        victim = str(row.get("victim_steamid", "")).strip()
        if tick is None or not attacker or not victim:
            continue
        out.append(
            {
                "tick": int(tick),
                "round_num": _assign_round_num(int(tick), round_starts),
                "attacker_steamid": attacker,
                "victim_steamid": victim,
                "distance": float(row.get("distance", float("nan"))),
                "in_air": bool(row.get("in_air", False)),
                "no_scope": bool(row.get("no_scope", False)),
                "num_penetrations": int(row.get("num_penetrations", 0) or 0),
                "damage_dir_x": float(row.get("damage_dir_x", float("nan"))),
                "damage_dir_y": float(row.get("damage_dir_y", float("nan"))),
                "damage_dir_z": float(row.get("damage_dir_z", float("nan"))),
            }
        )
    hurts = events_json.get("player_hurt")
    hurt_rows = [r for r in hurts if isinstance(r, dict)] if isinstance(hurts, list) else []
    return attach_health_damage(pd.DataFrame(out), pd.DataFrame(hurt_rows))


def load_match(split: str, match_id: str) -> CS2CDMatch:
    ticks_df = _read_ticks(split, match_id)
    events_json = _read_events(split, match_id)
    map_name = _map_name(events_json)
    cheater_ids = _extract_cheaters(events_json)
    kills = _kills_table(events_json, map_name)
    damages = _damages_table(events_json)
    shots = _shots_table(events_json)
    rounds = _round_table(events_json)
    demo_id = f"CS2CD_{split}_{match_id}"
    return CS2CDMatch(
        split=split,
        match_id=match_id,
        demo_id=demo_id,
        ticks_df=ticks_df,
        events_json=events_json,
        map_name=map_name,
        cheater_ids=cheater_ids,
        kills=kills,
        damages=damages,
        shots=shots,
        rounds=rounds,
    )
