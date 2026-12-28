"""What a fenced test run (`isolation.test_fence`) reads: of the account's home and every other private tree only what it needs, of other
processes nothing a key could be in, and no secret file of the project in its copy. Every secret here is a canary this test made, in a home of
its own; the processes asked about are this test's own, and the account's own home is only asked about, never read. The runners are PLUMBING
scripts in place of a project's `scripts/test`."""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil
import pytest

from poolhouse import accountroots, home
from poolhouse.isolation import test_fence, test_run
from tests.isolation_world import git
from tests.sandbox_kit import seatbelt  # noqa: F401  (a fixture)
from tests.test_isolation_test_run import a_token, project

pytestmark = pytest.mark.usefixtures("seatbelt")   # the fence's profile is Seatbelt's, which exists on macOS only

PATH_FILTER, DOMAIN_FILTER = 1, 6
"""``SANDBOX_FILTER_PATH`` and ``SANDBOX_FILTER_PREFERENCE_DOMAIN``: what the argument of `sandbox_check` that follows names."""

READER = '''#!/usr/bin/env python3
# PLUMBING: a project's test runner, which says what of the files it is given the run reads
import ctypes, json, os
asked = json.load(open("asked.json"))
libc = ctypes.CDLL(None, use_errno=True)
def read(path):
    try:
        if os.path.isdir(path):
            os.listdir(path)
        else:
            open(path, "rb").read()
        return "read"
    except PermissionError:
        return "refused"
    except FileNotFoundError:
        return "absent"
def copied(path, name):
    """A clone and a hard link of ``path`` into the run's own folder, read there."""
    out = {}
    for how, make in (("clone", lambda to: libc.clonefile(path.encode(), to.encode(), 0)),
                      ("link", lambda to: libc.link(path.encode(), to.encode()))):
        to = os.path.join(os.environ["TMPDIR"], how + name)
        out[how] = "read" if make(to) == 0 and read(to) == "read" else "refused"
    return out
said = {name: read(path) for name, path in asked["read"].items()}
for name, path in asked["copied"].items():
    said.update({f"{how} {name}": got for how, got in copied(path, name).items()})
print(json.dumps(said))
'''


def written(at: Path, text: str = "CANARY, NOT A REAL SECRET\n") -> Path:
    at.parent.mkdir(parents=True, exist_ok=True)
    at.write_text(text)
    return at.resolve()


def asked(stage_root: Path, read: dict[str, Path], copied: dict[str, Path] | None = None, **given) -> dict[str, str]:
    """What a run says it reads of ``read``, and of a clone and a hard link of each of ``copied``; ``given`` are the arguments of the runs."""
    wanted = {"read": {name: str(path) for name, path in read.items()}, "copied": {name: str(path) for name, path in (copied or {}).items()}}
    stage = project(stage_root, "", **{"asked.json": json.dumps(wanted)})
    (stage / "scripts" / "test").write_text(READER)
    runs = test_run.Runs(str(stage), **given)
    try:
        result = runs(["scripts/test", "all"])
    finally:
        runs.stop()
    assert result["exit"] == 0, result["output"]
    return json.loads(result["output"].strip().splitlines()[-1])


def test_a_fenced_run_reads_nothing_of_the_accounts_home_it_does_not_need_whatever_the_file_is_called(tmp_path, monkeypatch):
    person = tmp_path / "person"
    monkeypatch.setenv("HOME", str(person))
    hidden = {name: written(person / name) for name in (
        ".claude.json", ".claude/.credentials.json", ".ollama/id_ed25519", "project/.env", "project/server.pem",
        "Documents/notes-with-no-telling-name.txt", ".config/some-tool/session", ".cargo/credentials.toml", ".local/share/uv/credentials/credentials.toml",
        ".nvm/.npmrc", ".cache/huggingface/token", ".lbdb/some-database-of-the-account")}
    hidden["state file of no listed name"] = written(home.home() / "memory-canary.json")
    hidden["another program's file in the shared temporary folder"] = written(Path(tempfile.mkdtemp(prefix="ph-theirs-", dir="/private/tmp")) / "f")
    hidden["listing of the home"] = person.resolve()
    needed = {name: written(person / name) for name in (".nvm/versions/node/v0/bin/node", ".cargo/registry/index/config.json",
                                                         ".cache/huggingface/hub/models/config.json",
                                                         ".lbdb/extension/0.23.0/osx_arm64/fts/libfts.lbug_extension")}   # the graph's, installed before
    try:
        said = asked(tmp_path, {**hidden, **needed}, copied={"key": hidden[".ollama/id_ed25519"], "notes": hidden["project/.env"]})
    finally:
        shutil.rmtree(hidden["another program's file in the shared temporary folder"].parent)
    expected = {**dict.fromkeys(hidden, "refused"), **dict.fromkeys(needed, "read"),
                **{f"{how} {name}": "refused" for how in ("clone", "link") for name in ("key", "notes")}}
    assert said == expected, {name: got for name, got in said.items() if got != expected[name]}


