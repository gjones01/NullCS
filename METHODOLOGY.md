# Methodology

NullCS looks at post-match telemetry. It never judges an account from one round or
one kill. It ranks players and moments worth a human look, and keeps enough
evidence to explain why a score moved.

## 1. Data

Two sources feed the current artifacts:

- parsed CS2 demos from the original player-level pipeline (demoparser/AWPy based);
- the CS2CD benchmark set, split into matches with and without a known cheater.

Verified sizes:

| Item | Value |
| --- | ---: |
| Demos in the window-model data | 894 |
| Engagement windows | 281,792 |
| Demos in player evaluation (after the 8-player filter) | 860 |
| Player rows | 6,886 (992 positive / 5,894 negative) |

Labels are used to measure the research pipeline. They are not proof that every
elevated moment is cheating.

Each player record is keyed by the pair `(demo_id, attacker_steamid)`. CS2CD
uses match-local aliases such as `Player_1`. PROLEGIT uses numeric SteamIDs.
Neither aliases nor names identify the same person across these datasets.
Splits isolate matches. A person may appear in several matches.

## 2. Engagement windows

The CS2CD builder checks that both players are alive and that the target is
within 35 degrees of the attacker's aim. Walls and smoke can intervene. The
builder cannot establish line of sight or the moment a player saw the target.
`t0_front_cone` marks cone entry. `ticks_from_cone_to_shot` duplicates
`rt_ticks` by definition. It measures time from cone entry to the selected shot.
`front_cone_fraction` measures how much of the window meets the cone condition.
Spotted-state telemetry in a temporal channel does not establish individual sight.

Two names remain for compatibility with downstream code. In CS2CD,
`aim_error_at_first_visible` means aim error at cone entry and `visible_ratio`
is a constant 1.0. The low-visibility subset is empty, so the fallback
`enn_low_vis_mean` equals `enn_score_mean` on all 6,973 frozen rows.
The number of distinct means provides no evidence of occlusion sensing.

## 3. Window model

A temporal CNN reads 35 channels over 32 ticks, including angular motion,
mouse and view input, movement, distance, spotted flags and event timing.
Per-player summaries of its predictions feed the ranking model.

New NN fold fits reserve a separate group of training demos for early stopping.
The preprocessor and weights use the fit subset. Only the chosen epoch is scored
on the held-out demos. The December timing pilot exercised one epoch of one fold.
The historical NN selected epochs on its reported validation demos.

## 4. Player features

The pinned model consumes 449 features including event counts, timing,
aim motion, weapon mix, distances and window summaries. Names and account
identifiers are excluded. Count distinct valid attackers before filtering
individuals. Require at least eight attackers per demo and five kills with
timing per ranked player. New builds discard missing attacker IDs. Inference
writes exclusions and counts to `eligibility.json` and its run manifest.

Kill event distances are in metres. Encounter coordinate distances use game
units. New aggregation converts the long-range cutoff of 1,500 units to
38.1 metres at 0.0254 metres per unit. The model training manifest records
the cutoff through its aggregation summary. Older models without that field,
including the pinned model, keep the old numeric cutoff of 1,500 metres.
Their long-range rates cannot support interpretation as actual long-range
behaviour. Changing that input requires a matched feature rebuild and refit.

The historical parquet is frozen by SHA-256. Its embedded encounter summaries
differ from the separate NN export and two side features are constant.
The producing revision is unknown. Shared aggregation and persisted shrinkage
reduce future differences but cannot reproduce that history. See [the release validation notes](DESKTOP_RELEASE.md).

## 5. Ranking and calibration

The benchmark holds out one of five demo groups at a time. Within each outer
training set, three grouped folds compare 72 XGBoost configurations by mean
average precision. Each fit derives its class weight from its own labels.
The winning configuration is refit on the outer training demos. An isotonic
calibrator learns from the winner's inner out-of-fold predictions and labels.
Both predict the outer test demos without using their labels for fitting.

Player average precision (reported as PR-AUC) and ROC-AUC use raw scores.
Within-demo rank uses descending raw score, then risk and stable input order.
Thresholds, maximum demo score, top-k risk means and clean-demo false positives
use cross-fitted risk, including the 0.85 multiplier for fewer than eight RT
observations. The deployed review list sorts by risk from the saved calibrator.
Its ordering may differ, especially on isotonic plateaus. Research top-1 is
a ranking diagnostic and does not measure the exact desktop ordering.

## 6. Uncertainty and limits

Report top-1 against the mean fraction of labelled players per positive demo.
For 90% intervals, resample whole demos 500 times with replacement within
strata of 0, 1, 2, 3-5, 6-10 and more than 10 positives, preserving each
stratum size. Take the 5th and 95th percentiles. Resampling predictions
holds the fitted models fixed.

These estimates describe the XGBoost stage conditional on the frozen table.
Historical window scores and preprocessing were not rebuilt inside outer
folds. The split cannot test future drift or establish full pipeline accuracy.
The shipped feature list retains lobby size and kills per player for
compatibility. RESULTS.md compares a separate evaluation without those two
columns. Other features can still encode lobby composition.

## 7. How to read a score

| Score | What to do |
| --- | --- |
| High | Inspect this player first. |
| Medium | Check whether the evidence is concentrated or thin. |
| Low | The measured behaviour did not stand out. |

No single feature and no single score is a verdict.