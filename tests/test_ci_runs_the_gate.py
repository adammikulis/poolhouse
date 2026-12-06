"""The `gates` job of CI, which pull requests into development must pass, runs every step of `scripts/test gate`.

The structural checks a merge is gated on live in `gate_steps` of `scripts/test`. A check that only the local gate ran
(the red-team coverage map, the command reference, five of the structure test files, the tests marked `gate`) let a
branch merge with a stale `docs/redteam/coverage.json` and a failing test that CI never started.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def local_gate() -> tuple[list[list[str]], list[str]]:
    """The commands of the gate's script steps and the pytest arguments of its structure tests, as written in `scripts/test`."""
    tree = ast.parse((ROOT / "scripts" / "test").read_text(encoding="utf-8"))
    steps = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "gate_steps")
    scripts: list[list[str]] = []
    tests: list[str] = []
    for item in ast.walk(steps):
        if isinstance(item, ast.Tuple) and len(item.elts) == 2 and isinstance(item.elts[1], ast.List):
            words = [e.value for e in ast.walk(item.elts[1]) if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            if any(w.startswith("scripts/") for w in words):
                scripts.append([w for w in words if w.startswith(("scripts/", "--"))])
            else:
                tests += [w for w in words if w.startswith(("tests/", "--gate"))]
    return scripts, tests


NEEDS_THE_NODE = {"tests/test_redteam_automatic_floor.py"}
"""The structure test files that start a node, whose Rust build does not fit the `gates` job's five minutes: the `gate-node` job runs them."""


def job_text(name: str) -> str:
    """The text of the job ``name`` in the CI workflow."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    return re.search(rf"^  {name}:\n(.*?)(?=^  \w[\w#-]*:\n|^  # )", text, re.M | re.S)[1]


def gates_job() -> str:
    return job_text("gates")


def test_the_gate_the_local_command_reads_has_steps_and_test_files():
    scripts, tests = local_gate()
    assert [s[0] for s in scripts] == ["scripts/budgets", "scripts/redteam_coverage.py", "scripts/reference"]
    assert "--gate" in tests and len([t for t in tests if t.startswith("tests/")]) >= 9


def test_every_script_step_of_the_local_gate_runs_in_the_gates_job():
    job = gates_job()
    for command in local_gate()[0]:
        assert " ".join(["python", *command]) in job, f"the gates job does not run `{' '.join(command)}`, which `scripts/test gate` runs"


def test_every_structure_test_file_of_the_local_gate_runs_in_the_gates_job_with_the_gate_marked_tests():
    job, node = gates_job(), job_text("gate-node")
    for name in (t for t in local_gate()[1] if t.startswith("tests/")):
        assert name in (node if name in NEEDS_THE_NODE else job), f"CI does not run {name}, which `scripts/test gate` runs"
    assert "--gate" in job and "--gate" in node, "the tests marked `gate` are left out of a pytest run without --gate (or --slow)"
    assert not NEEDS_THE_NODE & set(re.findall(r"tests/\w+\.py", job)), "a file that needs the node cannot run in the gates job"
    assert "DEV_TEST_NODE_BINARY" in node
