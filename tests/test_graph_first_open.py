"""Concurrent first graph opens wait for the database engine to initialize."""

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from poolhouse.graph import cypher


def test_concurrent_first_opens_wait_for_engine_initialization(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    state = {"initializing": False, "race": False}

    def database(_path, **_options):
        if state["initializing"]:
            state["race"] = True
        else:
            state["initializing"] = True
            entered.set()
            assert release.wait(5)
            state["initializing"] = False
        return object()

    engine = SimpleNamespace(Database=database, Connection=lambda _db: object())
    monkeypatch.setattr(cypher.provision, "module", lambda *_: engine)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(cypher.CypherStore, tmp_path / "first", read_only=True)
        assert entered.wait(5)
        second = workers.submit(cypher.CypherStore, tmp_path / "second", read_only=True)
        threading.Event().wait(.1)
        release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert not state["race"]
