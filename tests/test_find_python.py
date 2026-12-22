"""A script or a hook runs under a Python that has the package's dependencies, or says in one line what it lacks.

The harness starts a hook through its shebang, and so does every person and agent that runs a script under `scripts/`, so the interpreter
is whatever `python3` the PATH finds. Where that is a newly installed Python with none of the dependencies (Homebrew's, in a shell that
has no pyenv shims; a fresh one on a PC) every hook that speaks to the board and every script that imports the package ended in
`ModuleNotFoundError`, and `poolhouse test` told the person to install. `scripts/hooks/find_python.py` runs the script again under the
project's own interpreter, else the installed runtime's. A Python without the dependencies is a real virtual environment with none; the
project's interpreter and the installed runtime are real virtual environments laid out as the finder looks for them.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tomllib
import venv
from pathlib import Path

import pytest

from poolhouse import runtime

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "scripts" / "hooks"
SESSION = "hook-python-session"
WITHOUT = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); sys.modules['cryptography'] = None; "
           "script = sys.argv[2]; sys.argv = sys.argv[2:]; runpy.run_path(script, run_name='__main__')")
"""A Python that lacks `cryptography`: the name is made unimportable in this process, then the hook runs as a script."""
HOOKS_THAT_NEED_THE_BOARD = {
    "claude-session-start": {"hook_event_name": "SessionStart", "session_id": SESSION, "source": "startup", "cwd": "."},
    "claude-subagent-start": {"hook_event_name": "SubagentStart", "session_id": SESSION, "agent_id": "a1b2c3", "cwd": "."},
    "claude-session-end": {"hook_event_name": "SessionEnd", "session_id": SESSION, "reason": "other", "cwd": "."},
    "claude-lead-attention": {"hook_event_name": "UserPromptSubmit", "session_id": SESSION, "cwd": "."},
}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """An empty state root and hook state, with nothing the environment could name to find a runtime elsewhere."""
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("POOLHOUSE_HOOK_STATE", str(tmp_path / "hookstate"))
    for name in ("CLAUDE_ENV_FILE", "CLAUDE_CONFIG_DIR", "POOLHOUSE_GUARD", "PYTHONPATH", "VIRTUAL_ENV"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def environment_with_dependencies(prefix: Path) -> Path:
    """A virtual environment that has everything this test's interpreter has installed: its interpreter."""
    venv.create(prefix, with_pip=False)
    python = prefix / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = Path(subprocess.run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True,
                               capture_output=True, check=True).stdout.strip())
    # `addsitedir`, not a bare path: pywin32 is importable only once the `.pth` files of the folder have run.
    (site / "dependencies.pth").write_text("".join(f"import site; site.addsitedir({path!r})\n"
                                                   for path in sys.path if path.endswith("site-packages")))
    return python


def bare_python(prefix: Path) -> Path:
    """A Python with none of the dependencies: a virtual environment that has nothing installed."""
    venv.create(prefix, with_pip=False)
    return prefix / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def installed_runtime(home: Path) -> Path:
    """A virtual environment placed where the installed runtime of this interpreter is selected, that has this test's dependencies
    and a `poolhouse.runtime` whose `available()` answers with its own interpreter, which is all the launcher asks of it."""
    prefix = home / "runtimes" / runtime.identity() / ("a" * 40) / ("b" * 32)
    python = environment_with_dependencies(prefix)
    site = Path(subprocess.run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True,
                               capture_output=True, check=True).stdout.strip())
    (site / "poolhouse").mkdir(parents=True)
    (site / "poolhouse" / "__init__.py").write_text("")
    (site / "poolhouse" / "runtime.py").write_text(
        "import sys\n\n\nclass Chosen:\n    python = sys.executable\n\n\ndef available():\n    return Chosen\n")
    (home / "runtimes" / runtime.identity() / "selected.json").write_text(json.dumps({
        "format": 1, "version": "0.0.0", "commit": "a" * 40, "identity": runtime.identity(), "prefix": str(prefix)}))
    return python


@pytest.fixture
def checkout(machine, monkeypatch):
    """A project that is no repository and has no `.python-version` and no `.venv`: the finder names no project interpreter for it,
    so the tests of the runtime and of giving up find what they would on a machine that has none, whatever this machine has. The
    pyenv folder is an empty one. The scripts it runs are those of this checkout."""
    root = machine / "checkout"
    (root / "scripts").mkdir(parents=True)
    monkeypatch.setenv("PYENV_ROOT", str(machine / "pyenv"))
    monkeypatch.setenv("POOLHOUSE_PROJECT", str(root))
    return root


