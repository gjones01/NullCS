"""Make ``main/`` importable as the source root for the research tests."""
from __future__ import annotations

import sys
from pathlib import Path

MAIN_ROOT = Path(__file__).resolve().parents[1]
if str(MAIN_ROOT) not in sys.path:
    sys.path.insert(0, str(MAIN_ROOT))
