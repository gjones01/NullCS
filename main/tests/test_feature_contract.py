from pathlib import Path

import pandas as pd
import pytest

MAIN_ROOT = Path(__file__).resolve().parents[1]
CONTRACT = MAIN_ROOT / "data" / "processed" / "models" / "xgb_player_level_cs2cd_features.txt"
TABLE = MAIN_ROOT / "data" / "processed" / "player_features_cs2cd.parquet"

# Features measured as constant (or fully missing) on 2026-12-07. They are kept
# only because the shipped model contract names them; every entry is a defect
# already recorded in the audit (no line-of-sight in the CS2CD builder, the
# terrorist/t side mismatch, metre-vs-unit kill distance). The assertion is a
# subset check, so fixing a feature does not fail this test - adding a new dead
# feature does.
KNOWN_DEAD = {
    "enc_side_balance",
    "enc_t_n",
    "enc_visible_ratio_mean",
    "enc_visible_ratio_median",
    "enc_visible_ratio_p10",
    "enc_visible_ratio_p90",
    "enc_visible_ratio_std",
    "long_fast_rt_z",
    "long_range_fast_rt_rate",
    "long_range_fast_rt_rate_4",
    "long_range_kills_with_rt",
}

pytestmark = pytest.mark.skipif(
    not (CONTRACT.exists() and TABLE.exists()),
    reason="processed feature table or contract missing",
)


@pytest.fixture(scope="module")
def features() -> list[str]:
    return [line.strip() for line in CONTRACT.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture(scope="module")
def table() -> pd.DataFrame:
    return pd.read_parquet(TABLE)


def test_every_contract_feature_exists(features, table):
    assert features, "empty feature contract"
    missing = [name for name in features if name not in table.columns]
    assert not missing, f"contract features absent from the table: {missing[:10]}"


def test_no_new_constant_features(features, table):
    constant = {name for name in features if table[name].nunique(dropna=True) <= 1}
    assert constant <= KNOWN_DEAD, f"new constant features (not in the documented allowlist): {sorted(constant - KNOWN_DEAD)}"


def test_no_new_fully_missing_features(features, table):
    missing = {name for name in features if table[name].isna().mean() > 0.99}
    assert missing <= {"long_fast_rt_z"}, f"new fully missing features: {sorted(missing)}"


def test_frozen_cs2cd_snapshot():
    import hashlib
    assert hashlib.sha256(TABLE.read_bytes()).hexdigest() == "de13fd65a7acf7a81ea0e517ad41ec17c1531754b1e37510c70a1912b9ac9fc6"


def test_identity_is_scoped_to_demo(table):
    pro = table.demo_id.str.startswith("CS2CD_PROLEGIT_")
    assert table.loc[pro, "attacker_steamid"].str.fullmatch("[0-9]{17}").all()
    assert table.loc[~pro, "attacker_steamid"].str.fullmatch("Player_[0-9]+").all()
    assert not table.duplicated(["demo_id", "attacker_steamid"]).any()
