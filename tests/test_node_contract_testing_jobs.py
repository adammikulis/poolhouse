"""Managed-test selector/shape boundaries only; no collection or test workload runs."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
load = importlib.import_module('node_contract.load').load
check = importlib.import_module('node_contract.wire').check


@pytest.fixture(scope='module')
def proposal():
    meta, rows, _ = load(ROOT / 'contracts/node')
    evidence = json.loads((ROOT / 'contracts/node/domain-evidence/testing_jobs.json').read_text())
    return meta, rows, evidence


def test_plain_exact_selector_accepts_parameter_punctuation_but_not_commands(proposal):
    _, rows, evidence = proposal
    for vector in evidence['shape_vectors']['accepted']:
        check(rows, vector['type'], vector['value'])
    for vector in evidence['shape_vectors']['refused']:
        with pytest.raises(ValueError):
            check(rows, vector['type'], vector['value'])
    check(rows, 'TestingExactSelector', 'tests/test_unit.py::test_item[a*b]')


def test_managed_data_does_not_export_plans_or_grant_source_execution(proposal):
    meta, rows, _ = proposal
    for name in ('JobFrozenTestingPlan', 'JobFrozenTestingCollectionPlan', 'JobTestingPlanStages'):
        assert next(row for row in rows if row['name'] == name)['visibility'] == 'private'
    assert 'TestExecutionPermit' not in {row['name'] for row in rows}
    check(rows, 'TestingReportedOutcome', {'kind': 'passed', 'value': {}})
    operations = {row['name']: row for row in meta['operations']}
    assert not any(name.startswith('testing.') for name in operations)
    assert {
        'testing-admission-and-execution-permission-before-collection-code',
        'testing-collection-fence-and-unknown-custody-before-any-project-code',
        'testing-resolve-one-unique-catalog-unit-and-freeze-grouped-ids-once',
    } <= set(operations['jobs.prepare']['authorization'])
    assert 'testing-separate-collection-run-and-output-publication-fences' in operations['jobs.preparations.submit']['authorization']


def test_precollection_plan_freezes_hang_and_output_limits_before_discovery(proposal):
    _, rows, _ = proposal
    fields = {field['name']: field['type'] for field in next(
        row for row in rows if row['name'] == 'JobFrozenTestingCollectionPlan')['fields']}
    assert fields['collection_timeout_seconds'] == 'FiniteF64'
    assert fields['collection_output_bytes'] == 'U64'
    assert fields['resource_profile_digest'] == 'JobPreparationDigest'
    assert fields['source'] == 'TestingSourceIdentity'
    assert 'unit' not in fields
