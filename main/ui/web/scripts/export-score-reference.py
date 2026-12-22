"""Export aggregate nested OOF context, without identities or changing scores.

Run with --data-root pointing at main/data/processed. Reject inconsistent records.
The UI bands are presentation choices using tested raw-score cutoffs, not new
classification thresholds or evidence of performance on a user's match.
"""
import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-root', type=Path, required=True)
    args = parser.parse_args()
    root = args.data_root
    oof = root/'reports/player_oof_predictions_cs2cd.csv'
    summary_path = root/'models/xgb_player_level_cs2cd_eval_summary.json'
    summary = json.loads(summary_path.read_text())
    assert summary['stack_evaluation'] == 'nested' and summary['thresholds_score_column'] == 'risk'
    assert sha(oof) == summary['oof_sha256']['csv']
    assert sha(root/'models/xgb_player_level_cs2cd.json') == summary['model_sha256']
    keys = ['demo_id', 'attacker_steamid', 'fold_id', 'y_true']
    data = pd.read_csv(oof, usecols=keys + ['proba_raw_oof'])
    ranked = pd.read_csv(root/'reports/ranked_player_demo_suspicion_oof_cs2cd.csv',
                         usecols=keys + ['proba_raw_oof', 'risk'])
    assert len(data) == len(ranked)
    data = data.merge(ranked, on=keys, validate='one_to_one', suffixes=('', '_ranked'))
    np.testing.assert_allclose(data.proba_raw_oof, data.proba_raw_oof_ranked)
    assert data.risk.between(0, 1).all()
    scores = data.proba_raw_oof.to_numpy()
    labels = data.y_true.to_numpy()
    assert np.isfinite(scores).all() and ((scores >= 0) & (scores <= 1)).all()
    assert set(labels) == {0, 1} and set(data.fold_id) == {1, 2, 3, 4, 5}
    assert data.groupby('demo_id').fold_id.nunique().eq(1).all()
    assert len(data) == summary['rows'] and data.demo_id.nunique() == summary['demos']
    thresholds = []
    for text, expected in summary['thresholds'].items():
        threshold = float(text)
        pred, actual = scores >= threshold, labels == 1
        counts = dict(tp=int((pred & actual).sum()), fp=int((pred & ~actual).sum()),
                      fn=int((~pred & actual).sum()), tn=int((~pred & ~actual).sum()))
        # The evaluation reports adjusted review scores. The chart shows raw scores.
        flagged = data.risk.to_numpy() >= threshold
        review = dict(tp=int((flagged & actual).sum()), fp=int((flagged & ~actual).sum()),
                      fn=int((~flagged & actual).sum()), tn=int((~flagged & ~actual).sum()))
        assert all(review[k] == expected[k] for k in review), text
        thresholds.append(dict(threshold=threshold, **counts))
    bins = np.linspace(0, 1, 21)
    result = dict(schema_version=1, source='Nested CS2CD grouped out-of-fold evaluation',
        score='proba_raw_oof', rows=len(data), demos=int(data.demo_id.nunique()),
        negative=int((labels == 0).sum()), positive=int((labels == 1).sum()),
        model_sha256=sha(root/'models/xgb_player_level_cs2cd.json'),
        source_sha256=sha(oof), summary_sha256=sha(summary_path),
        edges=bins.tolist(), thresholds=thresholds,
        negative_counts=np.histogram(scores[labels == 0], bins)[0].tolist(),
        positive_counts=np.histogram(scores[labels == 1], bins)[0].tolist(),
        note='Internal estimates depend on the dataset labels and mix of players. The bands help prioritize review. The adjusted review score can give a different ranking.')
    output = Path(__file__).resolve().parents[1]/'src/lib/score-reference.json'
    output.write_text(json.dumps(result, indent=2)+'\n', encoding='utf8')
    print(f'Exported {len(data)} rows as anonymous aggregate counts to {output.name}')

if __name__ == '__main__':
    main()
