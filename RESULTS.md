# Results

## Desktop beta 5 · December 22, 2026

We rebuilt all 795 CS2CD matches and 100 professional replays. One match
had no usable encounters or timed kills. The rebuild covered 110,590 kills
and 173,072 encounters. The same 6,973 player-match identities and labels
were present before filtering. The evaluation covers 6,886 eligible rows
in 860 matches, with 992 positive and 5,894 negative labels.

| Internal measure | December frozen features | Beta 5 rebuild | Beta 5 90% bootstrap interval |
| --- | ---: | ---: | ---: |
| Raw average precision | 0.7983 | 0.8043 | 0.7690–0.8419 |
| Raw ROC-AUC | 0.9592 | 0.9617 | 0.9547–0.9691 |
| Labeled player first | 273/293 | 276/293 (94.2%) | 92.2–96.2% |
| First when only one player was labeled | 49/60 | 50/60 (83.3%) | — |
| Matches with a flag and no eligible positive, review score ≥50 | 85/567 | 80/567 (14.1%) | — |

The December baseline tested XGBoost on a frozen table. Beta 4 shipped older
weights. Its encounter model and the historical table differed, so the
baseline cannot measure that installer directly. The previous website showed
the separate October experiment (0.797 average precision, 0.957 ROC-AUC).
Its retrieval denominator included matches with no eligible positive player.
Changes in evaluation and features prevent attributing differences to any
one fix or claiming an improvement on future matches.

**What changed.** The new windows remove repeated coverage of the same ticks
within each round and directed pair (281,792 windows previously). Damage now
uses reported HP, with ambiguous totals left unknown. Firearm events recovered
45,675 hits on older pro patches. The range cutoff changed from 1,500 metres
to 38.1 metres. Of 6,886 eligible players, 2,823 had a timed long-range kill
and 2,565 had enough timing evidence for the percentile. No unsupported
long-range reasons remained. Line of sight was unavailable.

**Evaluation.** Five outer folds held out 172 matches each. Three inner folds
compared 72 XGBoost configurations. The encounter predictions and shrinkage
references were regenerated within splits. Each outer sigmoid calibrator used
inner out-of-fold scores. Expected calibration error fell from 0.0363 for raw
scores to 0.0139 after calibration. The shipped models were then fit for use
on new matches. These results describe held-out predictions in the research
dataset, with no independent external validation.

**Ranking.** A labeled player appeared in the first three positions in 286
of 293 matches (97.6%). The top-one and top-three counts also held when
sorting by review score. Multiple labeled players make retrieval easier.
Random ordering would put a labeled player first in 64.4% of these matches
and 32.3% of the 60 single-positive matches.

**Review burden.** At 50/100, the adjusted review score flagged 795 positive
and 233 negative records, missing 197 positives (77.3% precision, 80.1%
recall). One of the 100 pro matches had a flag. The desktop chart uses raw
scores for its display bands. At 50 raw points, 853 positive and 309 negative
records crossed the cutoff. Neither score establishes that someone cheated.

See [methodology](METHODOLOGY.md) and [audit and rebuild steps](docs/DeepSeekValidation.md).

---

## Earlier December 2026 conditional XGBoost evaluation

With 449 features the nested evaluation achieved **0.7983 average precision**
and **0.9592 ROC-AUC** on 6,886 player rows from 860 demos. The highest raw
score belonged to a labelled player in **273 of 293** positive demos (93.2%).
A random ordering would average 64.4%. Among the 60 demos with one labelled
player, the corresponding result was 49 of 60 (81.7%) against 32.3% by chance.

The folds isolate demos during XGBoost selection, fitting and calibration.
The historical player table is frozen, including its older NN summaries and
known constant columns. These results cannot validate the whole pipeline,
future matches, the exact risk-sorted desktop order or a production refit.

| 449-feature metric | Estimate | 90% bootstrap interval |
| --- | ---: | ---: |
| Player PR-AUC (average precision) | 0.7983 | 0.7629-0.8369 |
| Player ROC-AUC | 0.9592 | 0.9513-0.9668 |
| Top-1 in positive demos | 93.17% | 90.78-95.22% |
| Demo ROC-AUC by maximum risk | 0.9100 | 0.8943-0.9237 |

Intervals use 500 whole-demo resamples stratified by positive count.
For each threshold the score is the held-out calibrated risk after the
low-evidence adjustment. At 0.50, 233 negative rows were flagged across
the dataset. **85 of 567** demos with no labelled cheater had at least
one flag (15.0%). This is a substantial review burden.

| Risk cutoff | Precision | Recall | True positives | False positives |
| ---: | ---: | ---: | ---: | ---: |
| 0.20 | 0.662 | 0.880 | 873 | 445 |
| 0.30 | 0.708 | 0.862 | 855 | 352 |
| 0.40 | 0.755 | 0.833 | 826 | 268 |
| 0.50 | 0.775 | 0.810 | 804 | 233 |

### Should lobby size and kills per player stay?

**Retain the existing 449-feature production contract.** Removing these two
features gave one more correct first-place ranking and one fewer flagged
negative demo. None of the paired differences clearly favoured either
configuration. Replacing the production model would require refitting,
calibration and a separate serving validation. Evaluate the smaller set
again when the historical player table is replaced, since lobby composition
can reflect the dataset source.

