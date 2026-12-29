"""Actual Fleet sockets enforce person authority before task mutations."""

import pytest
from person_kit import person_session

from poolhouse.board.jobs import Jobs

pytest_plugins = ["node_kit", "person_kit"]
pytestmark = pytest.mark.redteam


def post(server, body, **options):
    return server.call('/ui/jobs', method='POST', body=body,
                       headers={'Origin': f'http://127.0.0.1:{server.port}',
                                **options.pop('headers', {})}, **options)


def test_person_creates_native_graph_task_without_browser_credentials(tasks_ui):
    server, node = tasks_ui
    code, task, _ = post(server, {'spec': {'title': 'Replay', 'acceptance': ['Replay passes']}})
    session = person_session(node)
    assert code == 200 and task['created_by'] == session.name
    assert (task['origin'], task['boxed']) == ('person', False)
    assert Jobs(session).get(task['id'])['state'] == 'queued'
    code, result, _ = server.call('/ui/jobs')
    assert code == 200 and len(result['jobs']) == 1
    assert session.token not in str(result)


def test_a_task_made_through_the_node_is_in_the_page_and_the_page_task_is_on_the_node(tasks_ui):
    server, node = tasks_ui
    lead = node.member('lead')
    made = Jobs(node.session(lead)).submit({'title': 'From the command line', 'acceptance': ['Seen']})
    code, result, _ = server.call('/ui/jobs')
    assert code == 200 and [t['id'] for t in result['jobs']] == [made['id']]
    code, shown, _ = server.call(f"/ui/jobs?id={made['id']}")
    assert code == 200 and shown['title'] == 'From the command line'
    code, page_made, _ = post(server, {'spec': {'title': 'From the page', 'acceptance': ['Seen']}})
    assert page_made['id'] in {t['id'] for t in Jobs(node.session(lead)).list()['jobs']}


@pytest.mark.parametrize('options', [{'ui_header': False},
    {'headers': {'Origin': 'https://foreign.example'}},
    {'headers': {'Sec-Fetch-Site': 'cross-site'}}])
def test_foreign_page_cannot_create_tasks(tasks_ui, options):
    server, node = tasks_ui
    assert post(server, {'spec': {'title': 'Hostile', 'acceptance': ['x']}}, **options)[0] == 403
    assert Jobs(person_session(node)).list()['jobs'] == []


def test_joined_unsigned_and_browser_claims_are_refused(tasks_ui, monkeypatch):
    server, node = tasks_ui
    monkeypatch.setattr(server.ui, 'founded', lambda: True)
    assert post(server, {'spec': {'title': 'x', 'acceptance': ['x']}}, cookie='')[0] == 401
    cookie = server.ui.sessions.cookie_header(server.ui.sessions.open('person', 'launch-ticket'))
    assert post(server, {'action': 'claim', 'token': 'worker', 'allocation_id': 'fake'}, cookie=cookie)[0] == 400
    assert Jobs(person_session(node)).list()['jobs'] == []


@pytest.mark.parametrize('body', [[], None, {'action': 'create', 'spec': None},
    {'action': 'review', 'id': '../escape', 'decision': {}}, {'spec': {}, 'identity': 'worker'}])
def test_malformed_requests_and_identity_overrides_do_not_mutate(tasks_ui, body):
    server, node = tasks_ui
    assert post(server, body)[0] == 400
    assert server.call('/ui/jobs', method='DELETE')[0] == 405
    assert Jobs(person_session(node)).list()['jobs'] == []
