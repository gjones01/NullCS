"""Demo-grouped XGBoost selection, encounter cross-fitting and calibration."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter, sleep
import hashlib
import json
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from scripts.calibrate_model import fit_calibration
from src.utils.feature_contract import FEATURE_CONTRACT_VERSION
from sklearn.metrics import average_precision_score
from sklearn.model_selection import GroupKFold, ParameterSampler
from xgboost import XGBClassifier


RANDOM_STATE = 42


def search_space() -> dict:
    return {
        "n_estimators": [400, 800, 1200],
        "max_depth": [3, 4],
        "learning_rate": [0.03, 0.05, 0.08],
        "subsample": [0.8, 1.0],
        "colsample_bytree": [0.8, 1.0],
        "min_child_weight": [3, 8],
        "reg_lambda": [1.0, 5.0],
        "gamma": [0.0],
        "reg_alpha": [0.0],
    }


def fit_candidate(X, y, fit_rows, weights, jobs, device, candidate):
    target = y[fit_rows]
    positive = np.count_nonzero(target)
    if positive == 0 or positive == len(target):
        raise ValueError("Both classes are required in each training partition")
    options = dict(objective="binary:logistic", eval_metric="logloss", tree_method="hist",
                   device=device, random_state=RANDOM_STATE, n_jobs=jobs,
                   scale_pos_weight=(len(target) - positive) / positive)
    model = XGBClassifier(**{**options, **candidate})
    model.fit(X.iloc[fit_rows], target, sample_weight=None if weights is None else weights[fit_rows])
    actual = json.loads(model.get_booster().save_config())["learner"]["generic_param"]["device"]
    if device == "cuda" and not actual.startswith("cuda"):
        raise RuntimeError(f"CUDA requested but XGBoost selected {actual}")
    return model


def shrinkage_inputs(players, summary, columns):
    """Read original, unfilled measurements even if the model only uses shrunk features."""
    if summary.get("filters", {}).get("feature_contract_version", 1) != FEATURE_CONTRACT_VERSION:
        return {}  # Preserve frozen diagnostics.
    from src.features.aggregate_player_features import MIN_RT_EVIDENCE, SHRINKAGE_COLUMNS

    inputs = {}
    for name in SHRINKAGE_COLUMNS:
        dest = name + "_shrunk"
        if dest not in columns:
            continue
        is_rt = name.startswith("rt_")
        weights = players["rt_n" if is_rt else "n_kills"].to_numpy(dtype=float, na_value=np.nan)
        values = players[name].to_numpy(dtype=float, na_value=np.nan)
        valid = np.isfinite(values) & (weights >= (MIN_RT_EVIDENCE if is_rt else 1))
        inputs[dest] = (np.where(valid, values, np.nan), weights)
    return inputs


def split_frame(X, fit, val, stack=None, shrinkage=None):
    """Use a training-only reference for each inner or outer partition."""
    matrix, epochs = (X, None) if stack is None else stack.frame(X, fit, val)
    if not shrinkage:
        return matrix, epochs
    from src.features.aggregate_player_features import SHRINK_K

    if matrix is X:
        matrix = X.copy()
    rows = np.concatenate([fit, val])
    for column, (values, weights) in shrinkage.items():
        sample = values[fit]
        sample = sample[np.isfinite(sample)]
        # No valid fit measurement means no reference. Keep the usual zero
        # imputation on both sides, even when held-out rows have evidence.
        out = np.zeros(len(X))
        if len(sample):
            valid = rows[np.isfinite(values[rows])]
            w = weights[valid]
            out[valid] = (values[valid] * w + np.median(sample) * SHRINK_K) / (w + SHRINK_K)
        matrix[column] = out
    return matrix, epochs


def score_candidates(X, y, groups, weights, jobs, device, params, train, *, n_splits,
                     search_jobs=1, stack=None, checkpoint_dir=None, rest_seconds=0, fold=0, shrinkage=None):
    """Prepare each split once before parallel XGBoost candidate selection."""
    splits = []
    for fit_idx, val_idx in GroupKFold(n_splits=n_splits).split(train, groups=groups[train]):
        fit, val = train[fit_idx], train[val_idx]
        matrix, _ = split_frame(X, fit, val, stack, shrinkage)
        splits.append((fit, val, matrix))

    if checkpoint_dir:
        stamp = hashlib.sha256(Path(__file__).read_bytes())
        stamp.update(json.dumps([params, list(X.columns), jobs, device, RANDOM_STATE,
                                 version("xgboost"), version("scikit-learn"), version("numpy")]).encode())
        # Use the actual split-specific inputs, not stale player-table enn_*.
        for fit, val, matrix in splits:
            stamp.update(fit.tobytes())
            stamp.update(val.tobytes())
            stamp.update(matrix.iloc[train].to_numpy(dtype=float).tobytes())
        stamp.update(y[train].tobytes())
        if weights is not None:
            stamp.update(weights[train].tobytes())
        checkpoint_dir = Path(checkpoint_dir) / stamp.hexdigest()[:24]
        checkpoint_dir.mkdir(exist_ok=True, parents=True)

    started = perf_counter()

    def score(item):
        number, candidate = item
        if checkpoint_dir:
            path = checkpoint_dir / f"outer-{fold}-candidate-{number}.npz"
            if path.exists():
                with np.load(path, allow_pickle=False) as saved:
                    return saved["aps"], saved["raw"]
        raw = np.full(len(y), np.nan)
        aps = []
        for fit, val, matrix in splits:
            model = fit_candidate(matrix, y, fit, weights, jobs, device, candidate)
            raw[val] = model.predict_proba(matrix.iloc[val])[:, 1]
            aps.append(average_precision_score(y[val], raw[val]))
            if rest_seconds:
                sleep(rest_seconds)
        if checkpoint_dir:
            with NamedTemporaryFile(dir=checkpoint_dir, delete=False) as tmp:
                np.savez(tmp, aps=aps, raw=raw[train])
            Path(tmp.name).replace(path)
        if number == 1 or number % 6 == 0:
            print(f"[FIT] fold={fold} candidate={number}/{len(params)} device={device} elapsed={perf_counter()-started:.1f}s", flush=True)
        return np.asarray(aps), raw[train]

    with ThreadPoolExecutor(max_workers=search_jobs) as pool:
        results = list(pool.map(score, enumerate(params, 1)))
    ap = np.array([result[0] for result in results])
    best = int(np.argmax(ap.mean(axis=1)))
    return best, ap, results[best][1]


def nested_predictions(X, y, groups, weights, jobs, device, search_jobs=1, candidates=72,
                       checkpoint_dir=None, rest_seconds=0.0, *, stack=None,
                       conditional_stack=False, held_out_features=None, shrinkage=None,
                       calibration_method="auto", min_isotonic_positives=25):
    enn = [c for c in X if c.startswith("enn_")]
    if enn and stack is None and not conditional_stack:
        raise ValueError("Stacked evaluation requires split-specific encounter features")
    params = list(ParameterSampler(search_space(), n_iter=candidates, random_state=RANDOM_STATE))
    raw = np.full(len(y), np.nan)
    calibrated = np.full(len(y), np.nan)
    fold_ids = np.zeros(len(y), dtype=int)
    records = []
    outer = GroupKFold(n_splits=5)
    for fold, (train, test) in enumerate(outer.split(X, y, groups), 1):
        started = perf_counter()
        best, aps, inner_raw = score_candidates(
            X, y, groups, weights, jobs, device, params, train, n_splits=3,
            search_jobs=search_jobs, stack=stack, checkpoint_dir=checkpoint_dir,
            rest_seconds=rest_seconds, fold=fold, shrinkage=shrinkage,
        )
        matrix, epochs = split_frame(X, train, test, stack, shrinkage)
        if held_out_features is not None:
            held_out_features.iloc[test, :] = matrix.iloc[test][held_out_features.columns].to_numpy()
        model = fit_candidate(matrix, y, train, weights, jobs, device, params[best])
        raw[test] = model.predict_proba(matrix.iloc[test])[:, 1]
        payload = fit_calibration(y[train], inner_raw, calibration_method, min_isotonic_positives)
        calibrator = payload["model"]
        calibrated[test] = (calibrator.predict(raw[test]) if payload["method"] == "isotonic"
                            else calibrator.predict_proba(raw[test, None])[:, 1])
        fold_ids[test] = fold
        records.append(dict(fold=fold, parameters=params[best], inner_ap=float(aps[best].mean()),
                            train_demos=len(set(groups[train])), test_demos=len(set(groups[test])),
                            nn_refit_epochs=epochs, calibration=payload["method"], seconds=round(perf_counter() - started, 2)))
        print(f"[NESTED] {records[-1]}", flush=True)
    return raw, calibrated, fold_ids, records
