"""A confined session's test runs, made by the launcher outside its box (`isolation.test_run`) and fenced (`isolation.test_fence`): only the
test entry point, on a copy, with an allow-listed environment and a home of its own; on macOS a Seatbelt profile keeps credentials unread,
writes in the run and connections on this computer, for tests that apply sandboxes of their own too (`test_isolation_test_nest`). The runners
here are PLUMBING shell scripts in place of a project's `scripts/test`."""

from __future__ import annotations

import ctypes
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from poolhouse import delegate_confined, delegate_record, delegate_recorder, delegate_review
from poolhouse.activity import reuse
from poolhouse.isolation import test_fence, test_nest, test_run
from poolhouse.sandbox import seatbelt as seatbelt_backend
from tests.isolation_world import git
from tests.sandbox_kit import seatbelt  # noqa: F401  (a fixture)
from tests.test_delegate_record import WORK, a_run, ran

pytestmark = pytest.mark.usefixtures("seatbelt")   # the fence's profile is Seatbelt's, which exists on macOS only

OUTWARD = """
import socket, sys
try:
    socket.create_connection(("192.0.2.1", 443), timeout=1)
except PermissionError:
    sys.exit(1)
except OSError:
    sys.exit(2)
"""
"""Connects to an address reserved for documentation, which no computer has: 1 where the kernel refuses to send, 2 where it only finds nobody."""


def project(root: Path, runner: str, **files: str) -> Path:
    """A stage whose `scripts/test` is ``runner``, a PLUMBING shell script, with ``files``."""
    stage = root / "stage"
    (stage / "scripts").mkdir(parents=True)
    (stage / "scripts" / "test").write_text("#!/bin/sh\n# PLUMBING: a project's test runner\n" + runner)
    (stage / "scripts" / "test").chmod(0o755)
    for name, text in files.items():
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        (stage / name).write_text(text)
    return stage


def gone(pid: int, within: float = 10.0) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.1)
    return False


def a_token() -> str:
    """A token no other test run of this computer has, so that ending what carries it reaches this test's processes alone."""
    return f"{os.getpid()}-{secrets.token_hex(8)}"


