"""Units and eligibility shared by training and single-demo scoring."""
import json
from pathlib import Path

import pandas as pd

MISSING_ATTACKERS = ("", "nan", "none", "0", "<na>", "null")
MIN_KILLS = 5
MIN_PLAYERS = 8
METRES_PER_UNIT = 0.0254
LONG_RANGE_METRES = 1500 * METRES_PER_UNIT
LEGACY_THRESHOLD = 1500.0


def model_distance_threshold(model_path: Path) -> float:
    # Pre-fix trees split on derived long-range ranks and smoothed rates.
    manifest = model_path.with_name(f"{model_path.stem}_training_manifest.json")
    if not manifest.exists():
        return LEGACY_THRESHOLD
    summary = json.loads(manifest.read_text(encoding="utf-8")).get("aggregate_summary") or {}
    return float(summary.get("filters", {}).get("long_range_metres", LEGACY_THRESHOLD))


def eligible_players(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.loc[(frame["n_players"] >= MIN_PLAYERS) & (frame["n_kills_with_rt"] >= MIN_KILLS)].copy()


def inference_eligibility(kills: pd.DataFrame, players: pd.DataFrame) -> dict:
    ids = kills["attacker_steamid"].astype(str).str.strip()
    valid = ~ids.str.lower().isin(MISSING_ATTACKERS)
    counts = kills.loc[valid, "rt_ticks"].groupby(ids[valid]).count()
    dropped = counts.index.difference(players["attacker_steamid"].unique()).tolist()
    return dict(n_players=len(counts), min_players=MIN_PLAYERS, min_kills_with_rt=MIN_KILLS,
                dropped_players=[dict(attacker_steamid=str(sid), kills_with_rt=int(counts[sid])) for sid in dropped])
