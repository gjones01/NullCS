import json
import numpy as np
import pandas as pd

from scripts import nested_xgb


def test_no_outer_labels_in_search_or_calibration(monkeypatch, tmp_path):
    groups = np.repeat(np.arange(15), 2)
    X = pd.DataFrame({"group": groups, "value": np.arange(len(groups))})
    y = np.tile([0, 1], 15)
    calls = []

    class FakeModel:
        def __init__(self, **kwargs):
            pass

        def fit(self, frame, target, sample_weight):
            self.fit_groups = set(frame.group)
            self.mean = target.mean()

        def get_booster(self):
            return self

        def save_config(self):
            return json.dumps({"learner": {"generic_param": {"device": "cpu"}}})

        def predict_proba(self, frame):
            assert self.fit_groups.isdisjoint(frame.group)
            calls.append(self.fit_groups)
            score = frame.value.to_numpy() / 60 + self.mean / 2
            return np.column_stack([1 - score, score])

    monkeypatch.setattr(nested_xgb, "XGBClassifier", FakeModel)
    def run(labels):
        return nested_xgb.nested_predictions(X, labels, groups, None, 1, "cpu",
                                             candidates=2, checkpoint_dir=tmp_path)

    raw, calibrated, folds, _ = run(y)
    assert len(calls) == 35
    assert all(len(set(folds[groups == g])) == 1 for g in set(groups))
    run(y)
    assert len(calls) == 40  # Only the five final fits repeat on a resume.
    changed = y.copy()
    held = folds == 1
    changed[held] = 0
    new_raw, new_calibrated, _, _ = run(changed)
    np.testing.assert_array_equal(raw[held], new_raw[held])
    np.testing.assert_array_equal(calibrated[held], new_calibrated[held])