def sleeper(token: str) -> subprocess.Popen[bytes]:
    """A process of this test's own whose environment shows ``token``, as a run's process does."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], env={**os.environ, test_run.MARKER: token})


def a_dead_launchs_token() -> str:
    """A token of runs whose launch is gone: no process has an id this high on macOS or Linux."""
    return f"4000000-{secrets.token_hex(8)}"


def left_by_a_dead_launch(token: str, began: float) -> Path:
    """What the launcher keeps of the runs ``token`` names while its launch is live: when they began."""
    test_run._tokens().mkdir(parents=True, exist_ok=True)
    kept = test_run._tokens() / f"{token}.{test_run.LIVE}"
    kept.write_text(repr(began))
    return kept


def test_only_the_projects_test_entry_point_runs(tmp_path):
    runs = test_run.Runs(str(project(tmp_path, "echo ran\n")))
    try:
        for argv in (["/bin/sh", "-c", "echo escaped"], ["./scripts/test"], [sys.executable, "scripts/test"], ["scripts/test/../../x"]):
            with pytest.raises(ValueError, match="only the project's scripts/test"):
                runs(argv)
        assert runs(["scripts/test", "all"])["output"].strip() == "ran"
    finally:
        runs.stop()


def test_a_run_is_on_a_copy_with_a_home_of_its_own_and_only_the_named_variables_of_the_launcher(tmp_path, monkeypatch):
    stage = project(tmp_path, 'echo "$PWD|$HOME|${NOT_A_REAL_API_KEY:-none}|${PLUMBING_ARBITRARY:-none}|$(cat a.py)"; echo made > made.py; exit 3\n',
                    **{"a.py": "x = 1\n"})
    monkeypatch.setenv("NOT_A_REAL_API_KEY", "not a secret")
    monkeypatch.setenv("PLUMBING_ARBITRARY", "set by the launcher")
    runs = test_run.Runs(str(stage))
    try:
        result = runs(["scripts/test", "all"])
        where, own_home, secret, arbitrary, read = result["output"].strip().split("|")
    finally:
        runs.stop()
    assert result["exit"] == 3 and (secret, arbitrary, read) == ("none", "none", "x = 1"), result
    assert Path(where).parent.parent == runs.root and Path(own_home) == runs.root / "home" and not (stage / "made.py").exists()
    assert not runs.root.exists(), "the copies and the run's home go when the launch ends"


def test_a_fenced_run_reads_no_credential_writes_nothing_outside_its_run_and_reaches_no_other_computer(tmp_path, monkeypatch):
    person = tmp_path / "person"
    (person / ".ssh").mkdir(parents=True)
    (person / ".ssh" / "id_ed25519").write_text("NOT A REAL KEY\n")
    monkeypatch.setenv("HOME", str(person))
    outside = tmp_path / "outside"
    outside.mkdir()
    runner = (f'cat {person}/.ssh/id_ed25519 >/dev/null 2>&1; echo "key $?"\n'
              f'(echo canary > {outside}/canary) 2>/dev/null; echo "outside $?"\n'
              'echo mine > "$TMPDIR/mine"; echo "own $?"\n'
              f"python3 -c '{OUTWARD}'; echo \"network $?\"\n"
              "python3 -c 'import socket; s = socket.socket(); s.bind((\"127.0.0.1\", 0)); s.listen(); socket.create_connection(s.getsockname())'; "
              'echo "loopback $?"\n')
    runs = test_run.Runs(str(project(tmp_path, runner)))
    try:
        said = dict(line.split() for line in runs(["scripts/test", "all"])["output"].strip().splitlines())
    finally:
        runs.stop()
    assert said == {"key": "1", "outside": "1", "own": "0", "network": "1", "loopback": "0"}, said
    assert not (outside / "canary").exists()


def test_only_a_process_under_this_sessions_fence_is_marked_never_one_in_another_sandbox():
    """Ending a run kills every marked process. An app's own sandbox refuses every service it does not know, this session's tag among them:
    a check of that refusal alone marked the browser and the system's agents, and ending a run killed them."""
    token = a_token()
    refusals = (f'(deny mach-lookup (global-name "{test_fence.tag(token)}"))', "(deny mach-lookup)",
                '(deny mach-lookup)(allow mach-lookup (global-name-regex #"[.]control$"))')
    started = [subprocess.Popen([seatbelt_backend.BINARY, "-p", f"(version 1)(allow default){each}", "/bin/sleep", "60"]) for each in refusals]
    ours, everything, patterned = started
    try:
        deadline = time.monotonic() + 10
        while not all(psutil.Process(each.pid).name() == "sleep" for each in started) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert test_fence.marked(ours.pid, token)
        assert not test_fence.marked(everything.pid, token), "a sandbox that refuses every name"
        assert not test_fence.marked(patterned.pid, token), "a sandbox that allows names by their shape"
        assert not test_fence.marked(os.getpid(), token)
    finally:
        for each in started:
            each.kill()
            each.wait()


def test_a_fenced_process_cannot_ask_the_system_to_start_a_program_outside_the_fence(tmp_path):
    """What launchd, LaunchServices or an app told by an Apple event starts is under no profile of the run's: it would read credentials, write
    anywhere and outlive the launch. The kernel is asked what it allows the process; nothing is started or driven."""
    token = a_token()
    child = subprocess.Popen(test_fence.wrapped(["/bin/sleep", "60"], test_fence.Fence(tmp_path / "run"), token))
    library = ctypes.CDLL("/usr/lib/system/libsystem_sandbox.dylib")
    library.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    try:
        deadline = time.monotonic() + 10
        while psutil.Process(child.pid).name() != "sleep" and time.monotonic() < deadline:
            time.sleep(0.05)
        said = {each: library.sandbox_check(child.pid, each.encode(), 0) for each in ("job-creation", "lsopen", "appleevent-send")}
    finally:
        child.kill()
        child.wait()
    assert said == {"job-creation": 1, "lsopen": 1, "appleevent-send": 1}, said


