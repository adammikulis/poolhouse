"""The actor and model-runtime views of the reviewed outcomes, over rows shaped as the ledger's standings give them."""

from poolhouse.workspace.work_dimensions import views

AWARD = {'policy': 'completion-quality-v1', 'currency': 'work-credit', 'base': 10, 'quality_bonus': 0,
         'total': 10, 'quality': []}
"""The award economy.assessment gives for one accepted task without a quality tier (test_work_reputation.py pins it)."""

BROKER = {'protocol': 1, 'source_commit': 'a' * 40, 'source_dirty': False, 'implementation_sha256': 'b' * 64,
          'environment': {'package_version': '0.2.2', 'python': '3.13.5'}, 'source': 'broker-observed'}
"""The broker-observed runtime of an allocation, as task_provenance.snapshot records it on the branch that built this."""


def outcome(*, agent, completion, verified_at, outcome='accepted', provenance=None, award=None, evidence_id=None):
    """One reviewed attempt as `_outcomes` reads it: a contribution row of a ledger standings row."""
    return {'completion': completion, 'agent': agent, 'outcome': outcome, 'verified_at': verified_at,
            'provenance': provenance if provenance is not None else {}, 'award': award,
            'evidence_id': evidence_id, 'source': 'taskboard'}


def team_of(agent, contributions, evidence=None):
    """One ledger standings row: `contributions` as reviewed, `evidence` as {completion: (award, id)}."""
    return {'agent': agent, 'verified_tasks': len(evidence or {}),
            'evidence': [{'completion': completion, 'award': award, 'id': ident}
                         for completion, (award, ident) in (evidence or {}).items()],
            'contributions': list(contributions)}


def award_for(*items):
    """The {completion: (award, id)} map the ledger's evidence gives for these awarded items."""
    return {item['completion']: (item['award'], item['evidence_id']) for item in items if item['award']}


def provenance(model='qwen.gguf', runtime='claude', *, artifact_id=None, device_id=None, alias=None,
               model_source='verified-serving-resource', runtime_source='registered-worker-configuration',
               broker_runtime=None):
    """One task provenance snapshot as the ledger records it: the broker-observed execution of the attempt."""
    return {'model': model, 'runtime': runtime, 'model_source': model_source, 'runtime_source': runtime_source,
            'artifact': {'id': artifact_id, 'source': 'unknown' if artifact_id is None else 'verified'},
            'device_id': device_id, 'alias': alias, 'broker_runtime': broker_runtime}


def test_empty_team_gives_empty_views_and_the_award_policy():
    """An empty team derives no rows and keeps the award policy text as it is."""
    result = views([])
    assert result == {'agents': [], 'models': [],
                      'award_policy': 'one-award-per-task; dimensions are overlapping views'}


def test_agent_rows_come_sorted_by_agent_id():
    """Two agents give two agents rows sorted by id, each carrying its own members."""
    rows = [team_of('worker-b', [outcome(agent='worker-b', completion='b1', verified_at=2.0, award=AWARD,
                                         evidence_id='ev-b1')], {'b1': (AWARD, 'ev-b1')}),
            team_of('worker-a', [outcome(agent='worker-a', completion='a1', verified_at=1.0, award=AWARD,
                                         evidence_id='ev-a1')], {'a1': (AWARD, 'ev-a1')})]
    result = views(rows)
    assert [row['id'] for row in result['agents']] == ['worker-a', 'worker-b']
    assert [row['members'] for row in result['agents']] == [['worker-a'], ['worker-b']]
    assert [row['verified_tasks'] for row in result['agents']] == [1, 1]


def test_verified_tasks_count_only_accepted_outcomes_that_earned_an_award():
    """A rejected attempt and an accepted attempt without an award do not count as verified tasks."""
    accepted = outcome(agent='worker-a', completion='a1', verified_at=1.0, award=AWARD, evidence_id='ev-a1')
    rejected = outcome(agent='worker-a', completion='a2', verified_at=2.0, outcome='rejected', award=AWARD,
                       evidence_id='ev-a2')
    unawarded = outcome(agent='worker-a', completion='a3', verified_at=3.0)
    rows = [team_of('worker-a', [accepted, rejected, unawarded], award_for(accepted, rejected))]
    result = views(rows)
    assert [row['verified_tasks'] for row in result['agents']] == [1]