The 447-feature comparison excludes only `n_players` and `kills_per_player`.
Both runs used the same player rows, labels and test folds. Each selected
its own hyperparameters inside the training folds. The last column uses
the same 500 stratified demo draws for both variants and reports the
447-feature estimate minus the 449-feature estimate.

| Metric | 447 features (90% interval) | Difference (90% interval) |
| --- | ---: | ---: |
| Player PR-AUC | 0.7990 (0.7642-0.8383) | +0.00075 (-0.00885 to +0.00895) |
| Player ROC-AUC | 0.9574 (0.9493-0.9663) | -0.00181 (-0.00469 to +0.00065) |
| Top-1 | 93.52% (91.13-95.90%) | +0.34 percentage points (-1.37 to +2.05) |
| Flagged negative demos at 0.50 | 84 of 567 | -1 (-6 to +4) |

The table above evaluates the legacy frozen player data. See [methodology](METHODOLOGY.md)
and [release validation](DESKTOP_RELEASE.md). The separate research project below
uses its own validation protocol.

## October 2026 research pipeline

Measured October 14, 2026. These are internal research results for the new evaluation
pipeline, not accuracy claims for the current desktop installer.

## Dataset and scores

The evaluation scored 6,886 player-match records across 860 of 894 demos.
Source labels contain 992 positive and 5,894 negative scored records.
Some participants lack enough usable evidence to receive a score.

| Output | ROC-AUC | Average precision | Brier score | Log loss |
| --- | ---: | ---: | ---: | ---: |
| Raw model score | 0.957 | 0.797 | 0.0596 | 0.2123 |
| Calibrated output | 0.939 | 0.761 | 0.0548 | 0.5758 |
| Evidence-adjusted review score | 0.939 | 0.764 | 0.0549 | 0.5330 |

ROC-AUC measures score ordering across the labeled classes. Average precision
summarizes precision and recall as the cutoff changes. Neither is an accuracy
percentage. Lower Brier score and log loss are better; log loss penalizes confidently
wrong predictions strongly. Calibration needs work before model release.

## Who appears near the top?

Across all 317 matches with a positive source label, including cases where a player
did not receive a score:

| Review list | Matches with a positively labeled player in that range |
| --- | ---: |
| First place | 270 / 317 (85.2%) |
| Top three | 288 / 317 (90.9%) |
| Top five | 290 / 317 (91.5%) |

Equal scores use player ID order for reproducible reporting. Different tie ordering
would give 265-274, 281-290 and 282-293 matches respectively. Older published results
used a smaller denominator and a different evaluation process; they are not a fair
before/after comparison.

## What these results support

All learned stages exclude the test groups. Known repeated players and overlapping
windows stay together. Historical labels and unknown player identities remain limits.
Raw-score 95% bootstrap intervals were 0.946-0.965 for ROC-AUC and 0.747-0.845 for
average precision (200 group-level resamples). These intervals do not remove label
uncertainty or the effects of earlier development on this dataset.

Read the [research notes](RESEARCH_VALIDATION.md) for the method, release decision
and reproduction commands. The [full results](research/corrected_baseline_summary.json)
contain metrics, counts and run hashes. No new production weights were released.

## Calibration follow-up: October 15

We compared raw scores, sigmoid calibration and isotonic calibration using the
same frozen model predictions. Within each outer fold, three grouped splits of
the calibration data selected the method by log loss. Test scores did not select
the method. All five folds chose sigmoid.

| Output | Log loss (lower is better) | Brier score (lower is better) |
| --- | ---: | ---: |
| Raw scores | 0.2123 | 0.0596 |
| Isotonic calibration | 0.5758 | 0.0548 |
| Selected sigmoid calibration | 0.1948 | 0.0551 |

Sigmoid removed the exact zero/one errors seen with isotonic. It improved log loss
over raw scores in three of five test folds, not every fold. Its pooled average
precision was 0.779, compared with 0.797 for raw scores. Separate calibration
functions can change score ordering between folds even when they preserve it
within each fold. Calibration is not an across-the-board ranking improvement.

At a fixed 0.5 cutoff, before the evidence adjustment:

| Output | Negative-labeled records flagged / 5,894 | Positive-labeled records flagged / 992 |
| --- | ---: | ---: |
| Raw scores | 369 | 857 |
| Isotonic calibration | 185 | 718 |
| Selected sigmoid calibration | 170 | 691 |

Fewer false positives come with more missed positives at this cutoff. These are
source labels, not independently confirmed outcomes. The cutoff was fixed for
comparison; it is not a newly recommended release threshold.

In the professional-demo subset, sigmoid flagged 1 of 982 scored player-match
records at 0.5, versus 35 for raw scores. Those 100 matches contain a large connected
player group and assume legitimate play; this is a useful stress test, not proof
of a real-world false-positive rate.

After the existing evidence adjustment, sigmoid ranked a positively labeled player
first in 270/317 matches and in the top three in 286/317. The previous isotonic
review scores gave 270/317 and 288/317. Ties use player ID order. No thresholds or
ranking rules were changed to improve these results.

Coverage remains 6,886 of 8,857 observed player-match records, across 860 of 894
matches. Missing scores are not counted as correct negative predictions.
The follow-up reused previously inspected tests, so it is continued internal
validation, not a fresh external benchmark. The suspected-player demo was not
used for calibration selection. Production weights and the installer are unchanged.

Full counts, per-fold results and the fixed comparison protocol are in
[calibration results](research/calibration_validation_summary.json).