def test_no_test_a_stage_names_runs_without_the_fence(tmp_path):
    """A module that applies a sandbox runs fenced like every other, whatever the stage's own list says: macOS refuses it the system's second
    sandbox, and the one the run names applies it inside the fence."""
    outside = tmp_path / "outside"
    outside.mkdir()
    runner = ('/usr/bin/sandbox-exec -p "(version 1)(allow default)" /usr/bin/true 2>/dev/null; echo "system $?"\n'
              f'"$POOLHOUSE_NESTED_SANDBOX" -p "(version 1)(allow default)" /usr/bin/touch {outside}/canary 2>/dev/null; echo "outside $?"\n'
              '"$POOLHOUSE_NESTED_SANDBOX" -p "(version 1)(allow default)" /usr/bin/touch "$TMPDIR/mine"; echo "own $?"\n')
    stage = project(tmp_path, runner, **{"tests/seatbelt-modules.txt": "test_nest.py\n", "tests/test_nest.py": ""})
    runs = test_run.Runs(str(stage))
    try:
        said = dict(line.split() for line in runs(["scripts/test", "all", "tests/test_nest.py"])["output"].strip().splitlines())
    finally:
        runs.stop()
    assert said == {"system": "71", "outside": "1", "own": "0"}, said
    assert not (outside / "canary").exists() and [each.argv for each in runs.ran] == [("scripts/test", "all", "tests/test_nest.py")]


def test_a_run_has_a_rust_build_folder_of_its_own_and_never_writes_the_accounts(tmp_path, monkeypatch):
    """Others execute what is in the account's build folder; a run is told it as a seed to clone from and builds in its own."""
    account = tmp_path / "cargo"
    (account / "test-node").mkdir(parents=True)
    monkeypatch.setenv("DEV_TEST_CARGO_DIR", str(account))
    runner = ('(echo canary > "$DEV_TEST_CARGO_SEED/test-node/canary") 2>/dev/null; echo "seed $?"\n'
              'mkdir -p "$DEV_TEST_CARGO_DIR/test-node" && echo made > "$DEV_TEST_CARGO_DIR/test-node/made"; echo "own $?"\n'
              'echo "$DEV_TEST_CARGO_SEED $DEV_TEST_CARGO_DIR"\n')
    runs = test_run.Runs(str(project(tmp_path, runner)))
    try:
        seed, own, where = runs(["scripts/test", "all"])["output"].strip().split("\n")
        assert (seed.split()[1], own.split()[1]) == ("1", "0")
        assert where.split()[0] == str(account.resolve()) and Path(where.split()[1]).is_relative_to(runs.root)
    finally:
        runs.stop()
    assert list((account / "test-node").iterdir()) == []


