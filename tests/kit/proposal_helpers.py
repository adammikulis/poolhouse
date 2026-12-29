"""Shared proposal fixture factory for node-contract test files."""
from __future__ import annotations

import json
import sys
from importlib import import_module
from pathlib import Path

import pytest


def proposal_fixture(evidence_name: str):
    """Return a module-scoped pytest fixture that loads the node contract and domain evidence."""
    ROOT = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(ROOT / 'scripts'))
    load = import_module('node_contract.load').load

    @pytest.fixture(scope='module')
    def proposal():
        meta, rows, _ = load(ROOT / 'contracts/node')
        evidence = json.loads((ROOT / 'contracts/node' / 'domain-evidence' / evidence_name).read_text())
        return meta, rows, evidence

    proposal.__name__ = 'proposal'
    return proposal