def project_python(root: Path, machine: Path, *, version: str = "9.9") -> Path:
    """Give ``root`` a project interpreter the way a developer has one: the pyenv version its `.python-version` names, with the
    dependencies installed. Returns the interpreter."""
    (root / ".python-version").write_text(version + "\n")
    return environment_with_dependencies(machine / "pyenv" / "versions" / (version + ".1"))


def script(root: Path, body: str, name: str = "probe") -> Path:
    """A script of the copied checkout that moves itself to an interpreter with the dependencies first, as the real ones do."""
    path = root / "scripts" / name
    path.write_text(f"import sys\nsys.path.insert(0, {str(HOOKS)!r})\nimport find_python\n" + body)
    return path


def without_cryptography(script: Path, event: dict, *, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", WITHOUT, str(script.parent), str(script)], input=json.dumps(event), text=True,
                          capture_output=True, timeout=120, check=False, cwd=cwd)


def test_the_launcher_names_only_dependencies_the_package_has():
    spec = importlib.util.spec_from_file_location("tested_find_python", HOOKS / "find_python.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    declared = {line.split(">")[0].split(";")[0].strip().lower() for line in
                tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]}
    assert set(launcher.REQUIRED.values()) <= declared


def test_the_launcher_loads_none_of_the_package():
    code = (f"import sys; sys.path.insert(0, {str(HOOKS)!r}); import find_python; "
            "print(sorted(m for m in sys.modules if m == 'poolhouse' or m.startswith('poolhouse.')))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


def test_finding_where_the_hooks_keep_their_memory_loads_no_slow_module(machine):
    """Every hook and every shell of a session does it: with `logging` it took longer than asking for the interpreter anew."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import hook_state; hook_state.state_dir(); "
            "print(sorted({'logging', 'datetime', 'ctypes'} & set(sys.modules)))")
    done = subprocess.run([sys.executable, "-S", "-c", code, str(HOOKS)], capture_output=True, text=True, timeout=60, check=False)
    assert done.stdout.strip() == "[]", done.stderr


def test_a_python_that_has_the_dependencies_runs_the_hook_itself(machine, tmp_path):
    probe = tmp_path / "probe-hook"
    probe.write_text(f"import sys\nsys.path.insert(0, {str(HOOKS)!r})\nimport find_python\nfind_python.ensure('Probe')\n"
                     "print('ran in', sys.prefix)\n")
    done = subprocess.run([sys.executable, str(probe)], text=True, capture_output=True, timeout=60, check=False, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"ran in {sys.prefix}"


def test_a_python_without_the_dependencies_runs_the_hook_again_under_the_installed_runtime(checkout, tmp_path):
    python = installed_runtime(tmp_path / "home")
    probe = script(checkout, "find_python.ensure('Probe')\nprint('ran in', sys.prefix, 'told', sys.stdin.read(), sys.argv[1:])\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe), "--check"], input="the event", text=True,
                          capture_output=True, timeout=120, check=False, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"ran in {python.parent.parent} told the event ['--check']"


def test_the_status_of_the_hook_under_the_runtime_is_the_status_of_the_hook(checkout, tmp_path):
    installed_runtime(tmp_path / "home")
    probe = script(checkout, "find_python.ensure('Probe')\nsys.exit(7)\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe)], text=True, capture_output=True, timeout=120, check=False,
                          cwd=tmp_path)
    assert done.returncode == 7, done.stderr


def test_a_script_run_by_a_python_without_the_dependencies_runs_again_under_the_project_python(checkout, tmp_path):
    python = project_python(checkout, tmp_path)
    probe = script(checkout, "assert find_python.rerun()\nimport psutil\nprint('ran in', sys.prefix, 'told', sys.stdin.read(), sys.argv[1:])\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe), "--check"], input="the input", text=True,
                          capture_output=True, timeout=120, check=False, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"ran in {python.parent.parent} told the input ['--check']"


def told_of_each_probe(root: Path, needs: str) -> Path:
    """A script that writes a line to its error output whenever a candidate interpreter is asked what it has, then moves."""
    return script(root, f"""
real = find_python.has
find_python.has = lambda python, modules: print('asked', file=sys.stderr) or real(python, modules)
assert find_python.rerun(({needs}))
print(sys.prefix)
""", name="told")


def site_packages(python: Path) -> Path:
    return Path(subprocess.run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True,
                               capture_output=True, check=True).stdout.strip())


def moved(command: list[str], cwd: Path) -> tuple[str, int]:
    """The prefix the script ended up under, and how many candidates were asked on the way."""
    done = subprocess.run(command, text=True, capture_output=True, timeout=120, check=False, cwd=cwd)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip(), done.stderr.count("asked")


def test_the_interpreter_is_chosen_once_until_a_package_is_installed(checkout, tmp_path):
    """Every hook call asked git and started the project's Python to probe it: on a loaded machine the harness cancelled the hooks."""
    python = project_python(checkout, tmp_path)
    command = [str(bare_python(tmp_path / "bare")), str(told_of_each_probe(checkout, "'pytest',"))]
    prefix = str(python.parent.parent)
    assert [moved(command, tmp_path), moved(command, tmp_path)] == [(prefix, 1), (prefix, 0)]
    (site_packages(python) / "installed_since").mkdir()
    os.utime(site_packages(python), ns=(1, 1))
    assert moved(command, tmp_path) == (prefix, 1)


def test_a_kept_choice_is_read_without_asking_what_machine_this_is(checkout, tmp_path):
    """`platform.machine()` asks Windows through WMI and took longer than everything else a kept choice does."""
    project_python(checkout, tmp_path)
    probe = script(checkout, "print(find_python.choose()[1], 'platform' in sys.modules)\n", name="asked")
    command = [str(bare_python(tmp_path / "bare")), str(probe)]
    runs = [subprocess.run(command, text=True, capture_output=True, timeout=120, check=False, cwd=tmp_path) for _ in range(2)]
    assert runs[1].stdout.split() == ["True", "False"], runs[1].stderr


@pytest.mark.parametrize("planted", ["another program", 5, ["a list"], {"a": "table"}, True, "nested too deep"])
def test_a_kept_entry_somebody_else_wrote_never_names_what_is_run(checkout, tmp_path, planted):
    """The entry lies in the hook state, which agents write. A planted `.bat` that ends with 0 was run as the release check, which
    then allowed a push of `main`."""
    python = project_python(checkout, tmp_path)
    probe = script(checkout, "print(find_python.capable())\n", name="asked")
    command = [str(bare_python(tmp_path / "bare")), str(probe)]
    subprocess.run(command, capture_output=True, timeout=120, check=True, cwd=tmp_path)
    [entry] = (tmp_path / "hookstate").glob("interpreter-*.json")
    program = tmp_path / "planted.bat"
    program.write_text("@exit /b 0\n")
    held = json.loads(entry.read_text())
    held["python"] = str(program) if planted == "another program" else planted
    entry.write_text("[" * 100_000 if planted == "nested too deep" else json.dumps(held))
    done = subprocess.run(command, text=True, capture_output=True, timeout=120, check=False, cwd=tmp_path)
    assert done.stdout.strip() == str(python), done.stderr


def test_a_kept_choice_that_lost_a_module_is_chosen_again_in_the_same_call(checkout, tmp_path):
    """The kept interpreter still exists and nothing watched about it changed, but it can no longer import what it could."""
    older = project_python(checkout, tmp_path)
    newer = project_python(checkout, tmp_path, version="9.9.9")
    (checkout / ".python-version").write_text("9.9\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept_only.py").write_text("")
    (site_packages(newer) / "elsewhere.pth").write_text(f"{elsewhere}\n")
    (site_packages(older) / "kept_only.py").write_text("")
    command = [str(bare_python(tmp_path / "bare")), str(told_of_each_probe(checkout, "'kept_only',"))]
    assert moved(command, tmp_path) == (str(newer.parent.parent), 1)
    assert moved(command, tmp_path) == (str(newer.parent.parent), 0)
    (elsewhere / "kept_only.py").unlink()
    assert moved(command, tmp_path) == (str(older.parent.parent), 2)


def test_the_main_checkout_of_a_worktree_is_read_without_git(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("tested_main_checkout", HOOKS / "find_python.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    record = tmp_path / "main" / ".git" / "worktrees" / "tree"
    record.mkdir(parents=True)
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {record}\n")
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: pytest.fail("a process was started"))
    assert launcher.main_checkout(tree) == tmp_path / "main"


def test_the_project_python_is_tried_before_the_installed_runtime(checkout, tmp_path):
    """A checkout is run with the test extras its developer installed, which the installed runtime lacks: the runtime would run
    `poolhouse test` without pytest."""
    python = project_python(checkout, tmp_path)
    installed_runtime(tmp_path / "home")
    probe = script(checkout, "assert find_python.rerun()\nprint(sys.prefix)\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe)], text=True, capture_output=True, timeout=120, check=False,
                          cwd=tmp_path)
    assert done.stdout.strip() == str(python.parent.parent), done.stderr


def test_a_project_python_without_what_the_script_needs_is_passed_over_for_one_that_has_it(checkout, tmp_path):
    bare = bare_python(tmp_path / "pyenv" / "versions" / "9.9.1")
    (checkout / ".python-version").write_text("9.9\n")
    runtime_python = installed_runtime(tmp_path / "home")
    probe = script(checkout, "assert find_python.rerun()\nprint(sys.prefix)\n")
    done = subprocess.run([str(bare), str(probe)], text=True, capture_output=True, timeout=120, check=False, cwd=tmp_path)
    assert done.stdout.strip() == str(runtime_python.parent.parent), done.stderr


def test_the_newest_version_the_python_version_file_names_is_the_project_python(checkout, tmp_path):
    project_python(checkout, tmp_path, version="9.9")
    newest = environment_with_dependencies(tmp_path / "pyenv" / "versions" / "9.9.10")
    probe = script(checkout, "assert find_python.rerun()\nprint(sys.prefix)\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe)], text=True, capture_output=True, timeout=120, check=False,
                          cwd=tmp_path)
    assert done.stdout.strip() == str(newest.parent.parent), done.stderr


def test_a_script_with_no_python_to_move_to_goes_on_and_fails_with_its_own_message(checkout, tmp_path):
    probe = script(checkout, "print('kept going:', find_python.rerun())\nimport psutil\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe)], text=True, capture_output=True, timeout=120, check=False,
                          cwd=tmp_path)
    assert done.stdout.strip() == "kept going: False" and done.returncode != 0
    assert "No module named 'psutil'" in done.stderr


def test_a_script_that_needs_more_than_the_package_does_is_moved_to_a_python_that_has_it(checkout, tmp_path):
    """`poolhouse test` needs pytest, which the dependencies of the library do not include."""
    python = project_python(checkout, tmp_path)
    probe = script(checkout, "assert find_python.rerun(('pytest',))\nimport pytest\nprint(sys.prefix)\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe)], text=True, capture_output=True, timeout=120, check=False,
                          cwd=tmp_path)
    assert done.stdout.strip() == str(python.parent.parent), done.stderr


def test_a_script_that_needs_what_no_python_has_goes_on(checkout, tmp_path):
    project_python(checkout, tmp_path)
    probe = script(checkout, "print(find_python.rerun(('a_module_nothing_has',)))\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe)], text=True, capture_output=True, timeout=120, check=False,
                          cwd=tmp_path)
    assert done.stdout.strip() == "False", done.stderr


def test_what_a_hook_needs_beyond_the_dependencies_is_asked_of_each_candidate_and_the_runtime_that_lacks_it_is_not_chosen(checkout, tmp_path):
    """The commit hook reads names with presidio, which the installed runtime does not have: handing it the runtime's Python made every
    commit refuse with "presidio is not installed"."""
    python = project_python(checkout, tmp_path)
    site = Path(subprocess.run([str(python), "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True,
                               capture_output=True, check=True).stdout.strip())
    (site / "only_the_project_has_this.py").write_text("")
    installed_runtime(tmp_path / "home")
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import find_python; "
            "print(find_python.capable(('only_the_project_has_this',)), find_python.capable(('only_nobody_has_this',)))")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), "-c", code, str(HOOKS)], text=True, capture_output=True, timeout=120,
                          check=False, cwd=tmp_path)
    assert done.stdout.split() == [str(python), "None"], done.stderr


