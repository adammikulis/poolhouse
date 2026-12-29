"""Actual setup HTTP authorization and durable receipts, with compute held off."""
import http.client
import json
from types import SimpleNamespace

import pytest
from launch_support import browser as browser_headers
from service_kit import node_binary, studio_node  # noqa: F401  (fixtures)
from test_fleet_initial_setup import initial
from testfarm_kit import devices as nodes, found

from poolhouse import lock
from poolhouse.fleet import setup_context, setup_preparation
from poolhouse.fleet.models import Models
from poolhouse.fleet.session import COOKIE, parse_cookie

pytestmark = pytest.mark.redteam
PREFIX = '/ui/setup/prepare'


@pytest.fixture
def preparing(serving, tmp_path, monkeypatch, studio_node):  # noqa: F811
    root = tmp_path / 'setup-state'
    root.mkdir(mode=0o700)
    serving.ui.root = root
    status, _, headers = initial(serving)
    assert status == 200
    cookie = headers['Set-Cookie'].split(';')[0]
    store = tmp_path / 'models'
    store.mkdir()
    model = store / 'fixture.gguf'
    model.write_bytes(b'GGUF-fixture-metadata-only')
    info = model.stat()
    row = {'path':str(model), 'name':model.name, 'servable':True, 'capabilities':{'chat':True},
           'size_bytes':info.st_size, 'mtime':info.st_mtime, 'context_length':2048, 'files':[]}
    serving.ui.models = Models(store=store, roots=[store])
    monkeypatch.setattr(serving.ui.models, 'library', lambda: [row])
    monkeypatch.setattr(setup_preparation.llama, 'ensure_server', lambda *a, **k: pytest.fail('Unexpected runtime installation'))
    case = SimpleNamespace(serving=serving, cookie=cookie,
                           body={'model_id':setup_preparation._model_id(row), 'download':False,
                                 'idempotency_key':'a' * 32})
    with lock.held(root / 'setup-install.lock'):
        try:
            yield case
        finally:
            with serving.ui.sessions._lock:
                serving.ui.sessions._sessions.clear()
    jobs = serving.ui.setup_queue
    worker = jobs._worker if jobs is not None else None
    if worker is not None:
        worker.join(timeout=5)
        assert not worker.is_alive()


def call(case, path=PREFIX, *, method='POST', body=None, headers=None, **options):
    sent = browser_headers(case.serving) if method == 'POST' else {'Sec-Fetch-Site':'same-origin'}
    return case.serving.call(path, method=method, body=body, headers={**sent, **(headers or {})},
                            cookie=options.pop('cookie', case.cookie), **options)


def start(case):
    status, row, headers = call(case, body=case.body)
    assert status == 200, row
    assert headers['Cache-Control'] == 'no-store'
    return row


def raw(case, text):
    connection = http.client.HTTPConnection('127.0.0.1', case.serving.port, timeout=10)
    try:
        connection.request('POST', PREFIX, text, {'Content-Type':'application/json', 'X-Poolhouse-UI':'1',
                           'Cookie':case.cookie, **browser_headers(case.serving)})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def test_actual_originless_status_and_duplicate_submission_share_one_job(preparing):
    case = preparing
    first = start(case)
    assert start(case)['id'] == first['id']
    assert len(case.serving.ui.setup_queue.all()) == 1
    status, current, headers = call(case, PREFIX + '/' + first['id'], method='GET')
    assert status == 200 and current['id'] == first['id']
    assert current['can_cancel'] is True and current['result']['chat_ready'] is False
    assert 'binding' not in json.dumps(current) and 'idempotency_key' not in json.dumps(current)
    assert headers['Cache-Control'] == 'no-store'
    assert call(case, PREFIX + '/' + first['id'] + '/cancel', body={})[1]['can_cancel'] is False
    assert call(case, PREFIX + '/' + first['id'] + '/cancel', body={})[0] == 200
    assert len(case.serving.ui.setup_queue.all()) == 1


@pytest.mark.parametrize('headers', [
    {'Origin':'null'}, {'Origin':'http://foreign.invalid'}, {'Sec-Fetch-Site':'cross-site'},
    {'Authorization':'Bearer agent'}, {'X-Poolhouse-Token':'agent'}, {'X-Poolhouse-Agent':'agent'},
    {'X-Poolhouse-UI':'0'}, {'Host':'[malformed'}, {'Host':'127.0.0.1:1'},
    {'Host':'present@127.0.0.1:1'}, {'Host':'127.0.0.1:1/path'},
])
def test_status_denies_foreign_headers_before_loading_jobs(preparing, headers):
    status, _, _ = call(preparing, PREFIX + '/' + 'c' * 32, method='GET', headers=headers)
    assert status == 403
    assert preparing.serving.ui.setup_queue is None