def test_the_agent_filter_keeps_only_that_agents_outcomes_in_both_views():
    """agent='worker-a' keeps only that agent's outcomes, in the agents view and in the models view."""
    first = outcome(agent='worker-a', completion='a1', verified_at=1.0, award=AWARD, evidence_id='ev-a1',
                    provenance=provenance(model='qwen.gguf'))
    second = outcome(agent='worker-b', completion='b1', verified_at=2.0, award=AWARD, evidence_id='ev-b1',
                     provenance=provenance(model='gemma.gguf'))
    rows = [team_of('worker-a', [first], award_for(first)), team_of('worker-b', [second], award_for(second))]
    result = views(rows, agent='worker-a')
    assert [row['id'] for row in result['agents']] == ['worker-a']
    assert [row['members'] for row in result['models']] == [['worker-a']]
    assert [item['completion'] for row in result['models'] for item in row['evidence']] == ['a1']


def test_two_agents_on_one_model_runtime_and_artifact_share_a_model_row():
    """Two agents who ran the same model, runtime and artifact are one models row with both as members."""
    shared = provenance(model='qwen.gguf', runtime='claude', artifact_id='artifact-1', broker_runtime=BROKER)
    first = outcome(agent='worker-a', completion='a1', verified_at=1.0, award=AWARD, evidence_id='ev-a1',
                    provenance=shared)
    second = outcome(agent='worker-b', completion='b1', verified_at=2.0, award=AWARD, evidence_id='ev-b1',
                     provenance=shared)
    rows = [team_of('worker-a', [first], award_for(first)), team_of('worker-b', [second], award_for(second))]
    result = views(rows)
    assert len(result['models']) == 1
    assert result['models'][0]['members'] == ['worker-a', 'worker-b']


def test_a_different_model_is_another_model_row():
    """A different model on the same runtime and artifact starts another models row."""
    first = outcome(agent='worker-a', completion='a1', verified_at=1.0, award=AWARD, evidence_id='ev-a1',
                    provenance=provenance(model='qwen.gguf', artifact_id='artifact-1'))
    second = outcome(agent='worker-b', completion='b1', verified_at=2.0, award=AWARD, evidence_id='ev-b1',
                     provenance=provenance(model='gemma.gguf', artifact_id='artifact-1'))
    rows = [team_of('worker-a', [first], award_for(first)), team_of('worker-b', [second], award_for(second))]
    result = views(rows)
    assert sorted(row['model'] for row in result['models']) == ['gemma.gguf', 'qwen.gguf']
    assert len(result['models']) == 2


def test_an_unknown_artifact_falls_back_to_the_device_id_for_the_group():
    """Without an artifact id the group keys on the device id, so two devices are two rows."""
    first = outcome(agent='worker-a', completion='a1', verified_at=1.0, award=AWARD, evidence_id='ev-a1',
                    provenance=provenance(artifact_id=None, device_id='device-one'))
    second = outcome(agent='worker-b', completion='b1', verified_at=2.0, award=AWARD, evidence_id='ev-b1',
                     provenance=provenance(artifact_id=None, device_id='device-two'))
    rows = [team_of('worker-a', [first], award_for(first)), team_of('worker-b', [second], award_for(second))]
    result = views(rows)
    assert len(result['models']) == 2
    assert sorted(row['members'] for row in result['models']) == [['worker-a'], ['worker-b']]


def test_an_award_without_provenance_groups_under_the_device_fallback():
    """An outcome whose contribution carries no provenance at all still lands in one model row, with no execution fields."""
    first = outcome(agent='worker-a', completion='a1', verified_at=1.0, award=AWARD, evidence_id='ev-a1',
                    provenance=None)
    second = outcome(agent='worker-a', completion='a2', verified_at=2.0, award=AWARD, evidence_id='ev-a2',
                     provenance=None)
    rows = [team_of('worker-a', [first, second], award_for(first, second))]
    result = views(rows)
    assert len(result['models']) == 1
    assert result['models'][0]['members'] == ['worker-a']
    assert result['models'][0]['model'] is None
    assert result['models'][0]['runtime'] is None