def test_a_fenced_run_reads_what_the_launcher_gave_it_and_no_other_runs_copy(tmp_path, monkeypatch):
    person = tmp_path / "person"
    monkeypatch.setenv("HOME", str(person))
    given = written(person / "project" / ".venv" / "lib" / "module.py").parent.parent
    kept = written(person / "project" / "app.py")
    assert asked(tmp_path / "a", {"given": given / "lib" / "module.py", "beside it": kept}, reads=(str(given.resolve()),)) == {
        "given": "read", "beside it": "refused"}
    stage = project(tmp_path / "b", 'echo mine > mine.txt; cat "$PWD/../../1/copy/mine.txt" 2>/dev/null; echo "$?"\n')
    runs = test_run.Runs(str(stage))
    try:
        first, second = (runs(["scripts/test", "all"])["output"].split() for _ in range(2))
    finally:
        runs.stop()
    assert first == ["mine", "0"] and second == ["1"], (first, second)


def test_a_given_folder_that_holds_the_home_gives_a_run_nothing_of_it(tmp_path, monkeypatch):
    person = tmp_path / "person"
    monkeypatch.setenv("HOME", str(person))
    notes = written(person / "notes.txt")
    monkeypatch.setenv("HF_HOME", str(person))
    assert asked(tmp_path, {"notes": notes}, reads=(str(person.resolve()), str(tmp_path.resolve().parent))) == {"notes": "refused"}


def test_the_accounts_own_home_is_refused_whatever_home_the_launcher_has(tmp_path, monkeypatch):
    """The kernel is asked what it allows a fenced process; nothing of the account's home is opened, and no setting an app keeps is read."""
    monkeypatch.setenv("HOME", str(tmp_path / "person"))
    account = accountroots.account_roots()[0].parent
    token = a_token()
    child = subprocess.Popen(test_fence.wrapped(["/bin/sleep", "60"], test_fence.Fence(tmp_path / "run"), token))
    library = ctypes.CDLL("/usr/lib/system/libsystem_sandbox.dylib")
    library.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]   # the path after them is a variadic argument
    try:
        deadline = time.monotonic() + 10
        while psutil.Process(child.pid).name() != "sleep" and time.monotonic() < deadline:
            time.sleep(0.05)
        said = {name: library.sandbox_check(child.pid, b"file-read-data", PATH_FILTER, ctypes.c_char_p(str(account / name).encode()))
                for name in ("", ".claude.json", ".claude/.credentials.json", ".ollama/id_ed25519", "a-file-of-no-telling-name")}
        preferences = [library.sandbox_check(child.pid, b"user-preference-read", DOMAIN_FILTER, ctypes.c_char_p(each))
                       for each in (b"org.example.an-apps-settings", b"kCFPreferencesAnyApplication")]
    finally:
        child.kill()
        child.wait()
    assert said == dict.fromkeys(said, 1) and preferences == [1, 0], (said, preferences)


