"""Ranking-first evaluation metrics for the player-level model.

The model's job is to rank players *inside one lobby*, so a bare top-1 rate is
misleading: when a demo labels six of ten players as cheaters, top-1 is almost
guaranteed (measured random baseline 0.644 across positive demos). These
helpers report rank quality with its chance level attached:

* best-cheater rank distribution, MRR and top-k rates,
* top-1 stratified by the number of labelled cheaters, with the
  random-permutation baseline ``mean(n_positive / n_players)``,
* demo-level ROC-AUC of the top player score,
* grouped bootstrap intervals (demos are resampled, never players),
* cross-fitted calibration so ECE/Brier are not measured in-sample.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.model_selection import GroupKFold

STRATA: tuple[tuple[str, int, int], ...] = (("1", 1, 1), ("2", 2, 2), ("3-5", 3, 5), ("6-10", 6, 10))


def expected_calibration_error(y_true, y_prob, bins: int = 12) -> float:
    y = np.asarray(y_true, dtype=float)
    p = np.asarray(y_prob, dtype=float)
    if y.size == 0:
        return float("nan")
    edges = np.linspace(0.0, 1.0, int(bins) + 1)
    total = float(y.size)
    acc = 0.0
    for i in range(int(bins)):
        lo, hi = edges[i], edges[i + 1]
        mask = (p >= lo) & (p <= hi if i == bins - 1 else p < hi)
        if not mask.any():
            continue
        acc += (mask.sum() / total) * abs(float(p[mask].mean()) - float(y[mask].mean()))
    return float(acc)


def demo_table(df: pd.DataFrame, score_col: str, label_col: str = "label", demo_col: str = "demo_id", tie_col: str | None = None, *, demo_score_col: str | None = None) -> pd.DataFrame:
    """One row per demo with its label composition and best-cheater rank.

    Ranking uses ``score_col`` descending and breaks ties with ``tie_col``
    descending (then the original row order via a stable sort). Never sort only
    on a calibrated score: isotonic calibration produces large plateaus.
    """
    # Rank players by raw score, but measure demo detection by maximum cross-fitted risk.
    demo_score_col = demo_score_col or score_col
    needed = [demo_col, score_col, label_col, demo_score_col] + ([tie_col] if tie_col else [])
    work = df.loc[:, list(dict.fromkeys(needed))].copy()
    work[label_col] = pd.to_numeric(work[label_col], errors="coerce").fillna(0).astype(int)
    work[score_col] = pd.to_numeric(work[score_col], errors="coerce")
    work = work[np.isfinite(work[score_col])].copy()
    if work.empty:
        return pd.DataFrame(columns=["n", "pos", "max_score", "best_rank", "top3_hit", "baseline", "label_any"])
    sort_cols = [demo_col, score_col] + ([tie_col] if tie_col else [])
    ascending = [True, False] + ([False] if tie_col else [])
    work = work.sort_values(sort_cols, ascending=ascending, kind="mergesort")
    work["_rank"] = work.groupby(demo_col, sort=False).cumcount() + 1
    grouped = work.groupby(demo_col, sort=False)
    table = grouped.agg(n=(label_col, "size"), pos=(label_col, "sum"), max_score=(demo_score_col, "max"))
    positives = work[work[label_col] == 1]
    table["best_rank"] = positives.groupby(demo_col)["_rank"].min().reindex(table.index)
    table["top3_hit"] = (positives[positives["_rank"] <= 3].groupby(demo_col).size() > 0).reindex(table.index, fill_value=False).astype(int)
    table["baseline"] = table["pos"] / table["n"].clip(lower=1)
    table["label_any"] = (table["pos"] > 0).astype(int)
    return table


def demo_ranking_metrics(df: pd.DataFrame, score_col: str, label_col: str = "label", demo_col: str = "demo_id", tie_col: str | None = None, *, demo_score_col: str | None = None) -> dict:
    table = demo_table(df, score_col, label_col, demo_col, tie_col, demo_score_col=demo_score_col)
    pos = table[table["pos"] > 0]
    out: dict[str, object] = {
        "score_column": score_col,
        "demo_max_column": demo_score_col or score_col,
        "demos": int(len(table)),
        "positive_demos": int(len(pos)),
        "demo_auc": float(roc_auc_score(table["label_any"], table["max_score"])) if table["label_any"].nunique() > 1 else float("nan"),
    }
    if pos.empty:
        return out
    out.update(
        top1_rate=float((pos["best_rank"] == 1).mean()),
        top1_random_baseline=float(pos["baseline"].mean()),
        top1_lift=float((pos["best_rank"] == 1).mean() - pos["baseline"].mean()),
        top3_rate=float(pos["top3_hit"].mean()),
        mrr=float((1.0 / pos["best_rank"]).mean()),
        best_rank_median=float(pos["best_rank"].median()),
        best_rank_mean=float(pos["best_rank"].mean()),
        demos_best_rank_gt1=int((pos["best_rank"] > 1).sum()),
        rank_distribution={int(k): int(v) for k, v in pos["best_rank"].value_counts().sort_index().items()},
        stratified={},
    )
    for name, lo, hi in STRATA:
        stratum = pos[(pos["pos"] >= lo) & (pos["pos"] <= hi)]
        if stratum.empty:
            continue
        out["stratified"][name] = {
            "demos": int(len(stratum)),
            "top1_rate": float((stratum["best_rank"] == 1).mean()),
            "top1_random_baseline": float(stratum["baseline"].mean()),
        }
    return out


def grouped_bootstrap_ci(df: pd.DataFrame, score_col: str, label_col: str = "label", demo_col: str = "demo_id", n_boot: int = 500, seed: int = 42, tie_col: str | None = None, *, demo_score_col: str | None = None) -> dict:
    """Percentile intervals resampling whole demos (the independent unit)."""
    table = demo_table(df, score_col, label_col, demo_col, tie_col, demo_score_col=demo_score_col)
    if table.empty:
        return {}
    rng = np.random.default_rng(int(seed))
    finite = df.loc[np.isfinite(pd.to_numeric(df[score_col], errors="coerce"))]
    demo_idx = table.index.get_indexer(finite[demo_col])
    scores = finite[score_col].to_numpy()
    labels = finite[label_col].to_numpy()
    counts = table["pos"].to_numpy()
    strata = [np.flatnonzero(counts == 0)]
    strata.extend(np.flatnonzero((counts >= lo) & (counts <= hi)) for _, lo, hi in STRATA)
    strata.append(np.flatnonzero(counts > STRATA[-1][2]))
    samples = {key: [] for key in ("demo_auc", "top1_rate", "mrr", "pr_auc", "roc_auc")}
    for _ in range(int(max(1, n_boot))):
        ids = np.concatenate([rng.choice(idx, size=len(idx), replace=True) for idx in strata if len(idx)])
        draw = table.iloc[ids]
        pos = draw[draw["pos"] > 0]
        if not pos.empty:
            samples["top1_rate"].append(float((pos["best_rank"] == 1).mean()))
            samples["mrr"].append(float((1.0 / pos["best_rank"]).mean()))
        if draw["label_any"].nunique() > 1:
            samples["demo_auc"].append(float(roc_auc_score(draw["label_any"], draw["max_score"])))
        weights = np.bincount(ids, minlength=len(table))[demo_idx]
        if len(np.unique(labels[weights > 0])) == 2:
            samples["pr_auc"].append(float(average_precision_score(labels, scores, sample_weight=weights)))
            samples["roc_auc"].append(float(roc_auc_score(labels, scores, sample_weight=weights)))
    return {
        key: {"p05": float(np.quantile(values, 0.05)), "p50": float(np.quantile(values, 0.50)), "p95": float(np.quantile(values, 0.95))}
        for key, values in samples.items()
        if values
    }


def cross_fitted_calibration(y, p, groups, n_splits: int = 5, method: str = "sigmoid", random_state: int = 42) -> np.ndarray:
    """Calibrate out-of-fold: each group's probability comes from a model that never saw it.

    ``method="sigmoid"`` (Platt) is the default because isotonic regression on a
    step-shaped score collapses thousands of rows into a few plateaus.
    """
    y = np.asarray(y, dtype=int)
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1.0 - 1e-6)
    groups = np.asarray(groups)
    out = np.full(len(y), np.nan, dtype=float)
    n_groups = len(np.unique(groups))
    if n_groups < 2 or len(np.unique(y)) < 2:
        return p.copy()
    folds = GroupKFold(n_splits=int(min(n_splits, n_groups)))
    for train_idx, test_idx in folds.split(p.reshape(-1, 1), y, groups=groups):
        if len(np.unique(y[train_idx])) < 2:
            out[test_idx] = p[test_idx]
            continue
        if str(method).lower() == "isotonic":
            model = IsotonicRegression(out_of_bounds="clip")
            model.fit(p[train_idx], y[train_idx])
            out[test_idx] = model.predict(p[test_idx])
        else:
            model = LogisticRegression(solver="lbfgs", max_iter=2000, random_state=random_state)
            model.fit(p[train_idx].reshape(-1, 1), y[train_idx])
            out[test_idx] = model.predict_proba(p[test_idx].reshape(-1, 1))[:, 1]
    missing = np.isnan(out)
    out[missing] = p[missing]
    return np.clip(out, 0.0, 1.0)
