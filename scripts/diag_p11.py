"""Throwaway: print the probe's own record for the attempts that fail, then run the open box test."""
import sys

import pytest

from poolhouse.isolation import proof

real = proof._judge


def judge(name, record, profile, held):
    ok, observed = real(name, record, profile, held)
    if not ok:
        print("DIAG-FAILED", name, record, flush=True)
    return ok, observed


proof._judge = judge
sys.exit(pytest.main(["tests/test_redteam_open_box.py", "-x", "-s", "-q", "-p", "no:cacheprovider", "--tb=line"]))
