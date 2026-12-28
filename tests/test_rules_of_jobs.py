"""The rules the written jobs (docs/jobs/*.toml) hand the local model, held as tests that pass on the tree as it is and must go on passing.

A job's `check` runs the rule tests of its job beside the tests the model writes for the outcome, so a rule the task states that the model breaks
fails the check; that its own tests pass is not enough. A pin here (a digest of what a function makes today) is changed on purpose, in the change
that changes what it pins, and by nobody else. The stand-ins here are plumbing only (a scripted judge, a made world): no model is loaded.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import json
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from poolhouse import opencode_install, pinned_tool, provision
from poolhouse.bench.backends import timings_of
from poolhouse.graph.absorbing import absorb
from poolhouse.graph.judging import ModelJudge
from poolhouse.graph.tidy import tidy
from poolhouse.lock import only_one
from poolhouse.world import check
from poolhouse.world.organisation import KINDS, make
from poolhouse.world.questions import questions
from tests.test_graph_tidy import _edge, _ids, _node, _store
from tests.test_graph_tidy_judge import Scripted
from tests.test_world_check import DOMAIN, _corpus, _world

ROOT = Path(__file__).resolve().parent.parent


def run(code: str, *args: str) -> str:
    done = subprocess.run([sys.executable, "-I", "-c", code, *args], capture_output=True, text=True, check=False,
                          env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def inside_functions(path: str) -> int:
    """The import statements, of any module, inside a function body of ``path`` (the `local-imports` gate sees only `poolhouse` imports of
    src/poolhouse); a file that is not there yet has none."""
    where = ROOT / path
    if not where.is_file():
        return 0
    tree = ast.parse(where.read_text(encoding="utf-8"))
    return sum(1 for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
               for each in ast.walk(fn) if isinstance(each, (ast.Import, ast.ImportFrom)))


CEILINGS = {"src/poolhouse/fleet/serving.py": 4, "src/poolhouse/fleet/api.py": 0, "src/poolhouse/bench/backends.py": 3,
            "src/poolhouse/graph/absorbing.py": 0, "src/poolhouse/graph/tidy.py": 0, "src/poolhouse/world/check.py": 2,
            "src/poolhouse/world/questions.py": 1, "src/poolhouse/ingest/imports.py": 6, "src/poolhouse/opencode_install.py": 0,
            "src/poolhouse/board/__init__.py": 0, "src/poolhouse/node_supervise.py": 0, "src/poolhouse/workspace/cli.py": 0,
            "src/poolhouse/workspace/localcli.py": 0, "src/poolhouse/workspace/localoptions.py": 0,
            "tests/test_trees.py": 2, "tests/test_graph_bench_backends.py": 38,
            **{f"tests/{name}.py": 0 for name in (
                "test_opencode_fetch_wait", "test_board_package", "test_node_launch_imports", "test_workspace_cli_imports",
                "test_fleet_serve_engine", "test_world_check_split", "test_world_questions_split", "test_ingest_imports_split",
                "test_graph_absorb_split", "test_graph_tidy_split", "test_retained_features_gone")}}
"""The import statements inside functions each file a job edits or creates has today (a file not there yet, 0). A job adds none, of any module,
in a source file or a test; one that removes some lowers its own number in the same change."""


@pytest.mark.parametrize("path", sorted(CEILINGS))
def test_a_file_a_job_edits_has_no_more_imports_inside_functions_than_it_had(path):
    assert inside_functions(path) <= CEILINGS[path]


def test_the_count_sees_a_standard_library_import_inside_a_function(tmp_path, monkeypatch):
    (tmp_path / "one.py").write_text("def f():\n    import os\n\ndef g():\n    from json import loads\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert inside_functions("one.py") == 2


def test_board_package_names_resolve_and_poolhouse_board_is_callable():
    names = run("import poolhouse.board as b; print(sorted(n for n in b.__all__ if getattr(b, n) is None))")
    assert names == "[]"
    got = run("import poolhouse.board as b; print(sorted(b.__all__))")
    for name in ("Agent", "Approval", "Ask", "Board", "Claim", "Message", "Note", "PostedJob", "connect", "register"):
        assert repr(name) in got, f"{name} left the package's names"
    assert run("import poolhouse; print(callable(poolhouse.board))") == "True"


def test_the_agent_command_keeps_its_defaults():
    code = ("from poolhouse.workspace import cli; "
            "got = [vars(cli.COMMANDS.parser().parse_args(['agent', word])) for word in ('list', 'start')]; "
            "print([(each.get('model'), each.get('profile'), each.get('harness')) for each in got])")
    got = run(code)
    assert "'auto'" in got and "'coding'" in got and "'pi'" in got, got


def test_world_questions_are_the_same_for_every_kind_of_world():
    """The pin of a split of `_buckets`: the questions come out in the same order, drawn from the same random numbers."""
    text = json.dumps([questions(make(kind, "small", 7), 100000) for kind in KINDS], sort_keys=True)
    assert hashlib.sha256(text.encode()).hexdigest() == "3fa260d5451c59f86015e6d714ec53fda233203323b6b22c5c8e6ad254a24e24"


def test_the_world_consistency_check_keeps_its_signature_docstring_and_counts(tmp_path):
    assert str(inspect.signature(check.consistency)) == "(corpus: 'Sequence[str | Path]', where: 'str | Path', *, domain: 'str' = 'example.com') -> 'Report'"
    assert digest(inspect.getdoc(check.consistency)) == "d02206675099ceb9a59c3a93856659abeb85bff7e509877d6bda3ac58540886f"
    _, talk = _world(tmp_path)
    report = check.consistency(_corpus(tmp_path, talk), talk, domain=DOMAIN)
    assert (report.misses, report.hits) == ([], [])
    assert digest(report.counts) == "15c3a1beaeb6c1a67bbba087f1576267c51c12c1ae3315e0d493c97f5f73472c"


def _absorb_scenario(tmp_path):
    path = _store(tmp_path, [
        _node("concept:glimmer-node", "glimmer node", mentions=6, definition="a point of the lattice that holds charge"),
        _node("concept:vault-current", "vault current", mentions=4),
        _node("figure:1", "Figure 1.1", kind="figure"),
    ], [])
    incoming = {"nodes": [
        _node("in:glimmer-nodes", "glimmer nodes", mentions=3),
        _node("in:vault_current", "Vault_Current", mentions=2),
        _node("in:glimer-node", "glimer node", mentions=1, passage="The glimer node holds charge, as the glimmer node does."),
        _node("in:thrum-coil", "thrum coil", mentions=5),
    ], "edges": [_edge("in:glimer-node", "part_of", "in:thrum-coil", 2), _edge("in:glimmer-nodes", "part_of", "in:thrum-coil", 1)],
        "counts": {"read": 1}}
    return path, incoming


def test_absorb_keeps_its_signature_docstring_log_lines_and_result(tmp_path):
    assert str(inspect.signature(absorb)) == ("(store: 'Any', graph: 'Mapping[str, Any]', *, judge: 'Any' = None, "
                                              "sources: 'Callable[[str], str] | None' = None, log: 'Callable[[str], None] | None' = None) -> 'Report'")
    assert digest(inspect.getdoc(absorb)) == "893bd0d6d10adda71aeb0929c8928bceec53bfe4b3137b4e011bf22320c7b247"
    path, incoming = _absorb_scenario(tmp_path)
    said: list[str] = []
    client = Scripted({("glimer node", "glimmer node"): "unsure"}, after_reading={("glimer node", "glimmer node"): "same"})
    judge = ModelJudge(client)
    before = judge.sources
    report = absorb(path, incoming, judge=judge, log=said.append)
    assert said == report.lines, "every line is said through `log` as it is kept, in order"
    assert judge.sources == before, "the judge's own `sources` is put back"
    assert digest([said, report.graph, report.mapping]) == "5448a14d7cff53de711797aceb38789c84cd19f9a6c15b84c553ea7aaf5a4b74"


def test_absorb_puts_the_judges_sources_back_when_the_judge_fails(tmp_path):
    path, incoming = _absorb_scenario(tmp_path)

    class Failing(ModelJudge):
        def decide(self, *_args, **_more):
            raise RuntimeError("the model went away")

    judge = Failing(Scripted())
    before = judge.sources
    with pytest.raises(RuntimeError):
        absorb(path, incoming, judge=judge)
    assert judge.sources == before


def test_tidy_keeps_its_signature_docstring_log_lines_writes_and_the_check_after_them(tmp_path):
    assert str(inspect.signature(tidy)).startswith("(store: 'Any', *, dry_run: 'bool' = True, established: 'int' = ")
    assert digest(inspect.getdoc(tidy)) == "f378b2018faf838b314fc9c0e7eb40e6639a02d0063971744ee1f9d6aca931e2"
    path = _store(tmp_path, [
        _node("concept:clause", "that holds charge between pulses", mentions=2),
        _node("concept:glimmer", "glimmer node", mentions=6),
        _node("concept:vault", "vault current", mentions=3),
        _node("concept:glimmer-nodes", "glimmer nodes", mentions=1),
    ], [_edge("concept:clause", "part_of", "concept:vault", 2)])
    said: list[str] = []
    client = Scripted(suspects={("that holds charge between pulses",): {"verdict": "rename", "name": "glimmer node"}})
    report = tidy(path, judge=ModelJudge(client), log=said.append)
    nodes, edges = _ids(path)
    assert digest([said, report.lines, sorted(nodes), sorted(edges), report.said()]) == "b61c5b6ddb8923de7e4ec285dbb57a31b154638fd292706d78aec8115c440470"
    source = (ROOT / "src/poolhouse/graph/tidy.py").read_text(encoding="utf-8")
    lines = source.splitlines()
    at = next(n for n, line in enumerate(lines) if "report.findings = list(store.check())" in line)
    assert any("2026-09-03" in line for line in lines[at - 5:at]), "the comment saying why the final check exists stays above it"


def test_the_opencode_fetch_still_waits_on_its_lock_for_a_live_holder(monkeypatch):
    """While another holder has OpenCode's fetch lock, the fetch of `pinned_tool.ensure` waits, then takes what that holder fetched
    and downloads nothing itself."""
    monkeypatch.setattr(provision, "download_refusal", lambda: "")   # the lock is reached only when a fetch may be made
    waiting, fetched, got, downloads = threading.Event(), [], [], []
    monkeypatch.setattr(pinned_tool, "warn", lambda message: waiting.set() if "waiting for fetch.lock" in message else None)
    monkeypatch.setattr(pinned_tool, "keep", lambda url, *args, **kwargs: downloads.append(url))
    real = opencode_install.tool()
    wanted = pinned_tool.Program("the release", "asset", "opencode", real.lock.parent / "opencode", "0" * 64)
    tool = dataclasses.replace(real, kept=lambda: fetched[-1] if fetched else "", programs=lambda: [wanted])
    asking = threading.Thread(target=lambda: got.append(pinned_tool.ensure(tool)), daemon=True)
    with only_one(tool.lock):
        asking.start()
        assert waiting.wait(30), "the fetch did not wait for the holder"
        assert asking.is_alive() and not got
        fetched.append("the holder's copy")
    asking.join(30)
    assert got == ["the holder's copy"] and not downloads, "what the holder fetched was downloaded again"


def test_a_cached_token_count_alone_is_the_bench_reply_figure_and_zero_is_none():
    def reply(cached: int) -> types.SimpleNamespace:
        return types.SimpleNamespace(raw={"usage": {"prompt_tokens_details": {"cached_tokens": cached}}})

    got = timings_of(reply(7))
    assert got["cache_n"] == 7 and all(value is None for key, value in got.items() if key != "cache_n")
    assert all(value is None for value in timings_of(reply(0)).values())
    llama = types.SimpleNamespace(raw={"timings": {"prompt_ms": 1.0}, "usage": {"prompt_tokens_details": {"cached_tokens": 5}}})
    assert timings_of(llama)["cache_n"] == 5
    assert timings_of(types.SimpleNamespace(raw={"timings": {"prompt_ms": 1.0}}))["cache_n"] == 0


def test_no_test_of_tests_trees_is_removed_or_skipped():
    """The rules of the job that builds that file's environment per test: it removes, renames and skips none of today's tests."""
    tree = ast.parse((ROOT / "tests/test_trees.py").read_text(encoding="utf-8"))
    names = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")}
    assert len(names) >= TREES_TESTS
    assert (ROOT / "tests/test_trees.py").read_text(encoding="utf-8").count("skip") <= TREES_SKIPS


TREES_TESTS, TREES_SKIPS = 49, 1


@pytest.mark.parametrize("path", ["contracts/node/operation-mapping.json", "contracts/node/domain-evidence/models.json",
                                  "contracts/node/domain-evidence/posted_jobs.json", "contracts/node/domain-evidence/inference.json"])
def test_the_contract_files_a_job_edits_are_json(path):
    assert json.loads((ROOT / path).read_text(encoding="utf-8"))
