"""Units and eligibility shared by training and single-demo scoring."""
import hashlib
import json
import math
from pathlib import Path

import pandas as pd

MISSING_ATTACKERS = ("", "nan", "none", "0", "<na>", "null")
MIN_KILLS = 5
MIN_PLAYERS = 8
METRES_PER_UNIT = 0.0254
LONG_RANGE_METRES = 1500 * METRES_PER_UNIT
LEGACY_THRESHOLD = 1500.0


FEATURE_CONTRACT_VERSION = 2
ENCOUNTER_VERSION = 2
LONG_RANGE_REASON = "High long-range fast-RT percentile"


def artifact_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def encounter_version(frame) -> int:
    """Pre-audit encounters have no version column. Never mix units in one table."""
    if frame is None or "encounter_version" not in frame.columns:
        return 1
    versions = frame["encounter_version"]
    if len(versions) == 0:
        return ENCOUNTER_VERSION
    values = set(versions.unique().tolist() if isinstance(versions, pd.Series) else versions.unique().to_list())
    if values == {ENCOUNTER_VERSION}:
        return ENCOUNTER_VERSION
    if values == {1}:
        return 1
    raise ValueError(f"Mixed or unsupported encounter versions {values}. Rebuild the entire cohort.")


def model_feature_settings(model_path: Path) -> tuple[int, float]:
    # A previous build could use 38.1 m with event windows. Distance alone
    # cannot distinguish it from a model trained on consolidated encounters.
    manifest_path = model_path.with_name(f"{model_path.stem}_training_manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    summary = manifest.get("aggregate_summary") or {}
    filters = summary.get("filters") or {}
    version = filters.get("feature_contract_version", 1)
    distance = float(filters.get("long_range_metres", LEGACY_THRESHOLD))
    if version not in (1, FEATURE_CONTRACT_VERSION) or not math.isfinite(distance) or distance <= 0:
        raise ValueError("Invalid model feature contract")
    if version == FEATURE_CONTRACT_VERSION and distance != LONG_RANGE_METRES:
        raise ValueError("Feature contract v2 requires the 38.1 metre threshold")
    return version, distance


def model_distance_threshold(model_path: Path) -> float:
    return model_feature_settings(model_path)[1]


def has_long_range_evidence(row) -> bool:
    """Require measured timing support even for records from earlier releases."""
    try:
        n = float(row.get("long_range_kills_with_rt"))
    except (TypeError, ValueError):
        return False
    return math.isfinite(n) and n > 0


def supported_reasons(row, reasons: list[dict]) -> list[dict]:
    measured = has_long_range_evidence(row)
    return [item for item in reasons if isinstance(item, dict) and (measured or item.get("title") != LONG_RANGE_REASON)]


def eligible_players(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.loc[(frame["n_players"] >= MIN_PLAYERS) & (frame["n_kills_with_rt"] >= MIN_KILLS)].copy()


def inference_eligibility(kills: pd.DataFrame, players: pd.DataFrame) -> dict:
    ids = kills["attacker_steamid"].astype(str).str.strip()
    valid = ~ids.str.lower().isin(MISSING_ATTACKERS)
    counts = kills.loc[valid, "rt_ticks"].groupby(ids[valid]).count()
    dropped = counts.index.difference(players["attacker_steamid"].unique()).tolist()
    return dict(n_players=len(counts), min_players=MIN_PLAYERS, min_kills_with_rt=MIN_KILLS,
                dropped_players=[dict(attacker_steamid=str(sid), kills_with_rt=int(counts[sid])) for sid in dropped])