def test_only_the_model_runtime_view_carries_the_execution_details():
    """dimension is 'agent' in one view and 'model-runtime' in the other; only the latter carries the execution fields."""
    first = outcome(agent='worker-a', completion='a1', verified_at=1.0, award=AWARD, evidence_id='ev-a1',
                    provenance=provenance(model='qwen.gguf', runtime='claude', artifact_id='artifact-1',
                                          broker_runtime=BROKER))
    rows = [team_of('worker-a', [first], award_for(first))]
    result = views(rows)
    assert result['agents'][0]['dimension'] == 'agent'
    assert not {'model', 'runtime', 'model_source', 'runtime_source', 'artifact', 'broker_runtime'} \
        & set(result['agents'][0])
    model_row = result['models'][0]
    assert model_row['dimension'] == 'model-runtime'
    assert model_row['model'] == 'qwen.gguf' and model_row['runtime'] == 'claude'
    assert model_row['model_source'] == 'verified-serving-resource'
    assert model_row['runtime_source'] == 'registered-worker-configuration'
    assert model_row['artifact'] == {'id': 'artifact-1', 'source': 'verified'}
    assert model_row['broker_runtime'] == BROKER


def test_the_first_page_holds_twenty_of_twenty_five_newest_first_and_says_five_are_held():
    """25 outcomes with offset=0 give 20 evidence, newest verified_at first, and evidence_held 5."""
    attempts = [outcome(agent='worker-a', completion=f'a{i}', verified_at=float(i), award=AWARD,
                        evidence_id=f'ev-a{i}') for i in range(25)]
    rows = [team_of('worker-a', attempts, award_for(*attempts))]
    result = views(rows, offset=0)
    assert len(result['agents'][0]['evidence']) == 20
    assert result['agents'][0]['evidence_held'] == 5
    assert [item['completion'] for item in result['agents'][0]['evidence']] == [f'a{i}' for i in range(24, 4, -1)]


def test_the_second_page_holds_the_remaining_five_and_holds_nothing():
    """25 outcomes with offset=20 give 5 evidence and evidence_held 0."""
    attempts = [outcome(agent='worker-a', completion=f'a{i}', verified_at=float(i), award=AWARD,
                        evidence_id=f'ev-a{i}') for i in range(25)]
    rows = [team_of('worker-a', attempts, award_for(*attempts))]
    result = views(rows, offset=20)
    assert len(result['agents'][0]['evidence']) == 5
    assert result['agents'][0]['evidence_held'] == 0
    assert [item['completion'] for item in result['agents'][0]['evidence']] == [f'a{i}' for i in range(4, -1, -1)]


def test_an_outcome_without_an_award_carries_award_none_and_is_not_verified():
    """An outcome with no award has award None and does not count as verified, in either view."""
    awarded = outcome(agent='worker-a', completion='a2', verified_at=2.0, award=AWARD, evidence_id='ev-a2')
    unawarded = outcome(agent='worker-a', completion='a1', verified_at=1.0)
    rows = [team_of('worker-a', [unawarded, awarded], award_for(awarded))]
    result = views(rows)
    assert [row['verified_tasks'] for row in result['agents']] == [1]
    by_completion = {item['completion']: item for row in result['agents'] for item in row['evidence']}
    assert by_completion['a1']['award'] is None and by_completion['a1']['evidence_id'] is None
    assert by_completion['a2']['award'] == AWARD and by_completion['a2']['evidence_id'] == 'ev-a2'
    assert [row['verified_tasks'] for row in result['models']] == [1]


def test_each_ledger_row_contributes_its_outcomes_to_the_views():
    """Every row of the team adds its outcomes to the views, not only the first."""
    rows = []
    for agent in ('worker-a', 'worker-b'):
        first = outcome(agent=agent, completion=f'{agent}-1', verified_at=1.0, award=AWARD,
                        evidence_id=f'ev-{agent}-1')
        rows.append(team_of(agent, [first], award_for(first)))
    result = views(rows)
    assert sorted(row['id'] for row in result['agents']) == ['worker-a', 'worker-b']
    assert sorted(item['agent'] for row in result['agents'] for item in row['evidence']) == \
        ['worker-a', 'worker-b']
