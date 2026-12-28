"""The CI job of kind test's shards: balanced from recorded times, covering every test file once, run with a timeout."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import ci_shards
import pytest
import test_release_workflows as workflows
import testhistory
import testselectors

from poolhouse.fleet import shard_split

REPO = Path(__file__).resolve().parents[1]
CASE = '<testcase classname="{name}" name="test_x" time="{seconds}"></testcase>'


def tree(root: Path, files: dict[str, float | None]) -> Path:
    """Test files under ``root/tests``; the durations file records those whose time is a number."""
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def test_x():\n    pass\n", encoding="utf-8")
    recorded = {name: seconds for name, seconds in files.items() if seconds is not None}
    (root / shard_split.DURATIONS).write_text(json.dumps({"files": recorded}), encoding="utf-8")
    return root


def junit(path: Path, rows: dict[str, float]) -> Path:
    path.write_text("<testsuites><testsuite>"
                    + "".join(CASE.format(name=name, seconds=seconds) for name, seconds in rows.items())
                    + "</testsuite></testsuites>", encoding="utf-8")
    return path


def test_every_test_file_is_in_exactly_one_shard(tmp_path):
    names = {f"tests/test_{c}.py": float(i) for i, c in enumerate("abcdefghij")}
    names["tests/pool_check/test_rig.py"] = 3.0
    root = tree(tmp_path, names)
    placed = [name for group in ci_shards.shard_files(root, 4) for name in group]
    assert sorted(placed) == sorted(names)


def test_the_shards_carry_equal_recorded_time(tmp_path):
    root = tree(tmp_path, {"tests/test_a.py": 100, "tests/test_b.py": 60, "tests/test_c.py": 50,
                           "tests/test_d.py": 40, "tests/test_e.py": 30})
    totals = [sum(json.loads((root / shard_split.DURATIONS).read_text())["files"][n] for n in group)
              for group in ci_shards.shard_files(root, 2)]
    assert totals == [140, 140]


def test_a_file_with_no_record_takes_the_median_of_the_recorded_ones(tmp_path):
    seconds = shard_split.weights(["tests/test_a.py", "tests/test_b.py", "tests/test_new.py"],
                                {"tests/test_a.py": 10.0, "tests/test_b.py": 30.0})
    assert seconds["tests/test_new.py"] == 20.0
    assert shard_split.weights(["tests/test_new.py"], {}) == {"tests/test_new.py": shard_split.DEFAULT_S}


def test_the_same_tree_gives_the_same_shards_whatever_order_it_is_listed(tmp_path):
    root = tree(tmp_path, {f"tests/test_{c}.py": 5.0 for c in "abcdef"})
    first = ci_shards.shard_files(root, 3)
    assert ci_shards.shard_files(root, 3) == first
    names = ci_shards.collected_files(root)
    targets = [shard_split.Target(str(i), 1) for i in range(3)]
    shuffled = shard_split.split(list(reversed(names)), targets, shard_split.load(root))
    assert [shuffled[t.name] for t in targets] == first


def test_list_prints_the_files_of_the_shard_asked_for(tmp_path, capsys):
    root = tree(tmp_path, {"tests/test_a.py": 9, "tests/test_b.py": 1})
    assert ci_shards.main(["list", "--shards", "2", "--index", "1"], root) == 0
    assert capsys.readouterr().out.split() == ["tests/test_a.py"]
    assert ci_shards.main(["list", "--shards", "2", "--index", "2"], root) == 0
    assert capsys.readouterr().out.split() == ["tests/test_b.py"]


@pytest.mark.parametrize("index", ["0", "3"])
def test_a_shard_outside_the_count_is_refused(tmp_path, index):
    root = tree(tmp_path, {"tests/test_a.py": 1})
    with pytest.raises(SystemExit) as refused:
        ci_shards.main(["list", "--shards", "2", "--index", index], root)
    assert refused.value.code == 2


def test_the_summary_names_each_shard_and_the_longest_file(tmp_path, capsys):
    root = tree(tmp_path, {"tests/test_a.py": 90, "tests/test_b.py": 10})
    assert ci_shards.main(["summary", "--shards", "2"], root) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["shard 1: 1 files, 90 s", "shard 2: 1 files, 10 s", "longest file: tests/test_a.py 90 s"]


def test_record_reads_the_per_test_history_into_the_durations_file(tmp_path):
    root = tree(tmp_path / "work", {"tests/test_a.py": None, "tests/test_b.py": None})
    store = tmp_path / "history.json"
    testhistory.merge(store, root, {"tests/test_a.py::test_one": (2.0, 1.0), "tests/test_a.py::test_two": (0.5, 8.0),
                                    "tests/test_b.py::test_one": (4.0, 1.0), "tests/test_gone.py::test_one": (9.0, 9.0)})
    assert ci_shards.main(["record", "--history", str(store)], root) == 0
    assert shard_split.load(root) == {"tests/test_a.py": 4.0, "tests/test_b.py": 4.0}


def test_record_reads_the_junit_files_of_a_run_into_the_durations_file(tmp_path):
    root = tree(tmp_path / "work", {"tests/test_a.py": None, "tests/pool_check/test_rig.py": None})
    done = junit(tmp_path / "junit.xml", {"tests.test_a": 1.5, "tests.test_a.TestOne": 2.0,
                                          "tests.pool_check.test_rig.TestRig": 6.3, "tests.test_gone": 9.0})
    assert ci_shards.main(["record", "--junit", str(done)], root) == 0
    assert shard_split.load(root) == {"tests/test_a.py": 3.5, "tests/pool_check/test_rig.py": 6.3}


def test_a_file_that_two_junit_files_ran_takes_their_mean(tmp_path):
    root = tree(tmp_path / "work", {"tests/test_a.py": None})
    first = junit(tmp_path / "one.xml", {"tests.test_a": 10.0})
    second = junit(tmp_path / "two.xml", {"tests.test_a": 20.0})
    assert ci_shards.main(["record", "--junit", str(first), str(second)], root) == 0
    assert shard_split.load(root) == {"tests/test_a.py": 15.0}


def test_the_committed_durations_file_assigns_the_real_tree_once():
    recorded = shard_split.load(REPO)
    assert recorded and all(name.startswith("tests/") and seconds >= 0 for name, seconds in recorded.items())
    placed = [name for group in ci_shards.shard_files(REPO, 8) for name in group]
    assert sorted(placed) == ci_shards.collected_files(REPO)


def test_a_file_marked_real_model_throughout_is_in_no_shard(tmp_path):
    root = tree(tmp_path, {"tests/test_a.py": 5, "tests/test_b.py": 5})
    (root / "tests/test_b.py").write_text("import pytest\npytestmark = [pytest.mark.slow, pytest.mark.real_model]\n\ndef test_x():\n    pass\n")
    assert [n for group in ci_shards.shard_files(root, 2) for n in group] == ["tests/test_a.py"]


def test_a_file_a_running_test_generates_is_in_no_shard(tmp_path):
    root = tree(tmp_path, {"tests/test_a.py": 5})
    made = root / "tests/_generated_passing/test_made.py"
    made.parent.mkdir()
    made.write_text("def test_x():\n    pass\n", encoding="utf-8")
    assert ci_shards.collected_files(root) == ["tests/test_a.py"]


def test_no_shard_of_the_real_tree_holds_a_file_scripts_test_refuses_to_be_asked_for():
    """The nightly run as an agent runs it passes a shard's files to ``poolhouse test all``, which refuses a whole-file real_model one with exit 4."""
    for group in ci_shards.shard_files(REPO, 16):
        for name in group:
            testselectors.refuse_unrequested(REPO / name, name, [])


