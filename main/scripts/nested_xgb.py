"""Demo-grouped selection and calibration for a fixed player feature table."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter, sleep
import hashlib
import json
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.metrics import average_precision_score
from sklearn.model_selection import GroupKFold, ParameterSampler
from xgboost import XGBClassifier

from scripts.train_xgb_gridcv import RANDOM_STATE, search_space


def nested_predictions(X, y, groups, weights, jobs, device, search_jobs=1, candidates=72,
                       checkpoint_dir=None, rest_seconds=0.0):
    params = list(ParameterSampler(search_space(), n_iter=candidates, random_state=RANDOM_STATE))
    if checkpoint_dir:
        stamp = hashlib.sha256(Path(__file__).read_bytes())
        stamp.update(json.dumps([params, list(X.columns), groups.tolist(), jobs, device, RANDOM_STATE,
                                 version("xgboost"), version("scikit-learn"), version("numpy")]).encode())
        for values in (X.to_numpy(), y, weights):
            if values is not None:
                stamp.update(values.tobytes())
        checkpoint_dir = Path(checkpoint_dir) / stamp.hexdigest()[:24]
        checkpoint_dir.mkdir(exist_ok=True, parents=True)
    raw = np.full(len(y), np.nan)
    calibrated = np.full(len(y), np.nan)
    fold_ids = np.zeros(len(y), dtype=int)
    records = []
    outer = GroupKFold(n_splits=5)
    for fold, (train, test) in enumerate(outer.split(X, y, groups), 1):
        started = perf_counter()
        inner = list(GroupKFold(n_splits=3).split(X.iloc[train], y[train], groups[train]))

        def fit(candidate, fit_rows, prediction_rows):
            target = y[fit_rows]
            positive = np.count_nonzero(target)
            if positive == 0 or positive == len(target):
                raise ValueError("Both classes are required in each training partition")
            model = XGBClassifier(objective="binary:logistic", eval_metric="logloss", tree_method="hist",
                                  device=device, random_state=RANDOM_STATE, n_jobs=jobs,
                                  scale_pos_weight=(len(target) - positive) / positive, **candidate)
            model.fit(X.iloc[fit_rows], target, sample_weight=None if weights is None else weights[fit_rows])
            actual = json.loads(model.get_booster().save_config())["learner"]["generic_param"]["device"]
            if device == "cuda" and not actual.startswith("cuda"):
                raise RuntimeError(f"CUDA requested but XGBoost selected {actual}")
            prediction = model.predict_proba(X.iloc[prediction_rows])[:, 1]
            if rest_seconds:
                sleep(rest_seconds)
            return prediction

        def score(item):
            number, candidate = item
            if checkpoint_dir:
                path = checkpoint_dir / f"outer-{fold}-candidate-{number}.npz"
                if path.exists():
                    with np.load(path, allow_pickle=False) as saved:
                        return float(saved["ap"]), saved["raw"]
            inner_raw = np.empty(len(train))
            aps = []
            for fit_idx, val_idx in inner:
                prediction = fit(candidate, train[fit_idx], train[val_idx])
                inner_raw[val_idx] = prediction
                aps.append(average_precision_score(y[train[val_idx]], prediction))
            mean_ap = float(np.mean(aps))
            if checkpoint_dir:
                with NamedTemporaryFile(dir=checkpoint_dir, delete=False) as tmp:
                    np.savez(tmp, ap=mean_ap, raw=inner_raw)
                Path(tmp.name).replace(path)
            if number == 1 or number % 6 == 0:
                print(f"[FIT] fold={fold} candidate={number}/{len(params)} device={device} elapsed={perf_counter()-started:.1f}s", flush=True)
            return mean_ap, inner_raw

        with ThreadPoolExecutor(max_workers=search_jobs) as pool:
            results = list(pool.map(score, enumerate(params, 1)))
        best = max(range(len(params)), key=lambda i: results[i][0])
        ap, inner_raw = results[best]
        raw[test] = fit(params[best], train, test)
        calibrator = IsotonicRegression(out_of_bounds="clip").fit(inner_raw, y[train])
        calibrated[test] = calibrator.predict(raw[test])
        fold_ids[test] = fold
        records.append(dict(fold=fold, parameters=params[best], inner_ap=ap,
                            train_demos=len(set(groups[train])), test_demos=len(set(groups[test])),
                            seconds=round(perf_counter() - started, 2)))
        print(f"[NESTED] {records[-1]}", flush=True)
    return raw, calibrated, fold_ids, records
