"""Build split-specific player features without fitting on held-out demos.

Only raw encounter tensors can be shared across partitions. A validation split
needs **two** kinds of predictions: cross-fitted scores for its training rows,
and scores from the refitted training-only network for its validation rows.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from src.utils.feature_contract import FEATURE_CONTRACT_VERSION, LONG_RANGE_METRES, artifact_digest, encounter_version
from src.utils.training_mode import player_features_summary_path


def checked_summary(table: Path, mode: str) -> dict:
    path = player_features_summary_path(table.parent, mode)
    summary = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    version = summary.get("filters", {}).get("feature_contract_version", 1)
    if version not in (1, FEATURE_CONTRACT_VERSION) or summary.get("train_data_mode", mode) != mode:
        raise ValueError(f"Unexpected player feature contract: {path}")
    if (version == FEATURE_CONTRACT_VERSION or "table_sha256" in summary) and summary.get("table_sha256") != artifact_digest(table):
        raise ValueError("Player table does not match its aggregate summary. Rebuild player features.")
    if version == FEATURE_CONTRACT_VERSION and summary["filters"].get("long_range_metres") != LONG_RANGE_METRES:
        raise ValueError("Unexpected distance units in aggregate summary")
    return summary


def stack_manifest(root: Path, mode: str, summary: dict, *, final_training: bool) -> dict:
    """Verify artifact linkage before using OOF columns for the final fit."""
    from src.models.encounter_nn import encounter_model_artifacts, encounter_player_feature_path

    files = encounter_model_artifacts(root / "models", mode)
    path = files["manifest"]
    data = json.loads(path.read_text(encoding="utf8"))
    version = summary.get("filters", {}).get("feature_contract_version", 1)
    if (data.get("train_data_mode") != mode or data.get("max_demos") not in (None, "")
            or data.get("encounter_version", 1) != version):
        raise ValueError("Incompatible or capped encounter network. Train the NN and reaggregate.")
    if version == FEATURE_CONTRACT_VERSION or final_training:
        if summary.get("encounter_manifest_sha256") != artifact_digest(path):
            raise ValueError("Player table lacks matching NN provenance. Train the NN and reaggregate.")
        if data.get("player_features_sha256") != artifact_digest(encounter_player_feature_path(root, mode)):
            raise ValueError("Encounter OOF features do not match the NN manifest")
        for key in ("model", "features", "preproc"):
            if data.get("artifacts_sha256", {}).get(key) != artifact_digest(files[key]):
                raise ValueError(f"Encounter NN {key} does not match the training manifest")
    return data


class EncounterStack:
    def __init__(self, players, encounters, columns, raw, args, checkpoint_dir=None):
        from scripts import train_encounter_nn as nn

        self.players = players[["demo_id", "attacker_steamid"]].astype(str).reset_index(drop=True)
        self.players["attacker_steamid"] = self.players.attacker_steamid.str.strip()
        if "label" in players:
            keys = ["demo_id", "attacker_steamid"]
            targets = self.players.assign(player_label=players["label"].to_numpy())
            labels = encounters[keys + ["label"]].drop_duplicates()
            matched = targets.merge(labels, on=keys, validate="one_to_one")
            if (matched.player_label != matched.label).any():
                raise ValueError("Encounter labels disagree with the corresponding player labels")
        self.encounters = encounters
        self.columns = columns
        self.raw = raw
        self.args = args
        self.checkpoint_dir = None
        if checkpoint_dir:
            # Include all inputs (including row order) that could change an NN
            # score. No fitted network or transform is shared across splits.
            stamp = hashlib.sha256()
            for module in (__file__, nn.__file__, nn.encounter_nn_mod.__file__):
                stamp.update(Path(module).read_bytes())
            stamp.update(json.dumps([vars(args), columns, nn.torch.__version__, pd.__version__, np.__version__],
                                    sort_keys=True).encode())
            for frame in (self.players, encounters):
                stamp.update(pd.util.hash_pandas_object(frame, index=False).to_numpy().tobytes())
            if raw is not None:
                stamp.update(np.ascontiguousarray(raw))
            self.checkpoint_dir = Path(checkpoint_dir) / "encounter" / stamp.hexdigest()[:24]
            self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def load(cls, df, mode, summary, manifest, device, checkpoint_dir):
        from scripts import train_encounter_nn as nn

        if device == "cuda" and not nn.torch.cuda.is_available():
            raise RuntimeError("CUDA requested for the encounter network, but PyTorch CUDA is unavailable")
        args = argparse.Namespace(
            model_type=manifest["model_type"], seq_len=int(manifest["seq_len"]),
            device=device, temporal_workers=1, rebuild_temporal_cache=False, pilot_summary=None,
            **{**nn.NN_DEFAULTS, **manifest.get("nn_hyperparameters", {})},
        )
        if args.model_type not in ("temporal_cnn", "mlp"):
            raise ValueError(f"Unsupported encounter model type: {args.model_type}")
        rows = nn._load_labeled_encounters(mode)
        if encounter_version(rows) != summary.get("filters", {}).get("feature_contract_version", 1):
            raise ValueError("Encounter tables and player features have different window contracts")
        if "windows_sha256" in manifest and manifest["windows_sha256"] != nn._window_digest(rows):
            raise ValueError("Encounter windows changed after NN training. Train the NN and reaggregate.")
        columns, raw = nn._prepare_features(rows, mode, args)
        if "inputs_sha256" in manifest and manifest["inputs_sha256"] != nn._inputs_digest(rows, columns, raw):
            raise ValueError("Encounter inputs changed after NN training. Train the NN and reaggregate.")
        return cls(df, rows, columns, raw, args, checkpoint_dir)

    def _predict_split(self, train, test):
        from scripts import train_encounter_nn as nn

        train_ids = set(self.players.demo_id.iloc[train])
        test_ids = set(self.players.demo_id.iloc[test])
        if not train_ids.isdisjoint(test_ids):
            raise ValueError("Encounter validation demos overlap training")
        fit = np.flatnonzero(self.encounters.demo_id.isin(train_ids))
        hold = np.flatnonzero(self.encounters.demo_id.isin(test_ids))
        fit_df = self.encounters.iloc[fit]
        if set(fit_df.demo_id) != train_ids or set(self.encounters.demo_id.iloc[hold]) != test_ids:
            raise ValueError("Encounter tables missing for one or more evaluated demos")
        raw = None if self.raw is None else self.raw[fit]
        nn.torch.manual_seed(nn.RANDOM_STATE)
        # _cross_fit chooses stopping epochs using only the fit demos. Use
        # their median for the full refit, just as in train_encounter_nn.
        oof, _, epochs = nn._cross_fit(fit_df, self.columns, raw, self.args)
        state, preproc = nn._fit_full_model(fit_df, self.columns, epochs, self.args, raw_x=raw)
        del raw
        model = nn.build_model(input_dim=len(self.columns), model_type=self.args.model_type)
        model.load_state_dict(state)
        model.to(self.args.device)
        features = (preproc.transform_array(self.raw[hold]) if self.raw is not None
                    else preproc.transform_frame(self.encounters.iloc[hold]))
        pred = nn.predict_probabilities(model, features, batch_size=self.args.batch_size, device=self.args.device)
        scored = self.encounters.iloc[np.concatenate([fit, hold])].copy()
        scored["encounter_nn_score"] = np.concatenate([oof, pred])
        if not np.isfinite(scored.encounter_nn_score).all():
            raise ValueError("Encounter net produced non-finite predictions")
        return nn.aggregate_encounter_scores(nn._augment_scored_encounters(scored)), epochs

    def frame(self, X, train, test):
        """Return a private matrix covering only this split for all candidates."""
        cols = [c for c in X if c.startswith("enn_")]
        rows = np.concatenate([train, test])
        path = None
        if self.checkpoint_dir:
            key = hashlib.sha256(json.dumps([train.tolist(), test.tolist(), cols]).encode()).hexdigest()
            path = self.checkpoint_dir / f"{key}.npz"
        if path and path.exists():
            with np.load(path, allow_pickle=False) as saved:
                scores, epochs = saved["scores"], int(saved["epochs"])
        else:
            features, epochs = self._predict_split(train, test)
            joined = self.players.iloc[rows].merge(
                features, on=["demo_id", "attacker_steamid"], how="left", sort=False, validate="one_to_one"
            )
            # A player with no encounter rows gets the same missing treatment
            # as the ordinary left join in aggregation and inference.
            scores = joined[cols].fillna(0.0).to_numpy(dtype=float)
            if path:
                with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                    np.savez(tmp, scores=scores, epochs=epochs)
                Path(tmp.name).replace(path)
        frame = X.copy()
        frame[cols] = np.nan
        frame.iloc[rows, frame.columns.get_indexer(cols)] = scores
        return frame, epochs