def test_originless_get_never_admits_originless_post_or_head(preparing):
    assert call(preparing, method='POST', body=preparing.body,
                headers={'Origin':'', 'Sec-Fetch-Site':'same-origin'})[0] == 403
    assert call(preparing, PREFIX + '/' + 'c' * 32, method='HEAD')[0] == 405
    assert call(preparing, PREFIX + '/' + 'c' * 32, method='GET', ui_header=False)[0] == 403
    assert preparing.serving.ui.setup_queue is None


@pytest.mark.parametrize('kind', ['missing', 'forged', 'expired', 'noncredentialed', 'token'])
def test_status_does_not_confuse_lost_sessions_with_credential_authority(preparing, kind):
    ui = preparing.serving.ui
    if kind == 'expired':
        ui.sessions.get(parse_cookie(preparing.cookie)).expires_at = 0
        cookie = preparing.cookie
    elif kind in {'noncredentialed', 'token'}:
        held = ui.sessions.open('token' if kind == 'token' else 'browser', 'token' if kind == 'token' else '')
        cookie = ui.sessions.cookie_header(held).split(';')[0]
    else:
        cookie = '' if kind == 'missing' else COOKIE + '=forged'
    status, _, _ = call(preparing, PREFIX + '/' + 'c' * 32, method='GET', cookie=cookie)
    assert status == (403 if kind in {'noncredentialed', 'token'} else 401)
    assert ui.setup_queue is None


def test_new_current_owner_can_inspect_but_cannot_cancel_an_original_request(preparing):
    first = start(preparing)
    ui = preparing.serving.ui
    session = ui.sessions.open('setup', 'launch-ticket')
    cookie = ui.sessions.cookie_header(session).split(';')[0]
    status, row, _ = call(preparing, PREFIX + '/' + first['id'], method='GET', cookie=cookie)
    assert status == 200 and row['can_cancel'] is False
    assert row['result']['historical'] is True and 'model' not in row['result']
    assert call(preparing, PREFIX + '/' + first['id'] + '/cancel', body={}, cookie=cookie)[0] == 403
    assert preparing.serving.ui.setup_queue.get(first['id'])['cancel_requested'] is False


@pytest.mark.parametrize('body', [
    {}, {'download':1}, {'download':float('nan')}, {'model_id':False},
    {'project_id':'../outside'}, {'project_id':True}, {'source':'file:///outside'},
])
def test_malformed_selection_never_enqueues_work(preparing, body):
    selection = {} if not body else {**preparing.body, **body}
    assert call(preparing, body=selection)[0] == 400
    assert preparing.serving.ui.setup_queue is None


@pytest.mark.parametrize('text', [
    'null', '[]', '"text"', ' ' * 65537,
    '{"idempotency_key":"a","idempotency_key":"b","model_id":"x","download":false}',
    '{"idempotency_key":"a","model_id":"x","download":false,"project_id":"x","project_id":"y"}',
])
def test_nonobjects_duplicates_and_oversized_body_are_rejected(preparing, text):
    assert raw(preparing, text)[0] == 400
    assert preparing.serving.ui.setup_queue is None


def test_cancel_rejects_options_and_changed_idempotent_selection(preparing):
    first = start(preparing)
    assert call(preparing, body={**preparing.body, 'download':True})[0] == 400
    assert call(preparing, PREFIX + '/' + first['id'] + '/cancel', body={'force':True})[0] == 400
    assert not preparing.serving.ui.setup_queue.get(first['id'])['cancel_requested']


def test_current_context_revocation_during_status_cannot_publish_response(preparing, monkeypatch):
    first = start(preparing)
    service = setup_preparation.service(preparing.serving.ui)
    public = service._public
    def revoke(row, *, binding):
        result = public(row, binding=binding)
        preparing.serving.ui.sessions.get(parse_cookie(preparing.cookie)).expires_at = 0
        return result
    monkeypatch.setattr(service, '_public', revoke)
    assert call(preparing, PREFIX + '/' + first['id'], method='GET')[0] == 403


def test_pool_context_change_invalidates_captured_execution_callback(preparing, node_binary, monkeypatch):  # noqa: F811
    from poolhouse.fleet.routes import Router
    handler = SimpleNamespace(path=PREFIX, command='POST', client_address=('127.0.0.1', 1),
                              server=preparing.serving.httpd,
                              headers={'Cookie':preparing.cookie, 'Host':f'127.0.0.1:{preparing.serving.port}',
                                       'X-Poolhouse-UI':'1', **browser_headers(preparing.serving)})
    context = setup_context.bind(Router(preparing.serving.ui, handler))
    assert context.current() is True
    with nodes(node_binary, 'another') as (other,):
        found(other)                      # a node in a pool of its own
        with monkeypatch.context() as moved:   # the node the daemon holds is now the one in that pool
            moved.setattr(preparing.serving.ui.pool, 'state', other.state)
            assert context.current() is False
        assert context.current() is True
