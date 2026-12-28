"""The environment received tests run in: Poolhouse's own, holding what the preflight of a test run asks for, built before any shard and
never inside one. Nothing here reaches the network: an installer is stood in for (plumbing only, it installs nothing), or the package
source is one that is refused before anything is sent."""

from __future__ import annotations

import re
import subprocess
import sys
import time
import venv
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from poolhouse import lock, node_supervise, pinned, provision
from poolhouse.fleet import shard_box, shard_run, shard_runner, shard_tree
from poolhouse.net import policy, uvinstall

ROOT = Path(__file__).resolve().parents[1]
ID = "0" * 32


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(shard_box, "_fence", lambda: None)
    monkeypatch.setattr(shard_box, "needs_fence", lambda: False)


@pytest.fixture
def installs_allowed(monkeypatch):
    monkeypatch.delenv(provision.SWITCH, raising=False)


@pytest.fixture
def started(monkeypatch):
    """The preparations asked for, none of them run."""
    asked = []
    monkeypatch.setattr(shard_runner, "_start", lambda: asked.append(True), raising=False)
    return asked


def site_of(environment: Path) -> Path:
    return environment / ("Lib" if sys.platform == "win32" else f"lib/python{sys.version_info[0]}.{sys.version_info[1]}") / "site-packages"


def passed_here() -> Path:
    """An empty environment marked as one that passed the preflight (plumbing: nothing is in it)."""
    built = shard_runner.folder()
    venv.create(built, with_pip=False, symlinks=sys.platform != "win32")
    (built / shard_runner.READY).write_text(str(site_of(built).stat().st_mtime_ns), encoding="utf-8")
    return built


def shard(tmp_path, timeout_s=60):
    source = tmp_path / "tree"
    source.mkdir()
    (source / "test_one.py").write_text("def test_one():\n    pass\n")
    subprocess.run(["git", "init", "-q"], cwd=source, check=True)
    tree, digest = shard_tree.pack(source)
    folder = tmp_path / "job"
    folder.mkdir()
    return {"id": ID, "tree_sha256": digest, "tier": "all", "files": [], "timeout_s": timeout_s}, tree, folder


def command(tree, tier, files, junit):
    return [sys.executable, "-c", "import os; print('member test ran', os.environ.get('POOLHOUSE_INSTALL_AT_NEED'), "
                                  "os.environ.get('PYTHONPATH', ''))"]


def test_the_environment_holds_the_test_extra_the_preflight_asks_for():
    asked = {canonicalize_name(Requirement(one).name) for one in provision.requirements("test")}
    held = {one.name for one in shard_runner.releases()}
    assert {"torch", "pytest", "distlib"} <= asked and asked <= held, sorted(asked - held)


def test_a_lock_that_holds_no_release_for_this_system_refuses_naming_what_is_missing(tmp_path, monkeypatch, installs_allowed, started):
    elsewhere = [pinned.Entry(one.requirement, (one.lines[0].replace(" \\", " ; sys_platform == 'plan9' \\", 1), *one.lines[1:]), one.via)
                 if one.name == "distlib" else one for one in pinned.entries()]
    path = tmp_path / "requirements.lock"
    path.write_text(pinned.text(elsewhere), encoding="utf-8")
    monkeypatch.setattr(pinned, "FILE", path)
    said = shard_runner.refusal()
    assert "distlib" in said and "cannot be installed here" in said and not started, said


def test_the_first_ask_starts_one_preparation_and_says_it_is_preparing(installs_allowed, started):
    assert shard_runner.refusal().startswith("preparing:")
    assert shard_runner.refusal().startswith("preparing:") and len(started) == 1
    with lock.only_one(shard_runner.root() / shard_runner.INSTALLING):
        assert shard_runner.refusal().startswith("preparing:") and len(started) == 1


@pytest.mark.slow
def test_an_install_that_installs_nothing_is_never_ready_and_says_what_is_missing(monkeypatch, installs_allowed, started):
    monkeypatch.setattr(provision, "_install", lambda python, locked: subprocess.CompletedProcess([], 0, "", ""))  # plumbing: installs nothing
    assert shard_runner.prepare() == 70
    assert not shard_runner.ready() and not shard_runner.folder().exists()
    said = shard_runner.refusal()
    assert "could not be prepared" in said and "preflight" in said and "cryptography is not installed" in said, said
    assert "pip install" not in said and not started, "it waits before the next try"


@pytest.mark.slow
def test_an_install_past_its_time_limit_is_ended_and_that_is_the_reason(monkeypatch, installs_allowed, started):
    def slow(python, locked, *, timeout, environment, offline=False):   # plumbing: a sleeping child stands in for the installer
        return subprocess.run([sys.executable, "-c", "import time; time.sleep(120)"], timeout=timeout, check=False)

    monkeypatch.setattr(uvinstall, "install", slow)
    monkeypatch.setattr(provision, "INSTALL_S", 1.0)
    began = time.monotonic()
    assert shard_runner.prepare() == 70
    assert time.monotonic() - began < 90
    assert "timed out after 1.0 seconds" in shard_runner.refusal()


def test_a_refused_package_source_is_unavailable_with_the_reason(monkeypatch, installs_allowed):
    def refuse(python, locked):
        raise policy.NeedsApproval("packages.example.invalid", "Python packages")

    monkeypatch.setattr(provision, "_install", refuse)
    with pytest.raises(provision.Unavailable, match="not on the allow-list"):
        provision.install("test", Path(sys.executable), shard_runner.releases()[:1])


