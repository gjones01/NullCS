"""Read-only measurements for docs/DeepSeekAudit.txt on a frozen CS2CD processed root.

Print JSON to stdout. Does not train, unpickle model files, or update reports.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path

os.environ.setdefault("POLARS_MAX_THREADS", "2")
import polars as pl


PAIR = ["demo_id", "round_num", "attacker_steamid", "victim_steamid"]
PLAYER = ["demo_id", "attacker_steamid"]


def exposure(groups: pl.DataFrame) -> dict:
    if groups.is_empty():
        return {"keys": 0}
    total, union = groups["total"], groups["union"]
    return {
        "keys": len(groups),
        "overlapping_keys": int((total > union).sum()),
        "max_windows": groups["n"].max(),
        "sum_ticks": total.sum(),
        "union_ticks": union.sum(),
        "ratio_of_sums": total.sum() / union.sum(),
        "mean_ratio_to_union": (total / union).mean(),
        "mean_ratio_to_bounding_span": (total / groups["span"]).mean(),
        "max_ratio_to_union": (total / union).max(),
    }


def windows(root: Path) -> dict:
    paths = sorted((root / "demos").glob("CS2CD*/encounters.parquet"))
    interval = PAIR + ["start_tick", "end_tick"]
    columns = interval + ["damage_count", "damage_total", "visible_ratio", "exposure_duration"]
    # One historical parquet has only the schema, with Null-typed columns.
    df = pl.concat([pl.read_parquet(p, columns=columns) for p in paths], how="vertical_relaxed")
    start, stop = pl.col("start_tick"), pl.col("end_tick") + 1
    if df.select(interval).null_count().sum_horizontal().item() or df.filter(stop <= start).height:
        raise ValueError("Missing key, missing tick or invalid encounter interval")
    df = df.sort(interval).with_columns(previous_stop=stop.cum_max().shift().over(PAIR))
    # Only count ticks beyond the rightmost previous endpoint. Disjoint fights
    # contribute separate intervals even if they share a match/round/player pair.
    added = (stop - pl.max_horizontal(start, pl.col("previous_stop"))).clip(lower_bound=0)
    grouped = df.group_by(PAIR).agg(
        n=pl.len(),
        total=(stop - start).sum(),
        union=added.sum(),
        span=stop.max() - start.min(),
    )
    return {
        "tables": len(paths),
        "represented_demos": df["demo_id"].n_unique(),
        "rows": df.height,
        "repeated_exact_intervals": df.height - df.n_unique(interval),
        "duration_mismatches": df.filter(~pl.col("exposure_duration").eq_missing(stop - start)).height,
        "damage_total_equals_count": df.filter(pl.col("damage_total") == pl.col("damage_count")).height,
        "max_damage_count": df["damage_count"].max(),
        "visible_ratio_one": df.filter(pl.col("visible_ratio") == 1).height,
        "all": exposure(grouped),
        "multiple": exposure(grouped.filter(pl.col("n") > 1)),
    }


def player_stats(df: pl.DataFrame) -> dict:
    # The percentile denominator excludes missing evidence, even for players
    # who otherwise passed the five-kill cutoff.
    rate = pl.col("long_range_fast_rt_rate_4")
    n = rate.count().over("demo_id")
    expected = pl.when(rate.is_not_null()).then(0.5 + 0.5 / n)
    pct = pl.col("long_fast_rt_pct")
    prefire = pl.col("prefire_long_range_rate")
    return {
        "rows": df.height,
        "equal_damage_means": df.filter(pl.col("enc_damage_total_mean") == pl.col("enc_damage_count_mean")).height,
        "max_damage_mean": df["enc_damage_total_mean"].max(),
        "zero_long_range_kills": df.filter(pl.col("long_range_kills_with_rt") == 0).height,
        "both_fast_rates_half": df.filter((rate == 0.5) & (pl.col("long_range_fast_rt_rate") == 0.5)).height,
        "null_fast_pct": df["long_fast_rt_pct"].null_count(),
        "min_fast_pct": df["long_fast_rt_pct"].min(),
        "max_fast_pct": df["long_fast_rt_pct"].max(),
        "tie_formula_mismatches": df.filter(~pct.eq_missing(expected)).height,
        "prefire_rate_equals_inverse_count": df.filter((prefire - 1 / (pl.col("n_kills") + 2)).abs() < 1e-12).height,
    }


def reasons(path: Path) -> dict:
    cols = ["top_reasons", "long_range_kills_with_rt"]
    ranked = pl.read_csv(path, columns=cols)
    severity = Counter()
    unsupported = 0
    for raw, count in ranked.select(cols).iter_rows():
        for reason in json.loads(raw or "[]"):
            if reason["title"] == "High long-range fast-RT percentile":
                severity[reason["severity"]] += 1
                unsupported += int(count == 0)
                break
    return {"rows": ranked.height, "long_reason": sum(severity.values()),
            "zero_evidence": unsupported, "severity": severity}


def splits(path: Path) -> dict:
    model = path.read_bytes()
    learner = json.loads(model)["learner"]
    names = learner["feature_names"]
    counts = Counter(
        names[i]
        for tree in learner["gradient_booster"]["model"]["trees"]
        for i, child in zip(tree["split_indices"], tree["left_children"], strict=True)
        if child >= 0
    )
    return {
        "sha256": hashlib.sha256(model).hexdigest(),
        "feature_count": len(names),
        "splits": {k: v for k, v in counts.items() if "long" in k or "damage_total" in k or "visible_ratio" in k},
    }


def compare_stack(players: pl.DataFrame, other: Path) -> dict:
    features = [c for c in players.columns if c.startswith("enn_")]
    cols = PLAYER + features
    pairs = players.select(cols).join(pl.read_parquet(other, columns=cols), on=PLAYER, validate="1:1")
    diff = [~pl.col(k).eq_missing(pl.col(k + "_right")) for k in features]
    return {
        "joined": pairs.height,
        "columns": len(features),
        "any_enn_difference": pairs.filter(pl.any_horizontal(diff)).height,
        "mean_score_abs_difference": (pairs["enn_score_mean"] - pairs["enn_score_mean_right"]).abs().mean(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--processed", type=Path, default=Path(__file__).resolve().parents[1] / "data/processed")
    root = parser.parse_args().processed
    reports = root / "reports"
    players = pl.read_parquet(root / "player_features_cs2cd.parquet")
    print(json.dumps({
        "windows": windows(root),
        "players": player_stats(players),
        "ranked_oof": reasons(reports / "ranked_player_demo_suspicion_oof_cs2cd.csv"),
        "model": splits(root / "models/xgb_player_level_cs2cd.json"),
        "training_vs_nn_export": compare_stack(players, root / "encounter_nn_cs2cd_player_features.parquet"),
        "training_vs_xgb_oof": compare_stack(players, reports / "player_oof_predictions_cs2cd.parquet"),
    }, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
