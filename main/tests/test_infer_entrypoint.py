import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("awpy")


def _load_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "infer_demo_from_path.py"
    spec = importlib.util.spec_from_file_location("infer_demo_from_path", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_command_delegates_to_the_canonical_pipeline():
    module = _load_module()
    out_dir = Path("audit_tmp") / "processed"
    cmd = module.build_pipeline_command(
        Path("audit_tmp") / "match.dem",
        "TEST_20260101_000000_abcdef",
        out_dir,
        "xgb_player_level_cs2cd.json",
    )
    assert any(str(part).endswith("run_infer_pipeline.py") for part in cmd)
    assert cmd[cmd.index("--demo_id") + 1] == "TEST_20260101_000000_abcdef"
    assert cmd[cmd.index("--out_dir") + 1] == str(out_dir)
    assert cmd[cmd.index("--model-artifact") + 1] == "xgb_player_level_cs2cd.json"


def test_command_omits_model_flag_when_not_requested():
    module = _load_module()
    cmd = module.build_pipeline_command(Path("audit_tmp") / "match.dem", "TEST_20260101_000000_abcdef", Path("audit_tmp") / "processed")
    assert "--model-artifact" not in cmd
