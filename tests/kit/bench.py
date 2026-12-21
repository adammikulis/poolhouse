"""What a test of `poolhouse bench` starts from: the files a run reads, the model it asks, and a `serve` that loads nothing.

`tests/conftest.py` imports the fixtures, so every test file may name them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import poolhouse.bench as bench
import poolhouse.client
import poolhouse.graph.conversation as conversation
import poolhouse.hub as hub
import poolhouse.serve
import poolhouse.serve.preflight as preflight
from poolhouse.bench import llamacpp_note
from poolhouse.graph.store import GraphStore
from poolhouse.testing.fakes import FakeConverse, FakePreflight, FakeServe, ScriptedModel, Yielding

# A graph small enough to read at a glance. "compiler" is the point: the word index stems
# it, so "compilers" finds it, and character matching does not -- a lexical miss the store
# catches, which is the difference the bench was not measuring.
TINY = {
    "nodes": [
        {"id": "topic:compiler", "kind": "topic", "label": "compiler", "mentions": 3,
         "attrs": {}},
        {"id": "person:ada", "kind": "person", "label": "Ada Quill", "mentions": 1, "attrs": {}},
    ],
    "edges": [{"source": "person:ada", "target": "topic:compiler", "rel": "interested_in",
               "weight": 1}],
}

WHO = "who works on compilers?"


class Scripted(ScriptedModel):
    """The model the runner's tests hand it: calls look_up for one text in each conversation, then answers, and keeps every message it
    was shown. Takes exactly what the real `Client` takes, bound against it, so that what the tests let through the runner lets through."""

    def __init__(self, base_url: str = "http://127.0.0.1:8080", **settings) -> None:
        super().__init__([("look_up", {"texts": ["compilers"]})], answer="a compiler person", each_conversation=True)
        self.takes_what_client_takes(base_url, **settings)


def iris(question: str = "who?", *, shown: bool = True, **measurement):
    """A row that wanted Iris, and showed her or nobody."""
    from conftest import a_row  # conftest imports this module, so not at its top

    return a_row(question, expected=["person:iris"], shown=["person:iris"] if shown else [], **measurement)


def tiny_store(tmp_path) -> Path:
    where = tmp_path / "graph.ladybug"
    with GraphStore(where) as store:
        store.write(TINY)
    return where


@pytest.fixture
def store(tmp_path) -> Path:
    """Where a test's runs are kept."""
    return tmp_path / "runs.ladybug"


class BenchFiles:
    """The graph, the questions and the kept runs of one test, under its temporary folder."""

    def __init__(self, root: Path, kept: Path, monkeypatch) -> None:
        self.root, self.kept, self.monkeypatch = root, kept, monkeypatch
        self.home = root / "home"
        monkeypatch.setenv("POOLHOUSE_BENCH_HOME", str(self.home))  # never ~/.poolhouse

    def graph(self, data: dict = TINY) -> str:
        where = self.root / "g.json"
        where.write_text(json.dumps(data))
        return str(where)

    def questions(self, *texts: str, expect: tuple[str, ...] = ("topic:compiler",), name: str = "q.jsonl") -> str:
        where = self.root / name
        where.write_text("\n".join(json.dumps({"q": q, "expect": list(expect)}) for q in texts or (WHO,)) + "\n")
        return str(where)

    def flags(self, *texts: str, **wanted) -> list[str]:
        """``--kept``, ``--graph`` and ``--questions`` for a run."""
        return ["--kept", str(self.kept), "--graph", self.graph(), "--questions", self.questions(*texts, **wanted)]

    def client(self, ask: type = Scripted) -> None:
        """``--client`` answers with ``ask``, and no machine is measured."""
        self.monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url})
        self.monkeypatch.setattr(bench, "ask_from", lambda spec: ask)


@pytest.fixture
def bench_files(tmp_path, store, monkeypatch) -> BenchFiles:
    return BenchFiles(tmp_path, store, monkeypatch)


def preflight_ok(monkeypatch, *, refuse=(), kv_estimate=3 * 2**30, weights=5 * 2**30):
    """A preflight that reads nothing: every check passes, unless the model's name holds
    one of ``refuse``, in which case the shards check fails the way a missing file would.
    `room` is faked too, so no test asks sysctl what this machine may wire."""
    checking = FakePreflight(refuse=tuple(refuse), weights_bytes=weights,
                             kv_estimate_bytes=kv_estimate)
    monkeypatch.setattr(preflight, "Preflight", checking)
    monkeypatch.setattr(hub, "room", lambda: 110 * 2**30)
    return checking.seen


class RecordingServe(FakeServe):
    """`FakeServe` that also keeps the model and the keywords of every lease as they were asked."""

    def __init__(self, **options) -> None:
        super().__init__(**options)
        self.models: list = []
        self.kwargs: list[dict] = []

    def __call__(self, model, **kw):
        self.models.append(model)
        self.kwargs.append(dict(kw))
        return super().__call__(model, **kw)


def offline_serving(monkeypatch, serve, *, client: type = Scripted) -> None:
    """``serve`` in place of `serve()`, ``client`` in place of `Client`, and nothing looked up on the Hub."""
    monkeypatch.setattr(hub, "located", lambda *a, **k: None)
    monkeypatch.setattr(poolhouse.serve, "serve", serve)
    monkeypatch.setattr(poolhouse.client, "Client", client)


@pytest.fixture
def served(bench_files):
    """Everything a `sweep --serve` or `drafts` needs faked, and what each fake saw.

    The lease yields a real `ServerInfo` carrying ``load_s`` and ``warmup_s``, as the
    backend records them; a model whose name holds one of ``fail_for`` has the lease raise
    `PreflightFailed` instead -- the backend's own preflight refusing what this one passed.
    """
    monkeypatch = bench_files.monkeypatch

    def start(*, load_s=12.5, warmup_s=1.2, fail_for=()):
        serve = RecordingServe(refuse=fail_for, raising=preflight.PreflightFailed,
                               yields=Yielding(base_url="http://127.0.0.1:1", pid=None, backend="fake",
                                               load_s=load_s, warmup_s=warmup_s))
        monkeypatch.setattr(bench, "footprint", lambda url: {"base_url": url, "context": 32768,
                                                             "slots": 1, "model": "tiny.gguf"})
        monkeypatch.setattr(llamacpp_note, "announce", lambda *a, **k: None)
        offline_serving(monkeypatch, serve)
        common = [*bench_files.flags(), "--store", "", "--serve-port", "1", "--no-smoke"]
        return {"models": serve.models, "kwargs": serve.kwargs, "preflights": preflight_ok(monkeypatch),
                "common": common, "kept": bench_files.kept}

    return start


@pytest.fixture
def reached(monkeypatch) -> dict:
    """What `converse` was handed, the last time it was called."""
    conversing = FakeConverse()
    monkeypatch.setattr(conversation, "converse", conversing)
    return conversing.reached


@pytest.fixture
def slots(server):
    """A server answering ``/slots`` with what a test hands it.

    The shared `server` fixture rather than a sixth hand-rolled one: it closes the socket
    as well as shutting the thread down, which the copy here never did.
    """
    from conftest import json_reply

    def start(answer):
        return server(lambda method, path, body: json_reply(answer)).base_url

    return start


def watch_asking(monkeypatch, pick) -> list:
    """``pick(how)`` of every asking `served` builds, in order."""
    seen: list = []
    real = bench.asking

    def watched(graph, **kw):
        seen.append(pick(kw["how"]))
        return real(graph, **kw)

    monkeypatch.setattr(bench, "asking", watched)
    return seen