def test_a_failed_or_interrupted_preparation_is_tried_again_after_a_wait(installs_allowed, started, monkeypatch):
    shard_runner._note("failed", 2, "no room on the disk")
    said = shard_runner.refusal()
    assert "no room on the disk" in said and "2 min" in said and not started
    now = time.time()
    monkeypatch.setattr(shard_runner.time, "time", lambda: now + 121)
    again = shard_runner.refusal()
    assert again.startswith("preparing:") and "no room on the disk" in again and len(started) == 1
    monkeypatch.setattr(shard_runner.time, "time", lambda: now + 121 + shard_runner.STARTING_S + 1)
    assert "interrupted" in shard_runner.refusal(), "the started process never took the lock"


@pytest.mark.slow
def test_the_nodes_question_starts_a_preparation_that_outlives_it_and_then_says_why_it_failed(monkeypatch, installs_allowed):
    ask = re.search(r'const ASK: &str = "(.*)";', (ROOT / "app/poolhouse-node/src/shard/runtime.rs").read_text(encoding="utf-8")).group(1)
    monkeypatch.setenv("PIP_INDEX_URL", "http://packages.example.invalid/simple")   # refused before anything is sent

    def asked() -> tuple[int, str]:
        done = subprocess.run([sys.executable, "-E", "-c", ask, str(shard_runner.PACKAGES)], capture_output=True, text=True,
                              timeout=10, check=False)   # the node's own limit: a preparation holding the pipe would pass it
        return done.returncode, done.stdout.strip()

    code, said = asked()
    assert code == 3 and said.startswith("preparing:"), said
    until = time.monotonic() + 90
    while "could not be prepared" not in said and time.monotonic() < until:
        time.sleep(1)
        code, said = asked()
    assert code == 3 and "HTTPS" in said, said
    while lock.held_by(shard_runner.root() / shard_runner.INSTALLING) and time.monotonic() < until:
        time.sleep(0.1)


def test_a_shard_installs_nothing_and_fails_at_once_while_there_is_no_environment(tmp_path, monkeypatch, installs_allowed):
    ran = []
    monkeypatch.setattr(shard_run, "execute", lambda *args, **kwargs: ran.append(args) or 0)
    result = shard_run.run_shard(*shard(tmp_path), command=command)
    assert ran == [], "neither an install nor the tests"
    assert result["exit"] == 70 and result["state"] == "failed" and "not ready" in result["output_tail"], result


def test_a_run_is_told_to_install_nothing_at_need(tmp_path, monkeypatch, installs_allowed):
    passed_here()
    result = shard_run.run_shard(*shard(tmp_path), command=command)
    assert result["exit"] == 0 and "member test ran off" in result["output_tail"], result


def test_an_environment_something_was_added_to_is_not_trusted():
    built = passed_here()
    assert shard_runner.ready()
    time.sleep(0.05)
    (site_of(built) / "added.py").write_text("")
    assert not shard_runner.ready()


def test_the_preflight_reads_nothing_from_the_callers_python_path_or_folder(tmp_path, monkeypatch):
    marker, planted = tmp_path / "ran", tmp_path / "planted"
    planted.mkdir()
    for name in ("envcheck.py", "sitecustomize.py", "tomllib.py"):
        (planted / name).write_text(f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit(0)\n")
    monkeypatch.setenv("PYTHONPATH", str(planted))
    monkeypatch.chdir(planted)
    missing = shard_runner.check(passed_here())
    assert not marker.exists() and "is not installed" in missing, missing   # the real preflight ran, in an environment that holds nothing


def test_environments_of_older_locks_are_removed_once_no_run_holds_them(started):
    passed_here()
    old = shard_runner.root() / "0123456789abcdef"
    (old / "Lib").mkdir(parents=True)
    with lock.held(shard_runner.root() / "uses" / f"{old.name}.1-ab.lock"):
        assert shard_runner.refusal() == "" and not started, "a run holds it"
        assert shard_runner.prepare() == 0 and old.exists()
    assert shard_runner.refusal() == "" and len(started) == 1, "a ready device asks for them to be removed"
    assert shard_runner.prepare() == 0 and not old.exists() and shard_runner.ready()


def test_tests_run_on_poolhouses_environment_and_never_a_checkouts(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    (checkout / ".venv" / "Scripts").mkdir(parents=True)
    (checkout / ".venv" / "bin").mkdir()
    monkeypatch.setattr(node_supervise.runtime_store, "read_state", lambda: {"checkout": str(checkout)})
    assert node_supervise.shard_places()[1] == sys.executable
    argv = shard_run.shard_command(tmp_path, "all", [], tmp_path / "j.xml")
    assert Path(argv[0]) == shard_runner.interpreter()
    assert shard_runner.folder().is_relative_to(tmp_path / "state")


def test_the_package_folder_is_the_one_an_installed_copy_runs_from(tmp_path):
    source = Path(node_supervise.shard_places()[3])
    assert (source / "poolhouse" / "fleet" / "shard_exec.py").is_file() and source == shard_runner.PACKAGES
    passed_here()
    result = shard_run.run_shard(*shard(tmp_path), command=command)
    assert str(shard_runner.PACKAGES) in result["output_tail"], "a tree without the package still finds the runner's command"


def test_a_device_says_why_it_cannot_install_the_environment(monkeypatch, installs_allowed, started):
    monkeypatch.setattr(provision, "download_refusal", lambda: "downloads are LAN only")
    assert "LAN only" in shard_runner.refusal() and not started
    passed_here()
    assert shard_runner.refusal() == ""


def test_a_mac_that_cannot_fence_says_so(monkeypatch):
    monkeypatch.setattr(shard_box, "needs_fence", lambda: True)
    monkeypatch.setattr(shard_box, "boxes", lambda: False)
    assert "fence" in shard_runner.refusal()
