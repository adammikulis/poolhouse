"""Dormant previous-runtime wire boundaries; never a quiescence or updater simulation."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

from tests.kit.proposal_helpers import proposal_fixture

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
check = importlib.import_module('node_contract.wire').check

proposal = proposal_fixture('runtime_selection_jobs.json')


def test_previous_runtime_intent_refuses_target_and_fake_handoff_injection(proposal):
    _, rows, evidence = proposal
    for vector in evidence['shape_vectors']['accepted']:
        check(rows, vector['type'], vector['value'])
    for vector in evidence['shape_vectors']['refused']:
        with pytest.raises(ValueError):
            check(rows, vector['type'], vector['value'])


def test_model_data_does_not_export_handoff_or_conflate_selected_and_running(proposal):
    meta, rows, evidence = proposal
    assert not {'RuntimeSelectionHandoffBinding', 'JobFrozenRuntimeSelectionPlan', 'CommitWitness'} & {row['name'] for row in rows if row['visibility'] == 'public'}
    observation = evidence['shape_vectors']['accepted'][2]['value']
    assert observation['running']['kind'] == 'prior_runtime_observed'
    check(rows, 'RuntimeSelectionResult', observation)
    # A syntactically valid committed observation is raw data, not a production witness.
    check(rows, 'RuntimeSelectionBoundaryObservation', {'kind': 'committed', 'value': {}})
    ops = {row['name']: row for row in meta['operations']}
    assert not any(name.startswith('runtime.') for name in ops)
    assert {
        'runtime-selection-real-supported-owned-handoff-before-selection-publication-or-node-replacement',
        'runtime-selection-unsupported-old-node-or-incomplete-writer-coverage-stays-pending-with-old-state',
        'runtime-selection-model-json-idle-counts-or-claims-never-issue-quiescence',
        'runtime-selection-claim-only-holds-are-not-active-work-blockers',
    } <= set(ops['jobs.preparations.submit']['authorization'])
    assert next(row for row in rows if row['name'] == 'JobFrozenRuntimeSelectionPlan')['visibility'] == 'private'