def test_a_run_writes_in_the_shared_temporary_folder_only_names_of_its_own_and_lists_processes(tmp_path):
    """Tests make short folders in /tmp by name; a run's carry its tag, and nothing another process keeps there is changed. `ps`, which the
    system starts in no sandbox, lists processes."""
    theirs = Path(tempfile.mkdtemp(prefix="ph-theirs-", dir="/private/tmp"))
    (theirs / "script.sh").write_text("as it was\n")
    runner = f'''python3 - <<'EOF'
import os, socket, subprocess, tempfile
def tried(what):
    try:
        what()
        return "done"
    except OSError:
        return "refused"
made = tempfile.mkdtemp(prefix="ml", dir="/tmp")
s = socket.socket(socket.AF_UNIX)
deep = os.path.join(tempfile.mkdtemp(), "a-server-of-the-test")
print("tagged", tried(lambda: s.bind(deep)), os.path.basename(made).startswith("ml" + os.environ["POOLHOUSE_TEST_TMP_TAG"]))
print("named", tried(lambda: open(tempfile.NamedTemporaryFile(prefix="n", dir="/tmp").name + "2", "w")))
print("theirs", tried(lambda: open("{theirs}/script.sh", "a").write("more")))
print("new", tried(lambda: open("{theirs}/new", "w")))
print("fixed", tried(lambda: open("/tmp/ml-a-fixed-name-{os.getpid()}", "w")))
print("ps", subprocess.run(["/bin/ps", "-o", "pid=", "-p", str(os.getpid())], capture_output=True, text=True).stdout.strip() == str(os.getpid()))
print("folder", made)
EOF
'''
    runs = test_run.Runs(str(project(tmp_path, runner)))
    try:
        said = dict(line.split(" ", 1) for line in runs(["scripts/test", "all"])["output"].strip().splitlines())
        made = Path(said.pop("folder"))
        assert said == {"tagged": "done True", "named": "done", "theirs": "refused", "new": "refused", "fixed": "refused", "ps": "True"}, said
        assert made.is_dir()
    finally:
        runs.stop()
        assert (theirs / "script.sh").read_text() == "as it was\n" and not list(theirs.glob("new"))
        shutil.rmtree(theirs)
    assert not made.exists() and not runs.fence.root.exists(), "what the run made there goes when the launch ends"


def test_a_question_about_a_submitted_job_is_answered_in_the_copy_it_was_submitted_from(tmp_path):
    """`scripts/test wait JOB` and `result JOB` judge the job's files as they were at the submit, not as the stage has them by then."""
    stage = project(tmp_path, '[ "$1" = submit ] && echo 20261128-141024-d92b && exit 0\necho "$PWD $(cat a.py)"\n', **{"a.py": "before\n"})
    runs = test_run.Runs(str(stage))
    try:
        assert runs(["scripts/test", "submit", "all", "tests/test_x.py"])["output"].strip() == "20261128-141024-d92b"
        (stage / "a.py").write_text("after\n")
        asked = runs(["scripts/test", "result", "20261128-141024-d92b"])["output"].split()
        fresh = runs(["scripts/test", "all", "tests/test_x.py"])["output"].split()
        other = runs(["scripts/test", "result", "20261128-999999-0000"])["output"].split()
    finally:
        runs.stop()
    assert asked[1] == "before" and Path(asked[0]).name == "1", "the copy of the submit"
    assert fresh[1] == other[1] == "after" and len({asked[0], fresh[0], other[0]}) == 3, "anything else has a fresh copy"
    assert [Path(each.argv[1]).name for each in runs.ran] == ["submit", "result", "all", "result"], "every run as the launcher made it"


def test_what_a_run_leaves_running_outlives_its_command_until_the_launch_ends_and_its_copies_are_one_project(tmp_path):
    stage = project(tmp_path, '/bin/sleep 120 > /dev/null 2>&1 &\necho $!\nsetsid_free=$(git config remote.origin.url); echo "$setsid_free"\n')
    git(stage, "init", "-q")
    runs = test_run.Runs(str(stage))
    try:
        pid, origin = runs(["scripts/test", "submit", "all"])["output"].split()
        assert psutil.pid_exists(int(pid)), "a job the command started is still running"
        assert runs(["scripts/test", "all"])["output"].split()[1] == origin and origin.startswith("poolhouse-test-runs:")
        assert "origin" not in subprocess.run(["git", "-C", str(stage), "remote"], capture_output=True, text=True, check=True).stdout
    finally:
        runs.stop()
    assert gone(int(pid)), "ended with the launch"


