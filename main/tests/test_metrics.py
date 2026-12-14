import numpy as np
import pandas as pd
import pytest

from src.utils.metrics import (
    cross_fitted_calibration,
    demo_ranking_metrics,
    expected_calibration_error,
)


def _frame() -> pd.DataFrame:
    rows = [
        ("A", "p1", 1, 0.9),
        ("A", "p2", 0, 0.2),
        ("A", "p3", 0, 0.1),
        ("B", "p1", 0, 0.8),
        ("B", "p2", 1, 0.7),
        ("B", "p3", 1, 0.5),
        ("C", "p1", 0, 0.9),
        ("C", "p2", 0, 0.8),
        ("C", "p3", 1, 0.1),
        ("D", "p1", 0, 0.3),
    ]
    return pd.DataFrame(rows, columns=["demo_id", "attacker_steamid", "label", "score"])


def test_ranking_metrics_report_chance_level():
    m = demo_ranking_metrics(_frame(), "score")
    assert m["positive_demos"] == 3
    assert m["top1_rate"] == pytest.approx(1 / 3)
    assert m["top1_random_baseline"] == pytest.approx((1 / 3 + 2 / 3 + 1 / 3) / 3)
    assert m["mrr"] == pytest.approx((1 + 1 / 2 + 1 / 3) / 3)
    assert m["rank_distribution"] == {1: 1, 2: 1, 3: 1}
    assert m["stratified"]["1"]["demos"] == 2
    assert 0.0 < m["demo_auc"] <= 1.0


def test_tie_break_is_deterministic():
    df = pd.DataFrame({"demo_id": ["A", "A"], "label": [1, 0], "score": [0.5, 0.5], "risk": [0.1, 0.9]})
    forward = demo_ranking_metrics(df, "score", tie_col="risk")
    reverse = demo_ranking_metrics(df.iloc[::-1], "score", tie_col="risk")
    assert forward["best_rank_median"] == reverse["best_rank_median"] == 2


def test_ece_small_for_calibrated_predictions():
    y = np.array([0, 0, 1, 1])
    p = np.array([0.05, 0.05, 0.95, 0.95])
    assert expected_calibration_error(y, p, bins=2) < 0.06


def test_cross_fitted_calibration_is_bounded_and_group_respecting():
    rng = np.random.default_rng(0)
    groups = np.repeat([f"d{i}" for i in range(10)], 20)
    y = rng.integers(0, 2, size=200)
    p = np.clip(0.2 + 0.5 * y + rng.normal(0, 0.1, 200), 0.01, 0.99)
    cal = cross_fitted_calibration(y, p, groups)
    assert cal.shape == p.shape
    assert np.all((cal >= 0.0) & (cal <= 1.0))

    # A group is always in the test side of exactly one fold, and that fold's
    # calibrator never saw it: flipping only this group's labels must not move
    # its own calibrated values.
    mask = groups == "d0"
    y2 = y.copy()
    y2[mask] = 1 - y2[mask]
    cal2 = cross_fitted_calibration(y2, p, groups)
    assert np.allclose(cal[mask], cal2[mask])


def test_stratified_bootstrap_resamples_whole_lobbies():
    from src.utils.metrics import grouped_bootstrap_ci

    frame = pd.DataFrame({"demo_id": ["a", "a", "b", "b", "c", "c"],
                          "label": [0, 0, 1, 0, 1, 1], "score": [0, 0, .1, .2, .8, .9]})
    ci = grouped_bootstrap_ci(frame, "score", n_boot=12)
    for metric in ("pr_auc", "roc_auc", "top1_rate"):
        assert ci[metric]["p05"] == ci[metric]["p95"]
    assert ci["top1_rate"]["p50"] == 0.5


def test_demo_max_uses_risk_while_top1_uses_raw():
    from src.utils.metrics import grouped_bootstrap_ci

    df = pd.DataFrame({"demo_id": ["A", "A", "B"], "label": [1, 0, 0],
                       "raw": [.9, .8, .7], "risk": [.2, .3, .5]})
    metrics = demo_ranking_metrics(df, "raw", tie_col="risk", demo_score_col="risk")
    assert metrics["top1_rate"] == 1.0
    assert metrics["demo_auc"] == 0.0
    ci = grouped_bootstrap_ci(df, "raw", n_boot=3, demo_score_col="risk")
    assert ci["demo_auc"]["p95"] == 0.0
    assert ci["roc_auc"]["p05"] == 1.0