ASKING = '''#!{python}
# PLUMBING: a project's test runner, which asks what the run is told of a process outside it and of its own
import ctypes, json, os, subprocess, sys, time
import psutil
pid, canary, said = {pid}, {canary!r}, {{}}
def procargs(target):
    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, target)   # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(1 << 20)
    held = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, held, ctypes.byref(size), None, 0):
        raise OSError(ctypes.get_errno(), "KERN_PROCARGS2")
    return held.raw[:size.value]
def ran(*argv):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise OSError(done.returncode, done.stderr)
    return done.stdout
def other(name, ask):
    try:
        got = str(ask())
        said[name] = "told the canary" if canary in got else "answered"
    except (OSError, psutil.Error):
        said[name] = "refused"
other("ps", lambda: ran("/bin/ps", "eww", "-p", str(pid)))
other("procargs", lambda: procargs(pid))
other("environment", lambda: psutil.Process(pid).environ())
other("arguments", lambda: psutil.Process(pid).cmdline())
other("open files", lambda: psutil.Process(pid).open_files())
other("pgrep", lambda: ran("/usr/bin/pgrep", "-lf", canary))
other("memory", lambda: ran("/usr/bin/vmmap", str(pid)) and "")
other("launchd", lambda: ran("/bin/launchctl", "print", "pid/" + str(pid)) and "")
def own(name, ask):
    try:
        said[name] = "told" if ask() else "empty"
    except (OSError, psutil.Error) as why:
        said[name] = "refused " + str(why)
own("own", lambda: psutil.Process().environ()[{marker!r}] and procargs(os.getpid()) and psutil.Process().open_files() is not None)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "mine"], env=dict(os.environ, MINE="1"))
nested = subprocess.Popen([os.environ["POOLHOUSE_NESTED_SANDBOX"], "-p", "(version 1)(allow default)", sys.executable, "-c",
                           "import time; time.sleep(60)", "nested"])
time.sleep(1)
own("child", lambda: psutil.Process(child.pid).environ()["MINE"] == "1" and "mine" in psutil.Process(child.pid).cmdline())
own("sandboxed child", lambda: "nested" in psutil.Process(nested.pid).cmdline())
own("listing", lambda: {{os.getpid(), child.pid}} <= {{each.pid for each in psutil.Process().children()}} | {{os.getpid()}})
held = (ctypes.c_int * 64)()   # the list a tree of processes is followed by (`sandbox.process_tree`)
own("followed", lambda: ctypes.CDLL("/usr/lib/libproc.dylib").proc_listchildpids(os.getpid(), held, ctypes.sizeof(held)) > 0)
child.kill(); nested.kill(); child.wait(); nested.wait()
print(json.dumps(said))
'''


def test_a_fenced_run_is_told_nothing_of_another_processes_arguments_environment_files_or_memory_and_all_of_its_own(tmp_path):
    """The process asked about is this test's own, with a canary in its arguments and its environment."""
    canary = f"CANARY-{secrets.token_hex(8)}"
    theirs = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", canary], env={**os.environ, "NOT_A_REAL_KEY": canary})
    runner = ASKING.format(python=sys.executable, pid=theirs.pid, canary=canary, marker=test_run.MARKER)
    stage = project(tmp_path, "")
    (stage / "scripts" / "test").write_text(runner)
    runs = test_run.Runs(str(stage))
    try:
        result = runs(["scripts/test", "all"])
    finally:
        runs.stop()
        theirs.kill()
        theirs.wait()
    assert result["exit"] == 0, result["output"]
    said = json.loads(result["output"].strip().splitlines()[-1])
    own = ("own", "child", "sandboxed child", "listing", "followed")
    assert said == {**dict.fromkeys(("ps", "procargs", "environment", "arguments", "open files", "pgrep", "memory", "launchd"), "refused"),
                    **dict.fromkeys(own, "told")}, said


def test_no_run_reads_a_secret_file_of_the_project_that_nobody_committed(tmp_path):
    """A project's `.env` and keys are in no run's copy. What its history holds, what only looks like one and what a run's session wrote
    itself are."""
    committed = {"app.py": "x = 1\n", "contracts/credentials.toml": "[schema]\n", ".env.example": "KEY=\n", "config/secrets.yaml": "a: 1\n"}
    stage = project(tmp_path, 'while read -r name; do if [ -e "$name" ] || [ -L "$name" ]; then echo "$name here"; else echo "$name gone"; fi; '
                    'done < names\n', **committed)
    git(stage, "init", "-q")
    git(stage, "add", "scripts/test", *committed)
    git(stage, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c")
    secret = (".env", "server.pem", "deploy/id_ed25519", "deploy/.env.production", ".aws/config", "config/secrets.yaml", "tls/server.key")
    for name in secret:   # `config/secrets.yaml` is committed, and changed since to hold what nobody committed
        written(stage / name)
    (stage / "linked.pem").symlink_to(stage / "app.py")
    written(stage / ".venv" / "lib" / "certifi" / "cacert.pem", "a public certificate bundle\n")
    shown = ("app.py", "contracts/credentials.toml", ".env.example", ".venv/lib/certifi/cacert.pem", "fixtures/made-by-the-session.pem")
    (stage / "names").write_text("".join(f"{name}\n" for name in (*secret, "linked.pem", *shown)))
    runs = test_run.Runs(str(stage))
    try:
        written(stage / "fixtures" / "made-by-the-session.pem", "a fixture the session wrote\n")
        said = dict(line.split() for line in runs(["scripts/test", "all"])["output"].strip().splitlines())
    finally:
        runs.stop()
    assert said == {**dict.fromkeys((*secret, "linked.pem"), "gone"), **dict.fromkeys(shown, "here")}, said
    assert all((stage / name).is_file() for name in secret), "the stage keeps its files"
