"""`fleet.work.run` stays split into functions the long-functions gate allows."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gates import long_functions  # noqa: E402


def test_fleet_work_has_no_function_over_80_statements():
    found = [(str(f.path), f.line) for f in long_functions.find(ROOT) if str(f.path).replace("\\", "/").endswith("fleet/work.py")]
    assert found == []
