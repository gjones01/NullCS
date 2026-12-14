"""Check regenerated nested CUDA results without refitting models during pytest."""
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import average_precision_score, roc_auc_score

from src.utils.metrics import demo_ranking_metrics
from src.utils.scoring import apply_rt_low_evidence_downweight


ROOT = Path(__file__).resolve().parents[1] / "data/web_validation/audit-nested-1213"
STAMP = {"xgboost": "3.3.0", "scikit-learn": "1.9.0", "torch": "2.11.0",
         "numpy": "2.5.1", "pandas": "3.0.5"}
TABLE = "de13fd65a7acf7a81ea0e517ad41ec17c1531754b1e37510c70a1912b9ac9fc6"
# The reference metrics are fixed independently of the candidate directory.
BASELINES = {
    "contract": ("26dfc64615695c1bac225b37eb42cd0efa72a0247c4af685b64da29ae42a58e4",
                 0.7982812604520817, 0.9592423131232417, 0.931740614334471, 85),
    "without_lobby": ("df6e074873c0d4b9dbcfd2f3c538dc91821adb52453ddae666281e559f80cd2f",
                      0.7990355705593303, 0.9574346724936239, 0.9351535836177475, 84),
}


@pytest.mark.parametrize("variant", BASELINES)
def test_nested_cuda_oof_baseline(variant):
    supplied = os.environ.get("NULLCS_OOF_BENCHMARK_DIR")
    path = (Path(supplied) if supplied else ROOT) / variant
    summary_path = path / "models/xgb_player_level_cs2cd_eval_summary.json"
    if not supplied and not summary_path.exists():
        pytest.skip("Local CUDA benchmark absent. Set NULLCS_OOF_BENCHMARK_DIR for a required check.")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    feature_hash, ap, roc, top1, false_positives = BASELINES[variant]
    assert summary["evaluation_mode"] == "oof"
    assert (summary["device"], summary["xgb_jobs"], summary["candidates"]) == ("cuda", 2, 72)
    assert summary["environment"] == STAMP
    assert summary["table_sha256"] == TABLE and summary["feature_list_sha256"] == feature_hash
    assert [f["test_demos"] for f in summary["folds"]] == [172] * 5

    raw = "proba_raw_oof"
    cols = ["demo_id", "attacker_steamid", "label", "fold_id", raw, "proba_calibrated", "risk", "rt_n"]
    frame = pd.read_csv(path / "reports/ranked_player_demo_suspicion_oof_cs2cd.csv",
                        usecols=cols, float_precision="round_trip")
    assert (len(frame), frame.demo_id.nunique(), frame.label.sum()) == (6886, 860, 992)
    assert not frame.duplicated(["demo_id", "attacker_steamid"]).any()
    assert frame.groupby("demo_id").fold_id.nunique().eq(1).all()
    assert set(frame.fold_id) == {1, 2, 3, 4, 5}
    assert frame.proba_calibrated.between(0, 1).all()
    np.testing.assert_allclose(frame.risk, apply_rt_low_evidence_downweight(frame.proba_calibrated, frame.rt_n))
    ranking = demo_ranking_metrics(frame, raw, tie_col="risk", demo_score_col="risk")
    observed = (average_precision_score(frame.label, frame[raw]),
                roc_auc_score(frame.label, frame[raw]), ranking["top1_rate"])
    assert observed == pytest.approx((ap, roc, top1), abs=1e-6)
    assert observed == pytest.approx((summary["pr_auc"], summary["roc_auc"], summary["cdemo_top1_rate"]), abs=1e-10)
    assert ranking["demo_auc"] == pytest.approx(summary["ranking"]["demo_auc"], abs=1e-10)
    demos = frame.groupby("demo_id")[["label", "risk"]].max()
    assert (demos.loc[demos.label == 0, "risk"] >= .5).sum() == false_positives
    assert summary["false_positive_non_cheater_demos_at_0_50"] == false_positives
    for threshold, metrics in summary["thresholds"].items():
        flagged = frame.risk >= float(threshold)
        assert metrics["tp"] == (flagged & frame.label.eq(1)).sum()
        assert metrics["fp"] == (flagged & frame.label.eq(0)).sum()
