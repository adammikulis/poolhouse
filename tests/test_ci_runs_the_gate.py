"""CI runs every step of `poolhouse test gate` on a pull request into development, in the jobs the branch's rule requires.

The structural checks a merge is gated on live in `gate_steps` of `poolhouse test`. A check that only the local gate ran
(the red-team coverage map, the command reference, five of the structure test files, the tests marked `gate`) let a
branch merge with a stale `docs/redteam/coverage.json` and a failing test that CI never started.

The workflow is read as YAML: a step counts when its command is one of the lines of a `run:`, as the shell would split it. A test
file counts in the job whose pytest command names it. A file that starts the node (`scripts/testnode.needed`, which reads the test file
and what it imports for the node kit) runs in `gate-node`, which builds the node first; the `gates` job has five minutes, which that
build does not fit. A file that needs the node and runs in a job that builds none fails here, not in CI.
"""

from __future__ import annotations

import ast
import shlex
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import testnode  # noqa: E402

NODE_JOB, PLAIN_JOB = "gate-node", "gates"


def local_gate() -> tuple[list[list[str]], list[str]]:
    """The commands of the gate's script steps and the pytest arguments of its structure tests, as written in `poolhouse test`."""
    tree = ast.parse((ROOT / "scripts" / "testrun.py").read_text(encoding="utf-8"))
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


def commands(job: str) -> list[list[str]]:
    """Every command line of the `run:` steps of ``job`` in the CI workflow, split as a shell splits it; comments and blank lines are not commands."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    out: list[list[str]] = []
    for step in workflow["jobs"][job]["steps"]:
        for line in str(step.get("run", "")).replace("\\\n", " ").splitlines():
            if line.strip() and not line.strip().startswith("#"):
                out.append(shlex.split(line))
    return out


def pytest_of(job: str) -> list[str]:
    """The words of the one pytest command of ``job``."""
    runs = [c for c in commands(job) if c[:3] == ["python", "-m", "pytest"]]
    assert len(runs) == 1, f"the {job} job has {len(runs)} pytest commands; the gate's files are named in one"
    return runs[0]


def test_the_gate_the_local_command_reads_has_steps_and_test_files():
    scripts, tests = local_gate()
    assert [s[0] for s in scripts] == ["scripts/budgets", "scripts/redteam_coverage.py", "scripts/reference"]
    assert "--gate" in tests and len([t for t in tests if t.startswith("tests/")]) >= 9


def test_every_script_step_of_the_local_gate_runs_in_the_gates_job():
    run = commands(PLAIN_JOB)
    for command in local_gate()[0]:
        assert ["python", *command] in run, f"the {PLAIN_JOB} job does not run `{' '.join(command)}`, which `poolhouse test gate` runs"


def test_the_files_that_start_the_node_are_found_from_the_tests_and_are_few():
    """`needed` reads each file and what it imports, so nothing here is a list kept by hand."""
    files = [t for t in local_gate()[1] if t.startswith("tests/")]
    needing = [f for f in files if testnode.needed(ROOT, [f])]
    assert "tests/test_redteam_automatic_floor.py" in needing and len(needing) < len(files)


def test_every_structure_test_file_of_the_local_gate_runs_with_the_gate_marked_tests_in_the_node_job():
    node = pytest_of(NODE_JOB)
    assert "--gate" in node, "the tests marked `gate` are left out of a pytest run without --gate (or --slow)"
    for name in (t for t in local_gate()[1] if t.startswith("tests/")):
        assert name in node, f"the {NODE_JOB} job does not run {name}, which `poolhouse test gate` runs"


def test_the_gates_job_keeps_the_files_it_always_ran_and_names_none_that_starts_the_node():
    plain = [w for w in pytest_of(PLAIN_JOB) if w.startswith("tests/")]
    assert {"tests/test_budgets.py", "tests/test_wiring.py", "tests/test_layers.py"} <= set(plain)
    for name in plain:
        assert not testnode.needed(ROOT, [name]), f"{name} starts the node, which the {PLAIN_JOB} job does not build"


def test_a_job_that_runs_a_file_that_starts_the_node_builds_it_and_names_it_to_pytest():
    assert any("python scripts/testnode.py build" in " ".join(c) for c in commands(NODE_JOB)), f"{NODE_JOB} does not build the node"
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    text = "\n".join(str(s.get("run", "")) for s in workflow["jobs"][NODE_JOB]["steps"])
    assert "DEV_TEST_NODE_BINARY=" in text and "GITHUB_ENV" in text
    assert not any("testnode.py" in " ".join(c) for c in commands(PLAIN_JOB)), "the node's build does not fit the gates job's five minutes"
