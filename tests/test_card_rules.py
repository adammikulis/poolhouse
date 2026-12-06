"""The rules the written jobs (docs/cards/*.toml) hand the local model, held as tests that pass on the tree as it is and must go on passing.

A job's `check` runs the rule tests of its job beside the tests the model writes for the outcome, so a rule the task states that the model breaks
fails the check; that its own tests pass is not enough. A pin here (a digest of what a function makes today) is changed on purpose, in the change
that changes what it pins, and by nobody else.
"""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from gates import local_imports  # noqa: E402


def deferred(*relative: str) -> list[str]:
    """The function-level imports the `local-imports` gate counts in these files of the tree, as ``path:line``."""
    found = [f"{f.path}:{f.line}" for f in local_imports.find(ROOT)]
    return [each for each in found if any(each.replace("\\", "/").split(":")[0].endswith(path) for path in relative)]


def run(code: str, *args: str) -> str:
    done = subprocess.run([sys.executable, "-I", "-c", code, *args], capture_output=True, text=True, check=False,
                          env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_the_gate_that_counts_function_level_imports_sees_a_file_of_the_tree():
    """The rule tests below read the gate by file name: it must name files the way they are asked for."""
    assert any(each.split(":")[0].endswith("src/poolhouse/serve/serving.py") for each in
               (f"{f.path}" for f in local_imports.find(ROOT))), "serving.py defers imports and is listed"


def test_board_package_has_no_import_inside_a_function_and_every_name_resolves():
    assert deferred("src/poolhouse/board/__init__.py") == []
    names = run("import poolhouse.board as b; print(sorted(n for n in b.__all__ if getattr(b, n) is None))")
    assert names == "[]"
    got = run("import poolhouse.board as b; print(sorted(b.__all__))")
    for name in ("Agent", "Approval", "Ask", "Board", "Claim", "Message", "Note", "Task", "connect", "register"):
        assert repr(name) in got, f"{name} left the package's names"
    assert run("import poolhouse; print(callable(poolhouse.board))") == "True"


def test_node_supervise_and_the_workspace_command_modules_add_no_import_inside_a_function():
    assert deferred("src/poolhouse/node_supervise.py", "src/poolhouse/workspace/cli.py", "src/poolhouse/workspace/localcli.py",
                    "src/poolhouse/workspace/localoptions.py") == []


CEILINGS = {"src/poolhouse/fleet/serving.py": 4, "src/poolhouse/fleet/api.py": 0, "src/poolhouse/bench/backends.py": 3,
            "src/poolhouse/graph/absorbing.py": 0, "src/poolhouse/graph/tidy.py": 0, "src/poolhouse/world/check.py": 2,
            "src/poolhouse/world/questions.py": 1, "src/poolhouse/ingest/imports.py": 5, "src/poolhouse/opencode_install.py": 0}
"""The function-level imports each file a job edits has today. A job adds none; one that removes some lowers its own number in the same change."""


@pytest.mark.parametrize("path", sorted(CEILINGS))
def test_a_file_a_job_edits_has_no_more_imports_inside_functions_than_it_had(path):
    assert len(deferred(path)) <= CEILINGS[path], deferred(path)


def test_the_agent_command_keeps_its_defaults():
    code = ("from poolhouse.workspace import cli; import sys; "
            "for_each = [vars(cli.COMMANDS.parser().parse_args(['agent', word])) for word in ('list', 'start')]; "
            "print([(each.get('model'), each.get('profile'), each.get('harness')) for each in for_each])")
    got = run(code)
    assert "'auto'" in got and "'coding'" in got and "'pi'" in got, got


def test_world_questions_are_the_same_for_every_kind_of_world():
    """The pin of a split of `_buckets`: the questions come out in the same order, drawn from the same random numbers."""
    from poolhouse.world.organisation import KINDS, make
    from poolhouse.world.questions import questions

    text = json.dumps([questions(make(kind, "small", 7), 100000) for kind in KINDS], sort_keys=True)
    assert hashlib.sha256(text.encode()).hexdigest() == "3fa260d5451c59f86015e6d714ec53fda233203323b6b22c5c8e6ad254a24e24"


def only_one_calls(path: str) -> list[ast.Call]:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", "")) == "only_one"]


def test_the_opencode_fetch_still_waits_on_its_lock_for_a_live_holder():
    [call] = only_one_calls("src/poolhouse/opencode_install.py")
    assert "fetch.lock" in ast.unparse(call.args[0])
    assert {k.arg: ast.unparse(k.value) for k in call.keywords}.get("wait") == "True"


def test_a_cached_token_count_alone_is_the_bench_reply_figure_and_zero_is_none():
    from poolhouse.bench.backends import timings_of

    def reply(cached: int) -> types.SimpleNamespace:
        return types.SimpleNamespace(raw={"usage": {"prompt_tokens_details": {"cached_tokens": cached}}})

    got = timings_of(reply(7))
    assert got["cache_n"] == 7 and all(value is None for key, value in got.items() if key != "cache_n")
    assert all(value is None for value in timings_of(reply(0)).values())


@pytest.mark.parametrize("path", ["contracts/node/operation-mapping.json", "contracts/node/domain-evidence/models.json",
                                  "contracts/node/domain-evidence/tasks.json", "contracts/node/domain-evidence/inference.json"])
def test_the_contract_files_a_job_edits_are_json(path):
    assert json.loads((ROOT / path).read_text(encoding="utf-8"))
