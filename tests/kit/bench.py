"""`poolhouse bench` test files, stand-in model and a `serve` that loads nothing."""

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

# A graph small enough to read at a glance.
TINY = {"nodes": [{"id": "topic:compiler", "kind": "topic", "label": "compiler", "mentions": 3,
    "attrs": {}}, {"id": "person:ada", "kind": "person", "label": "Ada Quill", "mentions": 1,
    "attrs": {}}], "edges": [{"source": "person:ada", "target": "topic:compiler",
    "rel": "interested_in", "weight": 1}]}

WHO = "who works on compilers?"


class Scripted(ScriptedModel):
    """Looks up once then answers, keeps what it saw and takes only what `Client` takes."""
    def __init__(self, base_url: str = "http://127.0.0.1:8080", **settings) -> None:
        super().__init__([("look_up", {"texts": ["compilers"]})], answer="a compiler person", each_conversation=True)
        self.takes_what_client_takes(base_url, **settings)


def a_row(question: str, *, expected: list[str], shown: list[str], label: str = "tried", **measurement):
    """One measured question: what was wanted, what the answer showed, what it cost."""
    from poolhouse.bench import Row

    return Row(label=label, question=question, expected=expected, shown=shown,
               calls=measurement.get("calls", 3), answer_chars=measurement.get("chars", 200), error=measurement.get("error", ""))


def scored_rows(label: str, *, questions: int, hits: int, seconds: float, **content) -> list:
    """Create measured rows with a specified number of matching answers."""
    expected = content.get("expected", "person:iris")
    miss = content.get("miss", [])
    question = content.get("question", "q{n}?")
    tokens = content.get("tokens", (0, 0))
    draft = content.get("draft", (0, 0))
    out = []
    for n in range(questions):
        row = a_row(question.format(n=n), expected=[expected],
                    shown=[expected] if n < hits else list(miss or []), label=label)
        row.seconds = seconds / questions
        row.processed_tokens, row.completion_tokens = tokens
        row.draft_tokens, row.draft_taken = draft
        out.append(row)
    return out


def iris(question: str = "who?", *, shown: bool = True, **measurement):
    """A row that wanted Iris, and showed her or nobody."""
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
    """Every check passes unless the name holds ``refuse``; `room` is faked, so no sysctl."""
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
    """Everything a `sweep --serve` or `drafts` needs faked, and what each fake saw."""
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
    """A server answering ``/slots`` with what a test hands it."""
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
