"""Time the production temporal builder in a fresh process and hash its tensor."""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
from pathlib import Path
import sys
import time

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.models.encounter_nn import build_temporal_sequences_for_demo, _load_match_for_demo_id


def peak_rss_bytes():
    if sys.platform != "win32":
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                    ("peak_working_set", ctypes.c_size_t), ("other", ctypes.c_size_t * 7)]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return counters.peak_working_set


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("encounters", type=Path)
    parser.add_argument("--reuse-indexes", action="store_true", help="Time just the temporal step with prebuilt match indexes.")
    args = parser.parse_args()
    rows = pd.read_parquet(args.encounters)
    indexes = _load_match_for_demo_id(rows.demo_id.iloc[0]) if args.reuse_indexes else None
    start = time.perf_counter()
    tensor = build_temporal_sequences_for_demo(rows, seq_len=32, indexes=indexes)
    print(json.dumps(dict(demo=rows.demo_id.iloc[0], shape=tensor.shape, seconds=time.perf_counter()-start,
                          peak_rss_bytes=peak_rss_bytes(), sha256=hashlib.sha256(tensor).hexdigest())))