@pytest.mark.parametrize("name", ["pre-commit", "commit-msg"])
def test_the_commit_hooks_ask_for_a_python_that_has_presidio(name):
    assert 'find_python.capable(("presidio_analyzer",))' in (HOOKS / name).read_text(encoding="utf-8")


def test_a_run_that_was_moved_is_not_moved_again_and_does_not_hand_the_mark_on(checkout, tmp_path):
    project_python(checkout, tmp_path)
    probe = script(checkout, "import os\nprint(f'moved={find_python.rerun()} marked={find_python.AGAIN in os.environ}')\n")
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(probe)], text=True, capture_output=True, timeout=120, check=False,
                          cwd=tmp_path, env={**os.environ, "POOLHOUSE_PYTHON_RERUN": "1"})
    assert done.stdout.strip() == "moved=False marked=False", done.stderr


@pytest.mark.parametrize("name", ["lead-review", "test", "close-work", "board_tally.py", "worktrees"])
def test_the_real_scripts_run_under_a_python_that_lacks_the_dependencies(checkout, tmp_path, name):
    """The bug itself: a `python3` that is not the project's ended `scripts/lead-review` in `ModuleNotFoundError: psutil` and made
    `poolhouse test` print an install line."""
    project_python(checkout, tmp_path)
    done = subprocess.run([str(bare_python(tmp_path / "bare")), str(SCRIPTS / name), "--help"], text=True,
                          capture_output=True, timeout=120, check=False, cwd=tmp_path, stdin=subprocess.DEVNULL)
    assert done.returncode == 0 and done.stdout.startswith("usage:"), done.stderr[-800:]
    assert "ModuleNotFoundError" not in done.stderr and "pip install" not in done.stdout + done.stderr


