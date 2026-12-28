"""``poolhouse test``: the one way to run a checkout's tests. The runners and the box client here are PLUMBING scripts that print what they
were asked."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from poolhouse import agent_job_testrun, installed, leftovers, provision, test_cli, testentry
from poolhouse.isolation import test_run

ROOT = Path(__file__).resolve().parents[1]
RUNNER = "import json, sys\n\n\ndef main(argv):\n    print('ran', json.dumps([sys.argv[0], argv]))\n    return 7\n"
CLIENT = "import json, sys\nprint('asked', json.dumps(sys.argv[1:]))\n"
HOSTILE = ["quick", "$(touch pwned)", "; echo no", "a b", "--on=x && y", "\"quoted\""]
MOVING = ("import sys; from poolhouse import test_cli; test_cli._ready = lambda *_: False; "
          "raise SystemExit(test_cli.run(sys.argv[1:]))")
"""Run the command as it runs when the checkout wants another process than the one asked."""


@pytest.fixture
def project(tmp_path):
    """A checkout with a runner and a folder below its root."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "testrun.py").write_text(RUNNER)
    (tmp_path / "tests" / "deep").mkdir(parents=True)
    return tmp_path


def ask(where: Path, line: list[str], **more: str) -> subprocess.CompletedProcess:
    env = {name: value for name, value in os.environ.items() if name != testentry.BOX}
    return subprocess.run(line, cwd=where, env={**testentry.environment(ROOT, env), **more}, capture_output=True, text=True, timeout=120,
                          check=False)


def said(done: subprocess.CompletedProcess, word: str) -> list:
    return json.loads(done.stdout.split(f"{word} ", 1)[1].splitlines()[0])


@pytest.mark.parametrize("line", [testentry.command(*HOSTILE), [sys.executable, "-P", "-c", MOVING, *HOSTILE]], ids=["here", "moved"])
def test_the_runner_of_the_checkout_above_gets_every_word_as_it_was_typed_and_its_status_is_the_commands(project, line):
    done = ask(project / "tests" / "deep", line)
    assert done.returncode == 7, done.stdout + done.stderr
    program, words = said(done, "ran")
    assert Path(program) == project.resolve() / "scripts" / "testrun.py" and words == HOSTILE
    assert not list(project.rglob("pwned"))


def test_where_no_folder_has_a_runner_nothing_runs_and_the_project_commands_still_do(tmp_path):
    done = ask(tmp_path, testentry.command("quick"))
    assert done.returncode == test_cli.NO_CHECKOUT and "no scripts/testrun.py" in done.stderr
    made = ask(tmp_path, testentry.command("init"))
    assert made.returncode == 0 and (tmp_path / "testfarm.toml").is_file(), made.stdout + made.stderr


CHECK = """from pathlib import Path

MARK = Path(__file__).with_name("supplied")


def report(purposes):
    return (0, "ready") if MARK.exists() else (1, "preflight: claude-agent-sdk is not installed")


def extra_requirements(extra, root):
    return ["claude-agent-sdk>=0.2.152"] if extra == "test" else []
"""


def test_a_library_of_a_full_install_that_the_tests_need_is_installed_before_the_preflight_would_refuse(project, monkeypatch):
    (project / "src" / "poolhouse").mkdir(parents=True)
    (project / "src" / "poolhouse" / "test_cli.py").write_text("")
    (project / "scripts" / "envcheck.py").write_text(CHECK)
    asked = []

    def ensure(extra, *modules):   # PLUMBING: stands where the install from the package index is
        asked.append((extra, modules))
        (project / "scripts" / "supplied").write_text("")

    monkeypatch.setattr(installed.Capability, "present", lambda _: False)
    monkeypatch.setattr(test_cli, "_supply_engine", lambda: None)   # its own test below: whether it asks depends on the machine
    monkeypatch.setattr(provision, "ensure", ensure)
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(sys, "path", list(sys.path))
    for name in ("envcheck", "testrun"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    assert test_cli._in_process(project, ["fast"]) == 7
    assert asked == [("claude", ("claude_agent_sdk",))]


@pytest.mark.parametrize("has_mlx", [True, False], ids=["mlx", "no-mlx"])
def test_a_machine_with_mlx_is_given_the_rest_of_the_engine_its_tests_load_before_pytest_starts(project, monkeypatch, has_mlx):
    (project / "src" / "poolhouse").mkdir(parents=True)
    (project / "src" / "poolhouse" / "test_cli.py").write_text("")
    asked, find = [], importlib.util.find_spec

    def ensure(extra, *modules):   # PLUMBING: stands where the install from the package index is
        asked.append((extra, modules))

    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *rest: (object() if has_mlx else None) if name == "mlx" else find(name, *rest))
    monkeypatch.setattr(provision, "ensure", ensure)
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "testrun", types.ModuleType("testrun"))
    assert test_cli._in_process(project, ["fast"]) == 7
    assert asked == ([("spec", ("mlx_lm", "mlx_vlm"))] if has_mlx else [])


def test_in_a_coding_box_the_whole_command_goes_to_the_launcher_each_word_as_typed(project):
    client = project / "client.py"
    client.write_text(CLIENT)
    done = ask(project, testentry.command(*HOSTILE), **{testentry.BOX: json.dumps([sys.executable, str(client), "test"])})
    assert done.returncode == 0, done.stdout + done.stderr
    assert said(done, "asked") == ["test", "poolhouse", "test", *HOSTILE] and "ran " not in done.stdout


def test_the_launcher_takes_the_two_test_entry_points_and_no_other_command():
    for argv in (["scripts/test", "all"], ["poolhouse", "test", "all"]):
        assert test_run.command_of(argv) == argv
    for argv in (["poolhouse"], ["poolhouse", "serve"], ["poolhouse-test"], ["scripts/testrun.py"], ["python", "-m", "poolhouse.cli", "test"]):
        with pytest.raises(ValueError, match="runs outside the box"):
            test_run.command_of(argv)


def test_a_process_running_the_command_is_seen_as_a_test_run_and_no_other_command_of_it_is():
    for command in (testentry.command("all"), ["C:\\x\\Scripts\\poolhouse.exe", "test", "quick"], ["/venv/bin/python", "/venv/bin/poolhouse", "test"]):
        assert leftovers._runs_tests(command), command
    for command in (["/venv/bin/poolhouse", "serve"], ["python", "-m", "poolhouse.cli", "job"], ["echo", "test"]):
        assert not leftovers._runs_tests(command), command


@pytest.mark.parametrize("line", ["poolhouse test wait 20261128-141024-d92b", "PYTHONPATH=src python -m poolhouse.cli test wait 20261128-141024-d92b"])
def test_a_record_reads_a_job_line_of_the_command(line):
    assert agent_job_testrun.JOB_COMMAND.search(line).groups() == ("wait", "20261128-141024-d92b")
    assert agent_job_testrun.runs(line.split())
