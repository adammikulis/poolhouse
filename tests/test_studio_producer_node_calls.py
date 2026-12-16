"""One software-source creation must not flood the node with authorization round trips.

Each node call costs 10-20 ms; the producer watcher and the register/activate chain once repeated the whole
authorization (`service_authorize` plus `pool_status`) thousands of times, so creation outlasted its 10 s deadline.
"""
import collections
import socket
import sys
import threading
import time

from service_kit import node_binary, studio_node  # noqa: F401  (fixtures)
from test_studio_producer_factory import runtime_app as _runtime_app
from test_studio_producer_flow import SOURCE, Driver, api

from poolhouse import node_health
from poolhouse.fleet import producer_bootstrap, producer_control, producer_process

runtime_app = _runtime_app
FIXED, PER_SECOND = 150, 150  # node calls: the creation itself, then the 10 Hz watcher at a few decisions a tick


def test_source_creation_makes_few_node_calls(runtime_app, monkeypatch):
    app, cookie, runtime = runtime_app
    monkeypatch.setattr(producer_process, '_command', lambda fd: [sys.executable, '-I', '-B', '-c',
        f'import sys;sys.path.insert(0,{SOURCE!r});from poolhouse.fleet.producer_process import child;child({fd})'])
    with socket.socket(socket.AF_UNIX) as channel:
        channel.connect(runtime.server.bootstrap_path)
        nonce, deadline = 'a' * 64, time.monotonic() + 5
        producer_control.send_frame(channel, {'nonce': nonce}, deadline=deadline)
        anchor = producer_bootstrap.authenticate(app.ui.root, nonce,
            producer_control.receive_frame(channel, deadline=deadline), channel)
    driver = Driver(anchor)
    counts, lock, original = collections.Counter(), threading.Lock(), node_health.call

    def counted(state, method, params=None, *args, **kwargs):
        with lock:
            counts[method] += 1
        return original(state, method, params, *args, **kwargs)

    try:
        offer = driver.call('offer', driver.call('receivers')[0]['id'], 'Generic JSON process')
        api(app, cookie, '/sources')
        monkeypatch.setattr(node_health, 'call', counted)
        started = time.monotonic()
        source = api(app, cookie, '/sources', {'kind': 'webhook', 'provider': 'software-producer',
            'label': 'External software records', 'producer': {'id': offer['id'], 'revision': offer['revision']},
            'idempotency_key': 'source-create'})['source']
        elapsed = time.monotonic() - started
        total = sum(counts.values())
        assert total <= FIXED + PER_SECOND * elapsed, (total, dict(counts), elapsed)
        assert source['available'], source
    finally:
        monkeypatch.setattr(node_health, 'call', original)
        driver.close()
        runtime.close()


def test_a_snapshot_never_outlives_its_decision(tmp_path, monkeypatch):
    """Within one decision the node is asked once; the next decision asks again, so a revocation is seen at once."""
    from poolhouse.fleet.service_pool import Pool
    answers = iter(['first', 'second', 'third'])
    asked = []

    def node(state, method, params=None, **_):
        asked.append(method)
        return next(answers)

    monkeypatch.setattr(node_health, 'call', node)
    pool = Pool(tmp_path)
    with pool.snapshot():
        with pool.snapshot():
            assert pool._call('pool_status') == 'first'
        assert pool._call('pool_status') == 'first'
    assert pool._call('pool_status') == 'second'
    assert asked == ['pool_status', 'pool_status']