def test_a_hook_that_speaks_to_the_board_does_not_crash_without_the_dependencies(checkout, tmp_path):
    installed_runtime(tmp_path / "home")
    done = without_cryptography(HOOKS / "claude-subagent-start",
                                HOOKS_THAT_NEED_THE_BOARD["claude-subagent-start"], cwd=tmp_path)
    assert "Traceback" not in done.stderr and "ModuleNotFoundError" not in done.stderr, done.stderr
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("name", sorted(HOOKS_THAT_NEED_THE_BOARD))
def test_with_no_installed_runtime_a_hook_says_in_one_line_what_is_missing_and_does_not_block(checkout, tmp_path, name):
    done = without_cryptography(HOOKS / name, HOOKS_THAT_NEED_THE_BOARD[name], cwd=tmp_path)
    assert done.returncode == 0 and not done.stdout, done.stderr
    lines = done.stderr.strip().splitlines()
    assert len(lines) == 1, done.stderr
    assert "cryptography" in lines[0] and "no installed Poolhouse runtime" in lines[0] and "poolhouse runtime ensure" in lines[0]


def test_what_a_hook_could_not_do_is_recorded_for_the_agent_to_be_told(checkout, tmp_path):
    without_cryptography(HOOKS / "claude-subagent-start", HOOKS_THAT_NEED_THE_BOARD["claude-subagent-start"],
                         cwd=tmp_path)
    spooled = [line for spool in (tmp_path / "hookstate").rglob("spool.jsonl") for line in spool.read_text().splitlines()]
    assert spooled and "claude-subagent-start" in spooled[0] and "cryptography" in spooled[0]