def shards_job() -> dict:
    return workflows.CI["jobs"]["shards"]


def run_of(name: str) -> str:
    return next(step["run"] for step in shards_job()["steps"] if step.get("name") == name)


def test_the_workflow_runs_one_job_for_each_shard_the_script_is_asked_for():
    count = int(shards_job()["env"]["SHARDS"])
    assert shards_job()["strategy"]["matrix"]["shard"] == list(range(1, count + 1))
    script = run_of("tests")
    assert 'scripts/ci_shards.py list --shards "$SHARDS" --index ${{ matrix.shard }}' in script
    assert '"${files[@]}"' in script


def test_the_shards_run_every_test_file_through_the_slow_tier_with_a_timeout_and_a_junit_file():
    command = next(line for line in run_of("tests").splitlines() if "-m pytest" in line).split()
    assert {"--slow", "--timeout=120", "--session-timeout=1380", "--junitxml=junit.xml"} <= set(command)


def test_each_shard_uploads_its_junit_file_however_the_tests_ended():
    uploads = [s for s in shards_job()["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert len(uploads) == 1 and uploads[0]["if"] == "always()"
    assert uploads[0]["with"]["path"] == "junit.xml"
    assert uploads[0]["with"]["name"] == "junit-${{ matrix.python }}-${{ matrix.shard }}"


SHARDED = ["shards", "macos", "agent-job-suite"]
"""The jobs that run the whole suite, each a job of every shard so that none outlasts its limit."""


@pytest.mark.parametrize("job", SHARDED)
def test_no_shard_of_the_committed_times_is_longer_than_the_step_that_runs_it(job):
    """Run 49692424684 on macOS: the committed times were a Mac's, 16 shards of them ran 1.15 to 2.4 times that on a runner, and nine of the
    16 ended at the 23-minute cap with files unrun. The times are now the runner's and each job splits them by its own shard count."""
    count = int(workflows.CI["jobs"][job]["env"]["SHARDS"])
    longest = max(sum(shard_split.weights(group, shard_split.load(REPO)).values())
                  for group in ci_shards.shard_files(REPO, count))
    assert longest * 1.15 < 25 * 60, f"a shard of {longest:.0f} s recorded time outlasts the 25-minute step of {job}"


@pytest.mark.parametrize("job", SHARDED)
def test_a_job_that_runs_the_whole_suite_is_one_job_for_each_shard_and_ends_each_step_before_its_job(job):
    body = workflows.CI["jobs"][job]
    count = int(body["env"]["SHARDS"])
    assert body["strategy"]["matrix"]["shard"] == list(range(1, count + 1))
    assert body["strategy"]["fail-fast"] is False
    running = next(s for s in body["steps"] if "ci_shards.py list" in s.get("run", ""))
    assert 'ci_shards.py list --shards "$SHARDS" --index ${{ matrix.shard }}' in running["run"]
    assert running["timeout-minutes"] < body["timeout-minutes"], "a stuck run ends in its step, which names it, and not at the job's limit"


@pytest.mark.parametrize("job", SHARDED[1:])
def test_a_macos_step_uses_no_bash_4_builtin_since_the_runners_bash_is_3_2(job):
    """Run 48979509570: `mapfile: command not found` ended 16 shards of each macOS job in seconds, before any test."""
    scripts = [step.get("run", "") for step in workflows.CI["jobs"][job]["steps"]]
    assert [script for script in scripts if re.search(r"\b(mapfile|readarray)\b|declare -A", script)] == []


def test_the_macos_run_has_the_same_timeout_and_uploads_its_junit_file_of_each_shard():
    macos = workflows.CI["jobs"]["macos"]["steps"]
    command = next(s["run"] for s in macos if s.get("name") == "tests")
    assert "--timeout=120" in command and "--session-timeout=1380" in command and "--junitxml=junit.xml" in command and "-v" in command.split()
    uploads = [s for s in macos if s.get("if") == "always()" and str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert [u["with"]["name"] for u in uploads] == ["junit-macos-${{ matrix.shard }}"]


def test_the_macos_shards_restore_the_compiled_rust_targets_before_they_build_anything():
    """Run 48980940052: each shard compiled its own native test targets cold (120 to 750 s in a fixture, and a hang to the step limit in shard 14).
    The cache action saves only for a job that passed and no macOS shard had, so the shards restore it first and save it after the tests, pass or fail."""
    def steps_of(job, action):
        steps = workflows.CI["jobs"][job]["steps"]
        found = [i for i, step in enumerate(steps) if str(step.get("uses", "")).startswith(action)]
        assert len(found) == 1, (job, action)
        return steps, found[0]
    steps, at = steps_of("macos", "actions/cache/restore@")
    held = steps[at]["with"]
    assert held["path"] == "~/.cache/test-cargo"
    assert at < next(i for i, step in enumerate(steps) if step.get("name") == "build the node the tests start")
    assert at < next(i for i, step in enumerate(steps) if step.get("name") == "tests")
    kept_steps, kept_at = steps_of("macos", "actions/cache/save@")
    kept = kept_steps[kept_at]
    assert kept["with"]["path"] == held["path"] and kept_at > next(i for i, step in enumerate(steps) if step.get("name") == "tests")
    assert kept["with"]["key"] == "${{ steps." + steps[at]["id"] + ".outputs.cache-primary-key }}", "it saves under the key it looked for"
    assert str(kept["if"]).startswith("always()"), "after a failed test step too: the targets are what the next run lacks"
    gate_steps, gate_at = steps_of("gate-node", "actions/cache@")
    assert held["key"] == gate_steps[gate_at]["with"]["key"], "one set of inputs names the compiled targets of both jobs"


def test_the_check_the_repository_requires_is_the_job_that_waits_for_every_shard():
    named = re.search(r"^CHECKS = \((.*)\)$", (REPO / "scripts" / "github-protection-apply").read_text(
        encoding="utf-8"), re.M).group(1)
    required = re.findall(r'"(test \([^"]*\))"', named)
    job = workflows.CI["jobs"]["test"]
    assert required == [job["name"]]
    assert job["needs"] == "shards"
    assert job["if"] == f"always() && ({shards_job()['if']})", "it reports wherever the shards run, and is skipped with them"
    assert 'needs.shards.result }}" = "success"' in job["steps"][0]["run"]


def test_the_test_extra_and_the_install_lines_carry_the_timeout_plugin():
    extra = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"pytest-timeout>=\d', extra)
    assert "pytest-timeout" in run_of("install test dependencies").split()
    macos = workflows.CI["jobs"]["macos"]["steps"]
    assert "pytest-timeout" in next(s["run"] for s in macos if s.get("name") == "install test dependencies").split()


@pytest.mark.parametrize("job", ["shards", "macos", "affected"])
def test_a_job_that_runs_the_native_tests_fetches_what_their_offline_builds_need(job):
    scripts = [step.get("run", "") for step in workflows.CI["jobs"][job]["steps"]]
    fetched = next(i for i, script in enumerate(scripts) if "cargo fetch --locked --manifest-path app/Cargo.toml" in script)
    assert fetched < max(i for i, script in enumerate(scripts) if "pytest" in script or "affected_push.py" in script)


def timeout_marks(source: str) -> list[ast.Call]:
    """Every ``pytest.mark.timeout(...)`` the code of ``source`` calls, on a test or in ``pytestmark``."""
    return [node for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "pytest.mark.timeout"]


def names_seconds(mark: ast.Call) -> bool:
    """One positive whole number, and beside it at most ``func_only``, which says what the limit covers."""
    return (len(mark.args) == 1 and isinstance(mark.args[0], ast.Constant) and type(mark.args[0].value) is int
            and mark.args[0].value > 0 and all(word.arg == "func_only" for word in mark.keywords))


def test_a_test_marked_for_a_longer_timeout_names_it_in_seconds():
    marked = [(path.name, mark) for path in sorted((REPO / "tests").glob("test_*.py"))
              for mark in timeout_marks(path.read_text(encoding="utf-8"))]
    assert marked
    assert [(name, mark.lineno) for name, mark in marked if not names_seconds(mark)] == []


@pytest.mark.parametrize("arguments", ["", "'10m'", "TIMER", "0", "-1", "1.5", "True", "600, 'thread'",
                                       "600, method='thread'", "seconds=600"])
def test_a_timeout_that_is_not_one_number_of_seconds_is_refused(arguments):
    marks = timeout_marks(f"pytestmark = [pytest.mark.slow, pytest.mark.timeout({arguments})]\n")
    assert len(marks) == 1 and not names_seconds(marks[0])


@pytest.mark.parametrize("arguments", ["600", "120, func_only=True"])
def test_a_timeout_of_whole_seconds_is_accepted(arguments):
    marks = timeout_marks(f"@pytest.mark.timeout({arguments})\ndef test_x():\n    pass\n")
    assert len(marks) == 1 and names_seconds(marks[0])


def test_a_test_that_builds_native_targets_counts_its_timeout_after_the_build():
    """The module's fixture compiles the Rust test targets inside the test's setup, which a runner with a cold or foreign build cache takes
    minutes over; the 120 s default would end the setup, and the build with it, in every test of the module."""
    unmarked = []
    for path in sorted((REPO / "tests").glob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            builds = isinstance(node, ast.FunctionDef) and any(argument.arg == "native_targets_built" for argument in node.args.args)
            if builds and not any(ast.unparse(mark.func) == "pytest.mark.timeout" and any(word.arg == "func_only" for word in mark.keywords)
                                  for mark in node.decorator_list if isinstance(mark, ast.Call)):
                unmarked.append(f"{path.name}::{node.name}")
    assert unmarked == []
