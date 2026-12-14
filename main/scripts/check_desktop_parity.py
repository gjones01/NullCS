"""Exercise the packaged desktop API and compare its entire ranked CSV to source inference."""
from __future__ import annotations

import argparse
import csv
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path(__file__).resolve().parents[2]
    parser.add_argument("--bundle", type=Path, default=root / "main/ui/web/src-tauri/resources/nullcs-backend")
    parser.add_argument("--demo", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path, help="New directory for logs and both runs")
    args = parser.parse_args()
    bundle = args.bundle.resolve(strict=True)
    demo = args.demo.resolve(strict=True)
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=False)
    data = work / "data"
    processed = data / "processed"
    shutil.copytree(bundle / "main/data/processed", processed)
    key = secrets.token_hex(32)
    # Give both programs identical model and feature-list paths (recorded in the CSV).
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NULLCS_", "CLARITY_"))}
    env.update(NULLCS_PROJECT_ROOT=str(bundle), NULLCS_DESKTOP_MODE="1", NULLCS_ENV="desktop",
               NULLCS_DESKTOP_KEY=key, NULLCS_DESKTOP_DATA_DIR=str(data),
               CLARITY_PROCESSED_DIR=str(processed), NULLCS_UPLOAD_DIR=str(data / "raw_uploads"),
               NULLCS_PIPELINE_EXE=str(bundle / "nullcs-backend.exe"), NULLCS_DESKTOP_PARENT_WATCHDOG="1",
               PYTHONDONTWRITEBYTECODE="1")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    def api(path, body=None):
        payload = None if body is None else json.dumps(body).encode()
        request = Request(f"http://127.0.0.1:{port}/api{path}", data=payload,
                          headers={"X-NULLCS-KEY": key, "Content-Type": "application/json"})
        with urlopen(request, timeout=10) as response:
            return json.load(response)

    exe = str(bundle / "nullcs-backend.exe")
    subprocess.run([exe, "check-runtime"], check=True, cwd=bundle, env=env)
    with (work / "api.log").open("w") as log:
        proc = subprocess.Popen([exe, "api", "--port", str(port)], cwd=bundle, env=env,
                                stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 150
            while True:
                try:
                    api("/health")
                    break
                except URLError:
                    if proc.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError(f"Desktop startup failed. See {log.name}")
                    time.sleep(1)
            job = api("/demo/from-path", {"path": str(demo)})["demo_id"]
            deadline = time.monotonic() + 1800
            while True:
                status = api(f"/demo/{job}/status")
                if status["state"] == "done":
                    break
                if status["state"] == "error" or time.monotonic() > deadline:
                    raise RuntimeError(f"Desktop job {job} failed or timed out: {status.get('error')}")
                time.sleep(2)
            players = api(f"/desktop/demo/{job}/result")["players"]
        finally:
            proc.stdin.close()
            proc.wait(timeout=60)

    ranked = processed / "reports" / job / "ranked_players_infer.csv"
    with ranked.open(encoding="utf-8", newline="") as stream:
        ids = [row["attacker_steamid"] for row in csv.DictReader(stream)]
    if not ids or ids != [p["steamid"] for p in players]:
        raise AssertionError("Desktop result player order differs from the ranked CSV")

    # Move all desktop output aside. Source must regenerate every intermediate.
    desktop_data = work / "desktop-data"
    data.rename(desktop_data)
    shutil.copytree(desktop_data / "processed/models", processed / "models")
    shrinkage = "player_features_cs2cd_shrinkage.json"
    shutil.copy2(root / "main/data/processed" / shrinkage, processed / shrinkage)
    env["NULLCS_PROJECT_ROOT"] = str(root)
    del env["NULLCS_PIPELINE_EXE"]
    with (work / "source.log").open("w") as log:
        subprocess.run([sys.executable, str(root / "main/scripts/run_infer_pipeline.py"),
                        "--dem_path", str(demo), "--demo_id", job, "--out_dir", str(processed)],
                       cwd=root, env=env, check=True, stdout=log, stderr=subprocess.STDOUT)
    for output in (data, desktop_data):
        report = output / "processed/reports" / job
        trace = json.loads((report / "debug_score_trace.json").read_text(encoding="utf-8"))
        manifest = json.loads((report / "infer_manifest.json").read_text(encoding="utf-8"))
        if not manifest.get("parser_provenance") or trace["feature_diagnostics"]["missing_feature_count"]:
            raise AssertionError(f"Incomplete parser provenance or feature contract in {report}")
        if manifest["parser_provenance"].get("demoparser2_version") != version("demoparser2"):
            raise AssertionError(f"Parser version differs from source interpreter in {report}")
        if not trace.get("calibration_used"):
            raise AssertionError(f"Calibrator missing in {report}")
    reference = desktop_data / ranked.relative_to(data)
    packaged, source = reference.read_bytes(), ranked.read_bytes()
    print(f"Desktop {hashlib.sha256(packaged).hexdigest()}  source {hashlib.sha256(source).hexdigest()}")
    if packaged != source:
        raise AssertionError(f"Ranked CSVs differ. See {reference} and {ranked}")
    print(f"Passed desktop API and exact ranked CSV parity for {job} ({len(ids)} players)")


if __name__ == "__main__":
    main()