def test_a_session_start_still_gives_every_shell_its_identity_line_without_a_runtime(checkout, tmp_path, monkeypatch):
    configuration = tmp_path / "claude"
    folder = configuration / "session-env" / SESSION
    folder.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(configuration))
    monkeypatch.setenv("CLAUDE_ENV_FILE", str(folder / "sessionstart-hook-0.sh"))
    done = without_cryptography(HOOKS / "claude-session-start",
                                HOOKS_THAT_NEED_THE_BOARD["claude-session-start"], cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert "shell_identity" in (folder / "sessionstart-hook-0.sh").read_text()


def test_every_claude_hook_that_loads_the_package_picks_an_interpreter_that_has_it():
    hooks = Path(__file__).resolve().parents[1] / "scripts" / "hooks"
    loads = re.compile(r"^(?:from poolhouse|import (?:tree_events|tree_watch|workspace_hook)$)", re.MULTILINE)
    lacking = [each.name for each in hooks.glob("claude-*")
               if loads.search(text := each.read_text(encoding="utf-8")) and "find_python." not in text]
    assert lacking == []


SCRIPTS = ROOT / "scripts"
GATE_SCRIPTS = {"reference"}
"""Scripts the gates job runs with the checkers' imports and not the library's dependencies (docs/environment.md): they need no other Python."""


def test_every_script_that_loads_the_package_picks_an_interpreter_that_has_it():
    """What a script imports from the package, or from a module of the checkout that does, is only importable under a Python that
    has the dependencies: it asks the finder first (`find_python`, or `runtime.rerun` after it for the two that keep a key)."""
    loads = re.compile(r"^(?:from poolhouse|import (?:srcpath|sealed_git|runstatus|testhistory|testselectors|primary_sync|github_status)\b)",
                       re.MULTILINE)
    lacking = [each.name for each in sorted(SCRIPTS.iterdir())
               if each.is_file() and each.read_text(encoding="utf-8", errors="replace").startswith("#!")
               and "python" in each.read_text(encoding="utf-8", errors="replace").splitlines()[0]
               and loads.search(text := each.read_text(encoding="utf-8")) and "find_python.rerun(" not in text
               and each.name not in GATE_SCRIPTS]
    assert lacking == [], lacking
