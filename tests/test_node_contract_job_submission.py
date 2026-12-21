"""Fixed repair wire boundaries; no runtime execution or authority is simulated."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
load = importlib.import_module("node_contract.load").load
check = importlib.import_module('node_contract.wire').check


@pytest.fixture(scope='module')
def declaration():
    meta, rows, _ = load(ROOT / 'contracts/node')
    evidence = json.loads((ROOT / 'contracts/node/domain-evidence/job_submission.json').read_text())
    return meta, rows, evidence


def test_fixed_repair_wire_vectors_refuse_execution_and_approval_injection(declaration):
    _, rows, evidence = declaration
    for vector in evidence['shape_vectors']['accepted']:
        check(rows, vector['type'], vector['value'])
    for vector in evidence['shape_vectors']['refused']:
        with pytest.raises(ValueError):
            check(rows, vector['type'], vector['value'])


def test_frozen_plan_stays_private_and_claimed_phase_is_not_authority(declaration):
    _, rows, _ = declaration
    plan = next(row for row in rows if row['name'] == 'JobFrozenRepairPlan')
    assert plan['visibility'] == 'private'
    # Wire decoding accepts observations; it does not execute or validate a commit transition.
    claim = {'kind': 'verified_installed', 'value': {}}
    check(rows, 'JobPreparationEffect', claim)