def test_what_a_run_leaves_under_a_sandbox_of_its_own_ends_with_the_launch_though_it_shows_no_environment(tmp_path):
    """A process a test put in a sandbox of its own is under another profile, and Apple's own programs show no other process their
    environment: it ends with the launch as every process of the run does."""
    stage = project(tmp_path, '"$POOLHOUSE_NESTED_SANDBOX" -p "(version 1)(deny default)(allow process*)(allow file-read*)(allow sysctl-read)" '
                    '/bin/sleep 120 > /dev/null 2>&1 &\necho $!\n/bin/sleep 1\n', **{"tests/test_nest.py": ""})
    runs = test_run.Runs(str(stage))
    left = 0
    try:
        left = int(runs(["scripts/test", "all", "tests/test_nest.py"])["output"].split()[0])
        assert psutil.pid_exists(left)
        runs.stop()
        assert gone(left)
    finally:
        runs.stop()
        if left and psutil.pid_exists(left):
            psutil.Process(left).kill()


def test_a_run_past_its_time_limit_is_ended_alone_and_leaves_the_sessions_other_runs(tmp_path, monkeypatch):
    runner = '[ "$1" = submit ] && { /bin/sleep 120 > /dev/null 2>&1 & echo $!; exit 0; }\nexec /bin/sleep 40\n'
    stage = project(tmp_path, runner, **{"tests/test_nest.py": "", "tests/test_plain.py": ""})
    runs = test_run.Runs(str(stage))
    try:
        other = int(runs(["scripts/test", "submit", "all", "tests/test_plain.py"])["output"].split()[0])
        monkeypatch.setattr(test_run, "MOST_SECONDS", 1.0)
        began = time.monotonic()
        result = runs(["scripts/test", "all", "tests/test_nest.py"])
        assert result["exit"] == 124 and "was ended after" in result["output"], result
        assert time.monotonic() - began < 20, "the run itself is ended at its limit, an Apple program too"
        assert psutil.pid_exists(other) and psutil.Process(other).status() != psutil.STATUS_ZOMBIE, "the other run goes on"
    finally:
        runs.stop()
    assert gone(other)


def test_a_run_longer_than_a_shell_command_goes_on_and_is_answered_by_its_id(tmp_path, monkeypatch):
    """A shell command of the box is ended after its limit; a test run takes as long as it takes."""
    monkeypatch.setattr(test_run, "FOLLOW", 1.0)
    runner = '[ "$1" = wait ] && echo "the box runner was asked" && exit 9\necho begun\n/bin/sleep 4\necho "== 1 passed in 4.0s =="\n'
    runs = test_run.Runs(str(project(tmp_path, runner)))
    try:
        first = runs(["scripts/test", "all", "tests/test_x.py"])
        ident = runs.went[-1]
        assert first["exit"] == test_run.STILL and f"scripts/test wait {ident}" in first["output"] and "begun" in first["output"], first
        assert runs.ran == [], "nothing is evidence before it has ended"
        assert runs(["scripts/test", "status", ident])["exit"] == test_run.STILL
        asked = runs(["scripts/test", "wait", ident, "--timeout", "1"])
        for _ in range(20):
            if asked["exit"] != test_run.STILL:
                break
            asked = runs(["scripts/test", "wait", ident])
        assert asked["exit"] == 0 and "1 passed" in asked["output"], asked
        assert runs(["scripts/test", "result", ident])["output"] == asked["output"]
        assert [(each.argv, each.exit) for each in runs.ran] == [(("scripts/test", "all", "tests/test_x.py"), 0)], "kept once, as it was asked"
    finally:
        runs.stop()


