# NullCS audit verification and model migration

## What the frozen artifacts show

Run `python main/scripts/check_deepseek_audit.py --processed main/data/processed` from the research checkout. This reads the original tables, ranked report, tree JSON and encounter predictions. A desktop install contains only the files required for inference.

| Claim | Independent check | Interpretation |
| --- | --- | --- |
| Repeated windows | 281,792 rows from 894 nonempty tables and one empty table. 62,924 of 154,826 directed demo/round/player-pair keys had multiple rows. 59,354 had overlapping intervals. No identical intervals repeated within a key. | Several hits can count the same ticks repeatedly. Separate fights can also share a key. |
| Inflated duration | 36,027,035 summed ticks over 22,025,327 covered ticks, or 1.636×. For multi-window keys the pooled ratio was 2.271×. | The audit's 1.52× and 2.28× are means of per-key ratios using the bounding span, which includes gaps. The means using the interval union are 1.556× and 2.368×. Peak overlap was 11.74×. |
| Damage | The total equalled the hit count on every encounter. The maximum count was 19. All 6,973 player means matched and the largest was 4.7. | Neither the 20 HP nor the 100 HP threshold separated damage amounts. |
| Range | All 6,973 rows had zero timed long-range kills. 5,957 rows had two smoothed rates of 0.5 and 1,016 were masked. Every available percentile matched 0.5 + 0.5/N, where N counts players with a non-null rate. | The tree contains 82 splits on the percentile and 18 on the prefire rate. 4,375 of 6,886 historical ranked rows cited the unsupported reason, including 86 medium and 17 high. |
| Neural features | All 12 neural columns match the historical XGBoost evaluation on all 6,886 joined rows. The later encounter export differs on every one of 6,973 rows, with mean absolute difference 0.08335 in the mean score. | Previously, a training row's encounter model could see the outer test demos. Historical metrics cannot establish accuracy for the shipped combination. Refitting a base learner on the full training set for serving is standard practice. |
| Visibility | All 281,792 ratios were 1.0. | The front cone does not establish line of sight. No visibility measurement was available. |

These measurements establish the defects. They do not measure the change in accuracy, calibration or latency after a full retrain. The exact network that produced the historical player table cannot be identified from the saved predictions alone.

## Behavior by model version

The training manifest's `aggregate_summary.filters.feature_contract_version` selects the feature behavior before parsing. An absent version preserves historical inputs. A distance threshold alone is insufficient to select a window algorithm. The beta 4 model keeps its own cutoff and hit windows for reproducibility. New results flag these limitations in the desktop Score guide. Current reason generation, cached reason readers and review exports suppress the unsupported percentile. The archived CSV remains evidence of the original behavior.

Version 2 combines overlapping damage and kill windows per round and directed pair. The timeout limits a chain of hits to a 192-tick difference between endpoints. A new window starts after the previous one. HP totals use matched bullet hits and reported player_hurt damage, including overkill. Ambiguous events have unknown totals. Visibility and its conditional statistics stay unavailable without a measurement.

The new cutoff is 38.1 metres. Rates use timed long-range opportunities. Zero opportunities give no rate or percentile. A complete tie has midpoint rank 0.5. The existing minimum timing evidence rule remains active. The 449 names remain stable across versions, so the model, weights, preprocessing, aggregate summary, feature order and calibration must be treated as one set.

Grouped evaluation regenerates the encounter stack separately within each outer and inner partition. Each partition uses cross-fitted training scores and a training-only refit for held-out scores. The four shrinkage columns also use training-only references in these splits. The final model uses the full training table's out-of-fold encounter features and a full-data network for future matches. Checkpoints are keyed by inputs and split. Diagnostic `--conditional-stack` and `--use-saved-model` results are isolated from calibration. `--method auto` uses sigmoid calibration. Select the same method for evaluation and calibration.

## Local validation on 21–22 December 2026

The pilot used 15 deliberately small CS2CD matches (10 from the annotated-positive split and 5 from the negative split), 95 eligible player rows, one neural epoch and one XGBoost parameter candidate. This is an integration test. Some inner neural validation sets had no positive examples, so their discrimination metrics are undefined. The pilot cannot establish a change in model quality.

* The old tables had 2,134 windows, with 565 starting before or at a prior window's last covered tick. The corrected builder produced 1,574 windows and zero such overlaps. It represented 2,190 of 2,195 source bullet hits. For the other five hits, the recorded attacker and victim had no tick inside the required front cone. All retained windows had a known HP total.
* Of 95 players, 40 had at least one timed long-range opportunity and 32 also had sufficient timing evidence for a percentile. No zero-opportunity player received the reason. The player table contained all 449 required columns.
* Training, five outer evaluations, three inner splits per outer fold and sigmoid calibration completed in an isolated directory. XGBoost used CUDA device 0. PyTorch 2.11.0 was the CPU build and used two threads. XGBoost converted host prediction inputs to DMatrix. The training device check passed.
* The raw Inferno replay on patch 14153 produced 256 corrected encounters and retained 546 of 546 bullet hits. All 449 inputs, raw scores, calibrated values, confidence and review scores matched exactly between the command line and the packaged backend on all ten players using the pilot artifacts.
* In a separate native desktop run with the original beta.4 weights, all ten players' scores, order, parser version and coverage counts matched the earlier release capture. The Score guide displayed the historical-model warning. Demoparser2 0.42.2 omitted two decorative fields and supplied all required model inputs.
* The research suite passed 137 tests. The desktop source suite passed 149 with seven skips for data kept outside that worktree. The identical seven tests passed in the research checkout. The desktop backend manifest verified 72 copied files. Neither the frozen model files nor the public installer were replaced.

