# NullCS

## Windows desktop 0.1.0-beta.5

Download the Windows x64 installer from [GitHub Releases](https://github.com/gjones01/NullCS/releases/tag/v0.1.0-beta.5). This beta is unsigned; Windows may show an unknown-publisher warning. Do not disable security protections. Automatic updates are not configured yet: check Releases for new versions.

Analyze a local CS2 `.dem` up to 1 GiB, review the ranked players, and save a plain-text report. Processing stays on your computer. Scores are research signals, not cheating verdicts. Read [release/setup requirements](DESKTOP_RELEASE.md) and [attributions](NOTICE.md).

Original NullCS code and original model artifacts are GPL-3.0-only; third-party materials retain their own licenses. See [LICENSE](LICENSE). Contributions submitted for inclusion must be available under this license; contributors retain their copyrights.

To build the desktop app, use Windows x64/Python 3.13, install `main/ui/web/scripts/requirements-desktop.lock.txt` in a fresh environment, and set `NULLCS_RELEASE_PYTHON` to its Python executable. Download the matching `nullcs-model-artifacts.zip` release asset, verify it against `SHA256SUMS.txt`, and extract its contents into `main/data/processed/` (the archive includes the `models/` directory). Install the web dependencies with `npm ci` in `main/ui/web`, then run `npm run desktop:build`. The installer does not require an installed Python runtime. Building also requires Rust and the Windows desktop build tools documented in DESKTOP_RELEASE.md.

NullCS reads Counter-Strike 2 demo files and turns them into a ranked list of
players worth a human look, together with the measurements that pushed each score
up.

It is **not** an anti-cheat, **not** a ban system and **not** an automatic verdict.
A high score means "look here first". Nothing more.

## The question

Scoreboard numbers are too coarse. A high headshot rate or a very short reaction
time can be meaningful, but skill, weapon choice, angle, visibility and round
context all move those numbers too. NullCS asks a narrower question:

> Can tick-level demo data surface unusual behaviour for review, while staying
> quiet on legitimate high-skill play?

## How it works

```text
CS2 .dem file
  -> per-tick parse tables
  -> short windows around each engagement
  -> window model (aim, mouse and spotted-state changes before the shot)
  -> per-player match features (449 numbers per player)
  -> ranking model
  -> ranked players plus the evidence rows behind each score
```

Two models, deliberately separate:

1. **Window model (CNN).** Reads short tick sequences around a fight: aim error,
   mouse movement, view/command gaps, spotted flags, movement, shot timing. It scores
   windows, never players.
2. **Ranking model (XGBoost).** Uses 449 per-player numbers, including summaries
   of the window scores, to rank the players inside one demo.

## Current benchmark

Beta 5 ships a retrained encounter CNN, XGBoost ranker and sigmoid calibrator.
We rebuilt 895 replays, merged overlapping hit windows for each attacker and
target, recovered firearm hits in older pro demos and corrected the long-range
cutoff to 38.1 metres. The data yielded 173,072 encounters.

We held out whole matches at every stage of evaluation. Across 6,886 eligible
player records from 860 matches, raw scores reached **0.8043 average precision**
and **0.9617 ROC-AUC**. A labeled player ranked first in 276 of 293 matches
with an eligible positive (94.2%). Random ordering would average 64.4%.

At a review score of 50, 80 of 567 matches without eligible positive labels
had at least one flag. The models missed 197 of 992 positive labels. These
internal estimates depend on the labels and mix of matches. Use scores to
prioritize replay review. See [results and previous runs](RESULTS.md),
[methodology](METHODOLOGY.md) and [rebuild instructions](docs/DeepSeekValidation.md).

## What it tends to find

- Suspicious rows rarely hinge on one event. They show clusters of high-scoring
  engagement windows.
- Fast rifle timing, prefire-like fights and headshot concentration separate some
  positive rows from the baseline.
- Some non-cheater matches still score high, usually high-headshot, fast-reaction
  games. That is expected, and it is only useful if it stays visible and checkable.

## Documentation

- [METHODOLOGY.md](METHODOLOGY.md) - how the data and models are built, in plain language.
- [RESULTS.md](RESULTS.md) - current numbers, what they mean, where it fails.
- [PIPELINE.md](PIPELINE.md) - commands to rebuild everything and where files land.

## Scope

This repository holds research code, documentation and the public site. It does not
ship raw demos, private match data, secrets or enforcement tooling.

## Credits and licence

Built on [`demoparser2`](https://github.com/LaihoE/demoparser) by LaihoE and
contributors. See [NOTICE.md](NOTICE.md) for third-party credits and [LICENSE](LICENSE) for the project licence.
