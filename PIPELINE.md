# Pipeline

For the **beta 5** training sequence, use [the full rebuild steps](docs/DeepSeekValidation.md#rebuilding-a-candidate). They cover both datasets, nested CNN and XGBoost selection, evaluation and sigmoid calibration. The commands below document individual tools and historical experiments.

Run commands at the repository root with the existing `NewAnubisTri/.venv`
interpreter. The historical player table is frozen. The current builder cannot
reconstruct all its embedded neural-network features.

## Data flow

```text
raw demos
  -> parsed per-demo zips (parquet tables)
  -> engagement rows per demo
  -> encounter windows and window-model scores
  -> player-demo feature table
  -> grouped model training
  -> out-of-fold reports and ranked review output
```

## Commands

The following are separate research entry points. The first two handle the
local demo path. They cannot rebuild the CS2CD dataset. Use an isolated
processed directory with its own demos, labels, model inputs and feature list
for a new candidate. Training and default evaluation both fit models.

```powershell
python main/src/parse/parse_demos_awpy_api.py
python main/src/features/build_engagement_features.py
python main/src/features/aggregate_player_features.py
python main/scripts/train_xgb_gridcv.py
python main/scripts/evaluate_xgb_gridcv.py
```

Inference and explanation:

```powershell
python main/scripts/run_infer_pipeline.py --dem_path path\to\match.dem
python main/scripts/infer_demo_from_path.py --dem path\to\match.dem
python main/scripts/explain_demo.py --demo CDemo3
python main/scripts/explain_demo.py --demo CDemo3 --steamid 76561198762460140
```

`run_infer_pipeline.py` is the full inference path (it also scores encounter
windows). `infer_demo_from_path.py` delegates to that pipeline. The demo's
`eligibility.json` lists excluded players. The report manifest records the
model-specific distance cutoff, parser provenance and eligibility.

## Historical frozen-table evaluation

The local December comparison uses
`main/data/web_validation/audit-nested-1213/{contract,without_lobby}`.
These experiment artifacts are excluded from the public repository. Each directory holds its own `player_features_cs2cd.parquet` and
`models/xgb_player_level_cs2cd_features.txt`. Both table copies must match
the golden SHA-256 in `main/tests/test_feature_contract.py`. The second
feature file omits only `n_players` and `kills_per_player` in the existing order.

For an approved repeat, prepare fresh experiment directories with those
inputs. Run this in a dedicated PowerShell session, setting the path to each
experiment in turn. The example uses local CUDA and two XGBoost CPU threads.
It fits 1,085 models per feature list on a fresh run.

```powershell
[System.Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
$env:OMP_NUM_THREADS = '2'
$env:MKL_NUM_THREADS = '1'
$env:OPENBLAS_NUM_THREADS = '1'
$env:CLARITY_PROCESSED_DIR = (Resolve-Path 'main/data/web_validation/my-experiment/contract').Path
NewAnubisTri/.venv/Scripts/python.exe -u main/scripts/evaluate_xgb_gridcv.py --train-data cs2cd --device cuda --search-jobs 1 --xgb-jobs 2 --rest-seconds 0.15 --checkpoint-dir "$env:CLARITY_PROCESSED_DIR/cuda-checkpoints" --write-oof-parquet
```

For regression testing set `NULLCS_OOF_BENCHMARK_DIR` to the parent of the
`contract` and `without_lobby` runs, then run the test suite below. An explicit
path makes missing results fail. Without that setting, the regression test
uses the local December results when available and skips missing artifacts.

The evaluator checks the fitted booster device. A CPU-backed pandas input
can trigger an XGBoost DMatrix prediction warning. Candidate checkpoints
use a hash of the data, groups, labels, weights, configuration, selection
code and library versions. A resume still refits the winning model in each
outer fold. Use a clean checkpoint directory for an independent repeat.
`models/*_eval_summary.json` contains the version stamp, chosen parameters,
risk thresholds and stratified intervals. Ranked CSVs under `reports/`
contain raw scores, cross-fitted calibration and risk. `--use-saved-model`
is an in-sample diagnostic under `reports/insample/`.

For a separately approved NN pilot, use `train_encounter_nn.py --train-data
cs2cd --epochs 1 --pilot-summary <new-json>` with a matching temporal
cache. The pilot exits before saving a fitted model or exporting a stack.

## Key artifacts

| Artifact | What it is |
| --- | --- |
| `main/data/processed/demos/<demo_id>/engagement_features.parquet` | one row per engagement |
| `main/data/processed/player_features_cs2cd.parquet` | player-demo feature table |
| `main/data/processed/models/xgb_player_level_cs2cd.json` | model used by inference (pinned) |
| `main/data/processed/models/xgb_player_level_cs2cd_features.txt` | the 449-feature contract |
| `main/data/processed/models/xgb_player_level_cs2cd_eval_summary.json` | historical evaluation summary |
| `main/data/processed/models/encounter_nn_cs2cd_training_manifest.json` | window-model summary |
| `main/data/processed/reports/encounter_nn_cs2cd_oof_encounters.parquet` | window scores, out-of-fold |
| `main/data/processed/reports/ranked_player_demo_suspicion_oof_cs2cd.csv` | ranked players plus evidence |
| `main/data/processed/reports/ranked_demo_suspicion_oof_cs2cd.csv` | ranked demos, top-k summary |

## Tests

```powershell
python -m pytest main/tests main/ui/api/tests -q
powershell -ExecutionPolicy Bypass -File main/ui/web/scripts/prepare-desktop-backend.ps1 -VerifyOnly
python main/scripts/check_desktop_parity.py --demo path\to\match.dem --work path\to\new-check-directory
python main/scripts/check_infer_determinism.py --dem_path path\to\match.dem
python main/scripts/check_web_integration.py --site http://127.0.0.1:3000 --demo path\to\match.dem
python main/scripts/benchmark_temporal.py main/data/processed/demos/CS2CD_PROLEGIT_Pro001/encounters.parquet
```

The web check needs a running local site and worker and uploads the specified
demo twice. Use only a trusted instance. The desktop comparison needs an
empty workspace and a built backend. Run the temporal benchmark in separate
processes with identical thread limits. `--reuse-indexes` excludes index
construction from the timer. Peak working set includes process startup.

`main/tests` covers the research contracts: side normalisation, ranking metrics,
label-permutation invariance of the feature table, single-demo vs multi-demo
aggregation parity with persisted shrinkage constants, the dead-feature allowlist,
and inference entry-point delegation. UI/transport tests live under
`main/ui/api/tests`.

## House rules worth knowing

- Inference loads the pinned artifact (`xgb_player_level_cs2cd`). Point it elsewhere
  with `--model-artifact`, `NULLCS_MODEL_ARTIFACT` or `NULLCS_DEFAULT_MODEL_STEM`.
- Training locks the feature list to the mode contract by default. Use
  `--feature-list-path` to pin a different list, or `--no-feature-list-lock` for the
  old auto-select behaviour.
- `GroupKFold` groups by `demo_id`. It is not a chronological split.
- Default evaluation fits grouped outer and inner folds. Keep the saved-model
  diagnostic separate from evaluation.
- Some older scripts still use hardcoded absolute paths.