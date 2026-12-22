# Methodology

NullCS looks at post-match telemetry. It never judges an account from one round or
one kill. It ranks players and moments worth a human look, and keeps enough
evidence to explain why a score moved.

## 1. Data

Beta 5 uses 795 CS2CD matches and 100 professional replays. The rebuild
preserved all 6,973 player-match identities and labels across the two sources.

Verified sizes:

| Item | Value |
| --- | ---: |
| Demos with usable encounter windows | 894 |
| Engagement windows | 173,072 |
| Demos in player evaluation (after eligibility filters) | 860 |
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

Beta 5 combines overlapping hit and kill windows for a given attacker,
target and round. Damage totals use reported HP including overkill. Older
patches without a bullet stream use firearm-only player_hurt events.
An ambiguous match leaves the HP total unknown. No line-of-sight measurement
was available. See [the audit](docs/DeepSeekValidation.md) for the rules.

## 3. Window model

A temporal CNN reads 35 channels over 32 ticks, including angular motion,
mouse and view input, movement, distance, spotted flags and event timing.
Per-player summaries of its predictions feed the ranking model.

New NN fold fits reserve a separate group of training demos for early stopping.
The preprocessor and weights use the fit subset. Only the chosen epoch is scored
on the held-out demos. For beta 5 we retrained the network and its preprocessing
within each outer and inner partition. Training rows use cross-fitted
predictions. Held-out rows use a model refit on that partition's training
matches. The final network trained for seven epochs.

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
the cutoff through its aggregation summary. The previous cutoff treated the distance as
1,500 metres. Long-range rates now use timed opportunities. Without one,
there is no percentile or reason. Ties get midpoint ranks.

## 5. Ranking and calibration

The benchmark holds out one of five demo groups at a time. Within each outer
training set, three grouped folds compare 72 XGBoost configurations by mean
average precision. Each fit derives its class weight from its own labels.
The winning configuration is refit on the outer training demos. A sigmoid
calibrator learns from the winner's inner out-of-fold predictions and labels.
Both predict the outer test demos without using their labels for fitting.

Player average precision (reported as PR-AUC) and ROC-AUC use raw scores.
Within-demo rank uses descending raw score, then risk and stable input order.
Thresholds, maximum demo score, top-k risk means and clean-demo false positives
use cross-fitted risk, including the 0.85 multiplier for fewer than eight RT
observations. The deployed review list sorts by risk from the saved calibrator.
Its ordering may differ, when evidence is limited. Research top-1 is
a ranking diagnostic and does not measure the exact desktop ordering.

## 6. Uncertainty and limits

Report top-1 against the mean fraction of labelled players per positive demo.
For 90% intervals, resample whole demos 500 times with replacement within
strata of 0, 1, 2, 3-5, 6-10 and more than 10 positives, preserving each
stratum size. Take the 5th and 95th percentiles. Resampling predictions
holds the fitted models fixed.

The folds include training-only shrinkage references and refitted encounter
models. The labels can be wrong and players can appear in several matches.
The results cannot predict future drift. The current contract retains lobby
size and kills per player, which can reflect the mix of matches. See
[results](RESULTS.md) for the historical comparison without these features.

## 7. How to read a score

| Score | What to do |
| --- | --- |
| High | Inspect this player first. |
| Medium | Check whether the evidence is concentrated or thin. |
| Low | The measured behaviour did not stand out. |

No single feature and no single score is a verdict.