## Full retraining on 22 December 2026

The first full rebuild exposed a missing event stream across the 100 pro matches on patches 14126, 14128 and 14129. The first fit was rejected. Older demos without bullet_damage now use player_hurt records restricted to known firearms for both the builder and the temporal network. Rebuild pro caches created before this fix. An available bullet stream remains authoritative. An ambiguous HP match stays unknown.

The corrected run covered all 895 matches, 110,590 kills and 173,072 encounters. It recovered 45,675 firearm hits across the 100 pro demos. One CS2CD match had no usable encounter or timed kill. All 6,973 player identities and labels matched the historical cohort. The existing eligibility rules left 6,886 records from 860 matches for XGBoost.

Both learners used CUDA. Five-fold nested evaluation of the 449-feature pipeline with 72 candidates gave average precision 0.8043 and ROC AUC 0.9617. A labeled player ranked first in 276 of 293 matches with eligible positives and in 50 of 60 matches with only one eligible positive. At a review score of 50, 80 of 567 matches with no eligible positive still had a player at or above the threshold. These are internal, match-grouped results. Beta 5 ships this retrained model with its matching network, shrinkage references and sigmoid calibration.

## Rebuilding a candidate

Use a new PowerShell session at the research root with the validated parser environment, the original CS2CD data and the same pro demos available. The following creates a separate candidate directory and leaves the released files intact. Review the input inventory before comparing cohorts. A full run is computationally expensive.

```powershell
$python = (Resolve-Path 'NewAnubisTri/.venv/Scripts/python.exe').Path
$run = Join-Path $PWD ('main/data/candidates/' + (Get-Date -Format yyyyMMdd-HHmmss))
$env:NULLCS_PROCESSED_DIR = Join-Path $run 'processed'
# The public desktop checkout reads the legacy variable for its processed directory.
$env:CLARITY_PROCESSED_DIR = $env:NULLCS_PROCESSED_DIR
$env:NULLCS_UPLOAD_DIR = Join-Path $run 'raw_uploads'
$env:OMP_NUM_THREADS = '2'
$env:MKL_NUM_THREADS = '2'
$env:POLARS_MAX_THREADS = '2'
$env:RAYON_NUM_THREADS = '2'
$checkpoints = Join-Path $run 'checkpoints'
$models = Join-Path $env:NULLCS_PROCESSED_DIR 'models'
New-Item -ItemType Directory -Path $models -ErrorAction Stop | Out-Null
Copy-Item -LiteralPath 'main/data/processed/models/xgb_player_level_cs2cd_features.txt' -Destination $models -ErrorAction Stop
function Invoke-NullCSStage {
    & $python @args
    if ($LASTEXITCODE -ne 0) { throw "Stage failed ($LASTEXITCODE) $args" }
}
Invoke-NullCSStage main/src/features/build_cs2cd_engagement_features.py --workers 1
Invoke-NullCSStage main/scripts/ingest_pro_demos_cs2cd.py --workers 1
Invoke-NullCSStage main/scripts/train_encounter_nn.py --train-data cs2cd --device cpu --temporal-workers 1
Invoke-NullCSStage main/src/features/aggregate_player_features.py --train-data cs2cd
Invoke-NullCSStage main/scripts/train_xgb_gridcv.py --train-data cs2cd --device cuda --nn-device cpu --xgb-jobs 2 --checkpoint-dir $checkpoints
Invoke-NullCSStage main/scripts/evaluate_xgb_gridcv.py --train-data cs2cd --device cuda --nn-device cpu --xgb-jobs 2 --checkpoint-dir $checkpoints
Invoke-NullCSStage main/scripts/calibrate_model.py --train-data cs2cd
```

The example uses the CPU-only PyTorch environment and CUDA for XGBoost. With a compatible CUDA PyTorch installation, select cuda for the encounter trainer and both --nn-device options as well. The default evaluation writes CSV predictions. If both CSV and Parquet predictions exist, select the matching file with `--oof-path`. When using a custom model stem, pass the same `--artifact-stem` to training, evaluation and calibration. Run inference with a fresh `TEST_` identifier and the candidate processed directory as `--out_dir`. Compare held-out performance and calibration, verify feature and prediction parity on raw demos, and rebuild and verify the desktop backend before replacing the release. A small pilot is sufficient to test the pipeline but cannot support promotion.
