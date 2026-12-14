from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from scripts import train_encounter_nn as training


def test_outer_nn_demos_scored_once_after_epoch_selection(monkeypatch):
    train = pd.DataFrame({"demo_id": np.repeat(np.arange(10), 2), "label": [0, 1] * 10})
    test = pd.DataFrame({"demo_id": [10, 10], "label": [1, 0]})
    args = SimpleNamespace(model_type="temporal_cnn", device="cpu", epochs=2, batch_size=8,
                           patience=2, lr=.001, weight_decay=0, seq_len=1)
    fit = set()
    predictions = []

    def preprocess(x, *_args, **_kwargs):
        fit.update(x.ravel())
        return SimpleNamespace(transform_array=lambda values: values)

    def predict(model, x, **kwargs):
        predictions.append(set(x.ravel()))
        # The stopping demos prefer epoch 1. The outer demo has opposite labels.
        return np.tile([.1, .9] if len(predictions) == 1 else [.9, .1], len(x) // 2)

    monkeypatch.setattr(training, "fit_temporal_preprocessor", preprocess)
    monkeypatch.setattr(training, "predict_probabilities", predict)
    monkeypatch.setattr(training, "build_model", lambda **kw: training.nn.Linear(1, 1))
    monkeypatch.setattr(training, "_make_loader", lambda *a, **kw: [])
    monkeypatch.setattr(training.torch.optim, "AdamW", lambda *a, **kw: None)
    _, metrics, _ = training._fit_fold(train, test, train.demo_id.to_numpy()[:, None, None],
                                      test.demo_id.to_numpy()[:, None, None], ["id"], args)
    first, second, outer = predictions
    assert first == second
    assert fit.isdisjoint(first) and fit | first == set(range(10))
    assert outer == {10}
    assert metrics["best_epoch"] == 1
    with pytest.raises(ValueError, match="overlap"):
        training._fit_fold(train, train.iloc[:2], None, None, ["id"], args)