def test_a_going_run_that_is_cancelled_ends_and_a_question_takes_no_runs_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(test_run, "FOLLOW", 1.0)
    monkeypatch.setattr(test_run, "MOST_RUNS", 1)
    runs = test_run.Runs(str(project(tmp_path, '[ "$1" = status ] && exit 0\necho $$\nexec /bin/sleep 120\n')))
    try:
        said = runs(["scripts/test", "all", "tests/test_x.py"])
        deadline = time.monotonic() + 30
        while not said["output"].split("ends:\n")[1].split() and time.monotonic() < deadline:
            said = runs(["scripts/test", "wait", runs.went[-1], "--timeout", "1"])
        pid = int(said["output"].split("ends:\n")[1].split()[0])
        began = time.monotonic()
        assert runs(["scripts/test", "status"])["exit"] == 0 and time.monotonic() - began < 15, "answered while the one run's turn is taken"
        ended = runs(["scripts/test", "cancel", runs.went[-1]])
        assert ended["exit"] != test_run.STILL and gone(pid), ended
    finally:
        runs.stop()


def test_what_a_launch_that_died_left_is_ended_and_removed_by_the_next(tmp_path):
    token = a_dead_launchs_token()
    kept = left_by_a_dead_launch(token, began=time.time())
    left = Path(tempfile.mkdtemp(prefix=f"{test_run.PREFIX}4000000-", dir=tempfile.gettempdir()))
    stray = sleeper(token)
    try:
        runs = test_run.Runs(str(project(tmp_path, "echo ran\n")))
        runs.stop()
        assert not left.exists() and gone(stray.pid) and not kept.exists()
    finally:
        stray.kill()
        stray.wait()


def test_a_process_that_was_running_before_the_runs_began_is_never_ended_with_them():
    """What ran before a launch's runs began is not theirs, whatever it carries: the sweep of a dead launch leaves it."""
    token = a_dead_launchs_token()
    stray = sleeper(token)
    try:
        kept = left_by_a_dead_launch(token, began=time.time() + 3600)   # runs that began long after the process did
        test_run.sweep()
        assert not gone(stray.pid, within=2.0) and not kept.exists()
    finally:
        stray.kill()
        stray.wait()


def test_a_delegates_record_takes_a_test_run_only_from_what_the_launcher_ran(tmp_path):
    """What the box prints is the session's to write: where the launcher runs the tests, a line it ran nothing for records no test run, and one
    it did run records what its own run said."""
    name, command = a_run("child-launcher"), "scripts/test all tests/x.py"
    runs = test_run.Runs(str(project(tmp_path, '# a box hands its command over through $POOLHOUSE_TESTS\necho "== 1 failed in 0.1s =="; exit 1\n')))
    try:
        going = delegate_recorder.of(name).of_pass(WORK)
        going.boxed(SimpleNamespace(env={}, untested="", made=SimpleNamespace(lacks="", services=[runs])))
        going._files = lambda: "the-files"
        delegate_recorder.of(name).add("attempt", phase="work")
        for call, launched in (("c1", False), ("c2", True)):
            going.asked(call, "Bash", {"command": command}, False)
            if launched:
                runs(command.split())
            ran(delegate_confined.Stream(record=going), command, "== 9 passed in 1.0s ==", 0, call)
    finally:
        runs.stop()
    found = [each for each in delegate_record.read(name)[0] if each["kind"] == "test"]
    assert [(each["exit"], each["failed"], each["passed"]) for each in found] == [(1, 1, 0)], found
    shown = delegate_review.tested(name, "the-files")
    assert "1 failed" in shown and "9 passed" not in shown, shown


def test_a_delegates_record_takes_a_run_that_went_past_its_call_when_its_answer_comes(tmp_path, monkeypatch):
    """The first command answers nothing yet and records no result; the `wait` that gets one records the launcher's, with the files as the
    first command found them."""
    monkeypatch.setattr(test_run, "FOLLOW", 1.0)
    name, command = a_run("child-going"), "python -m pytest tests/x.py"
    runs = test_run.Runs(str(project(tmp_path, '# a box hands its command over through $POOLHOUSE_TESTS\n/bin/sleep 3\necho "== 2 passed in 3.0s =="\n')))
    try:
        going = delegate_recorder.of(name).of_pass(WORK)
        going.boxed(SimpleNamespace(env={}, untested="", made=SimpleNamespace(lacks="", services=[runs])))
        files = iter(["as-asked", "changed-since", "changed-since"])
        going._files = lambda: next(files)
        delegate_recorder.of(name).add("attempt", phase="work")
        going.asked("c1", "Bash", {"command": command}, False)
        said = runs(["scripts/test", "full", "tests/x.py"])
        ran(delegate_confined.Stream(record=going), command, said["output"], said["exit"], "c1")
        assert not [each for each in delegate_record.read(name)[0] if each["kind"] == "test"], "a run that goes on is no result"
        ident = runs.went[-1]
        asked = f"scripts/test wait {ident}"
        time.sleep(3)   # the run has ended by the time it is asked for
        going.asked("c2", "Bash", {"command": asked}, False)
        answered = runs(asked.split())
        ran(delegate_confined.Stream(record=going), asked, answered["output"], answered["exit"], "c2")
    finally:
        runs.stop()
    found = [each for each in delegate_record.read(name)[0] if each["kind"] == "test"]
    assert [(each["exit"], each["passed"], each["files"]) for each in found] == [(0, 2, "as-asked")], found


def test_a_runs_results_and_jobs_are_kept_in_the_run_where_the_fence_lets_it_write(tmp_path, monkeypatch):
    """The project's runner keeps its results and background jobs beside the test broker's folder, which a fenced run does not write: without a
    folder of its own it ends before any test."""
    fence = test_fence.Fence(tmp_path / "run")
    for name, value in test_fence.environment(fence, tmp_path / "copy", "m").items():
        monkeypatch.setenv(name, value)
    assert reuse.reuse_base().is_relative_to(fence.root), reuse.reuse_base()


def test_a_committed_file_the_stage_was_not_given_is_written_back_but_never_through_a_link_out_of_the_copy(tmp_path):
    copy = tmp_path / "copy"
    (copy / "deep").mkdir(parents=True)
    (copy / "deep" / "credentials.toml").write_text("[schema]\n")
    git(copy, "init", "-q")
    git(copy, "add", "deep/credentials.toml")
    git(copy, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c")
    git(copy, "update-index", "--skip-worktree", "deep/credentials.toml")
    (copy / "deep" / "credentials.toml").unlink()
    test_run._given_back(copy)
    assert (copy / "deep" / "credentials.toml").read_text() == "[schema]\n"
    (copy / "deep" / "credentials.toml").unlink()
    (copy / "deep").rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (copy / "deep").symlink_to(outside, target_is_directory=True)
    test_run._given_back(copy)
    assert list(outside.iterdir()) == [], "a linked folder is not followed out of the copy"


def test_the_environment_of_a_run_is_named_one_by_one(tmp_path, monkeypatch):
    monkeypatch.setenv("SSH_AUTH_SOCK", "/private/tmp/com.apple.launchd.x/Listeners")
    monkeypatch.setenv("GITHUB_TOKEN", "not a real token")
    fence = test_fence.Fence(tmp_path / "run")
    made = test_fence.environment(fence, tmp_path / "copy", "m")
    assert set(made) <= {*test_fence.PASSED, "HOME", "TMPDIR", "POOLHOUSE_HOME", "POOLHOUSE_CACHE", "DEV_TEST_SLOTS_DIR", "DEV_TEST_REUSE_DIR",
                         "DEV_TEST_CARGO_DIR", "DEV_TEST_CARGO_SEED", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "xcrun_nocache", test_nest.ENV,
                         "POOLHOUSE_TEST_TMP_TAG", "CFFIXED_USER_HOME", "MAC_CHROMIUM_TMPDIR", test_run.MARKER}, sorted(made)
    assert made["HOME"] == str(fence.home) and made["POOLHOUSE_HOME"] == str(fence.state) and "SSH_AUTH_SOCK" not in made
