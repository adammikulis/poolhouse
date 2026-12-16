"""scripts/pool-check: the parts that need no second machine run in every tier; the pool itself runs only when asked (POOLHOUSE_POOL_CHECK).

``POOLHOUSE_POOL_CHECK=native`` starts real node processes on this machine and runs a few steps; ``=docker`` runs steps with Linux containers
too (Docker Desktop, or any Docker). Neither is in a default tier: they are slow, and the second needs Docker.
"""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from pool_check import dock, rig
from pool_check.device import WslDevice, wsl_argv
from pool_check.driver_host import Driver
from pool_check.report import Report, Skip
from pool_check.world import eventually

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "pool-check"
MODE = os.environ.get("POOLHOUSE_POOL_CHECK", "")
pytest_plugins = ("node_kit",)  # the node_binary fixture the slow tests use


def run_script(*argv: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *argv], capture_output=True, text=True, timeout=timeout, check=False)


def test_pool_check_uses_temporary_state_even_when_roots_are_inherited(tmp_path, monkeypatch):
    seen = {}
    account = tmp_path / "account"
    monkeypatch.setenv("POOLHOUSE_HOME", str(account))
    monkeypatch.setenv("POOLHOUSE_CACHE", str(account / "cache"))
    monkeypatch.setenv("POOLHOUSE_JOBS_HOME", str(account / "jobs"))
    monkeypatch.setenv("POOLHOUSE_TRAIN_HOME", str(account / "train"))

    def check():
        seen.update(os.environ)
        return 0

    monkeypatch.setattr(rig, "main", check)
    original = dict(os.environ)
    with patch.dict(os.environ, clear=True), pytest.raises(SystemExit) as result:
        os.environ.update(original)
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert dict(os.environ) == original
    assert result.value.code == 0
    scratch = Path(seen["POOLHOUSE_HOME"])
    assert scratch != account and Path(seen["POOLHOUSE_CACHE"]).is_relative_to(scratch)
    assert "POOLHOUSE_JOBS_HOME" not in seen
    assert "POOLHOUSE_TRAIN_HOME" not in seen
    assert not scratch.exists() and not account.exists()


def test_a_step_that_fails_is_reported_with_its_own_output_and_one_that_cannot_run_says_why():
    lines: list[str] = []
    report = Report(emit=lines.append)

    def broken():
        raise AssertionError("linux2 never listed the entry: ['a', 'b']")

    def impossible():
        raise Skip("needs three devices")
    report.step("holds", lambda: "a note")
    report.step("breaks", broken)
    report.step("cannot", impossible)
    assert [r.ok for r in report.results] == [True, False, True]
    assert lines[0].startswith("PASS  holds") and "a note" in lines[0]
    assert lines[1].startswith("FAIL  breaks") and "linux2 never listed the entry: ['a', 'b']" in lines[1]
    assert lines[2].startswith("SKIP  cannot") and "needs three devices" in lines[2]
    assert report.summary() == "1 of 2 steps passed, 1 skipped; FAILED: breaks"


def test_an_unexpected_exception_is_a_failure_with_its_frames_not_a_crash_of_the_rig():
    report = Report(emit=lambda line: None)

    def explode():
        {}["missing"]

    result = report.step("explodes", explode)
    assert not result.ok and "KeyError" in result.detail and "explode" in result.detail


def test_eventually_names_what_it_waited_for_and_the_last_thing_it_saw():
    seen = iter(["not yet", "still not"])

    def check():
        raise AssertionError(next(seen, "still not"))
    with pytest.raises(AssertionError, match=r"still waiting for the entry to arrive; last saw: AssertionError: still not"):
        eventually(check, 0.6, "the entry to arrive", every=0.1)
    assert eventually(lambda: "now", 1, "anything") == "now"


def test_the_updater_rig_waits_for_the_node_to_know_the_pool_builds(tmp_path):
    from pool_check import updater
    ahead = {"build": {"build_seq": 5}, "members": [{"status": "active", "build_seq": 9}]}
    alone = {"build": {"build_seq": 5}, "members": []}
    replies = iter([ConnectionError("the node closed the connection"), alone, FileNotFoundError("no socket"), alone, ahead])

    def ask(_state, method):
        assert method == "pool_status"
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply
    assert updater.wait_for_pool_builds(tmp_path, seconds=10, ask=ask) == ahead
    with pytest.raises(RuntimeError, match="the node knows of no member on a newer build"):
        updater.wait_for_pool_builds(tmp_path, seconds=0.5, ask=lambda _s, _m: alone)


def test_the_removal_failure_says_who_holds_the_entry_and_reads_the_fields_the_node_reports():
    from pool_check import steps_members

    class Member:
        def __init__(self, name: str, row: dict, held: bool) -> None:
            self.name, self.row, self.held = name, row, held

        def members(self) -> list[dict]:
            return [self.row]

        def bodies(self) -> list[str]:
            return ["written after removal"] if self.held else []

    class Victim:
        name, fingerprint = "linux2", "f" * 64

    row = {"fingerprint": "f" * 64, "status": "revoked", "addr": "127.0.0.1:5", "connected": True, "reach": "none", "last_seen_ms": 111, "last_sync_ms": 222, "last_error": "an error"}
    victim = Victim()
    text = steps_members._what_each_knows([Member("linux", row, True), Member("linux1", {**row, "addr": None}, False)], victim, {"linux recorded it": 0.4})
    assert "held by ['linux']" in text
    assert all(str(row[key]) in text for key in ("status", "addr", "last_seen_ms", "last_sync_ms", "last_error"))
    assert "'linux recorded it': 0.4" in text


def test_a_command_in_wsl_carries_its_environment_because_wsl_passes_none():
    argv = wsl_argv("Ubuntu-24.04", "/root/poolhouse", ["python", "x.py"], {"POOLHOUSE_HOME": "/tmp/pcw", "A": "b"})
    assert argv == ["wsl.exe", "-d", "Ubuntu-24.04", "--cd", "/root/poolhouse", "--", "env", "-i", "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME=/nonexistent", "POOLHOUSE_HOME=/tmp/pcw", "A=b", "python", "x.py"]


def test_every_command_of_a_driven_device_is_a_child_of_one_process_so_a_token_can_spend_its_grants_in_all_of_them():
    driver = Driver([sys.executable, str(Path(rig.__file__).with_name("driver.py"))])
    try:
        parent = "import os; print(os.getppid(), os.environ.get('RIG_MARK', ''))"
        first = driver.run([sys.executable, "-c", parent], {"RIG_MARK": "one"}, 30)
        second = driver.run([sys.executable, "-c", parent], {}, 30)
        assert first.stdout.split() == [str(driver.proc.pid), "one"], "a command is not a child of the driver, or lost its environment"
        assert second.stdout.split() == [str(driver.proc.pid)], "the second command is not a child of the same driver, or kept the first's environment"
        slow = driver.run([sys.executable, "-c", "import time; time.sleep(30)"], {}, 1)
        assert slow.returncode == -1 and "no answer in 1" in slow.stderr
        missing = driver.run(["/no/such/program"], {}, 5)
        assert missing.returncode == 127 and "FileNotFoundError" in missing.stderr
        assert driver.run([sys.executable, "-c", "print('still answering')"], {}, 30).stdout.strip() == "still answering"
    finally:
        driver.close()
    assert driver.proc.poll() is not None, "the driver outlived its input"


def test_a_driver_that_ends_says_what_it_wrote(tmp_path):
    broken = tmp_path / "broken.py"
    broken.write_text("import sys; print('{\"ready\": true}', flush=True); sys.stderr.write('it fell over'); sys.exit(3)")
    driver = Driver([sys.executable, str(broken)])
    try:
        with pytest.raises(RuntimeError, match="it fell over"):
            driver.run(["true"], {}, 5)
    finally:
        driver.close()


def test_the_device_behind_nat_cannot_be_dialed_by_anything():
    from pool_check.device import Undialable
    nat = WslDevice(name="wsl9", port=1)
    with pytest.raises(Undialable, match="behind NAT"):
        nat.reach(nat)


def test_the_image_holds_what_a_device_needs_and_nothing_of_the_owners():
    names = dock.tracked_files()
    assert "src/poolhouse/node_join.py" in names and "app/poolhouse-node/src/net.rs" in names and "scripts/testkit/on_device.py" in names
    assert not any(name.startswith(("tests/", "docs/", ".claude/", ".git")) for name in names), "the image carries only the packaging and the node; the rig's own files travel separately"
    assert dock.context_hash(names) == dock.context_hash(list(names)), "the tag is a function of the contents"


def test_the_image_copies_every_member_of_the_cargo_workspace():
    import tomllib

    members = tomllib.loads((dock.ROOT / "app" / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["members"]
    missing = [m for m in members if not any(k == f"app/{m}/" or k.startswith(f"app/{m}/") for k in dock.KEEP)]
    assert not missing, f"the pool check's image lacks workspace members, so cargo cannot load the workspace: {missing}"


def test_the_steps_are_named_once_and_each_says_what_it_proves():
    names = [name for name, _ in rig.STEPS]
    assert len(names) == len(set(names))
    assert all((step.__doc__ or "").strip() for _, step in rig.STEPS), "a step with no docstring says nothing in --list"


def test_the_script_lists_its_steps_and_refuses_a_pool_of_one():
    listed = run_script("--list")
    assert listed.returncode == 0 and "join-secure" in listed.stdout and "partition-heal" in listed.stdout
    refused = run_script("--devices", "1", "--platform", "native")
    assert refused.returncode == 2 and "at least 2 devices" in refused.stderr
    unknown = run_script("--platform", "native", "--only", "no-such-step")
    assert unknown.returncode == 2 and "no such step" in unknown.stderr


@pytest.mark.slow
@pytest.mark.skipif(MODE not in ("native", "docker"), reason="set POOLHOUSE_POOL_CHECK=native (or docker) to start real nodes")
def test_three_native_devices_join_converge_and_refuse_a_removed_member(node_binary):
    done = run_script("--platform", "native", "--devices", "3", "--binary", str(node_binary), "--only", "join-secure", "--only", "entries-converge", "--only", "member-removal", timeout=900)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASS  member-removal" in done.stdout


@pytest.mark.slow
@pytest.mark.skipif(MODE not in ("native", "docker"), reason="set POOLHOUSE_POOL_CHECK=native (or docker) to start real nodes")
def test_the_rig_plays_the_person_so_a_session_with_no_grant_is_refused_and_a_removed_key_stops_what_it_signed(node_binary):
    done = run_script("--platform", "native", "--devices", "3", "--binary", str(node_binary), "--only", "grants-gate", "--only", "grants-key-removed", timeout=900)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PASS  grants-gate" in done.stdout and ("PASS  grants-key-removed" in done.stdout or sys.platform == "win32")


@pytest.mark.slow
@pytest.mark.skipif(MODE != "docker", reason="set POOLHOUSE_POOL_CHECK=docker to start Linux containers")
def test_a_linux_container_joins_and_a_device_behind_nat_runs_tests(node_binary):
    done = run_script("--devices", "2", "--wsl", "--binary", str(node_binary), "--only", "join-secure", "--only", "nat-tests", timeout=1800)
    assert done.returncode == 0, done.stdout + done.stderr


def test_wsl_hosted_runs_keep_distinct_state_when_one_is_wiped(tmp_path, monkeypatch):
    import os
    import stat
    import subprocess
    import sys
    from pathlib import Path

    from pool_check import device
    from pool_check.device import WslHostedDevice

    monkeypatch.setattr(device, "WSL_TEST_PARENT", str(tmp_path))

    def local_driver(self, argv, env, timeout, check):
        if len(argv) > 1 and argv[1].endswith("/tests/pool_check/wsl_clean.py"):
            from pool_check import wsl_clean
            monkeypatch.setattr(wsl_clean, "mount_id", lambda fd: 1)
            try:
                wsl_clean.clean(argv[3], argv[4])
                return subprocess.CompletedProcess(argv, 0, "", "")
            except (OSError, RuntimeError) as error:
                if check:
                    raise subprocess.CalledProcessError(1, argv) from error
                return subprocess.CompletedProcess(argv, 1, "", str(error))
        if argv and argv[0].endswith("/.venv/bin/python"):
            argv = [sys.executable, *argv[1:]]
        return subprocess.run(argv, env={"PATH": os.defpath, **env}, capture_output=True, text=True, timeout=timeout, check=check)

    monkeypatch.setattr(WslHostedDevice, "driven", local_driver)
    monkeypatch.setattr(WslHostedDevice, "stop_node", lambda self: True)
    first = WslHostedDevice(name="first", port=1)
    second = WslHostedDevice(name="second", port=2)
    assert first.home == second.home == ""
    first._ensure_home()
    second._ensure_home()
    assert first.home != second.home
    assert stat.S_IMODE(Path(first.home).stat().st_mode) == 0o700
    Path(first.home, "only-first").write_text("first")
    Path(second.home, "only-second").write_text("second")
    monkeypatch.setattr(WslHostedDevice, "stop_node", lambda self: False)
    import pytest
    with pytest.raises(RuntimeError, match="did not stop"):
        first.wipe_state()
    assert Path(first.home, "only-first").read_text() == "first"
    monkeypatch.setattr(WslHostedDevice, "stop_node", lambda self: True)
    first.wipe_state()
    assert not Path(first.home, "only-first").exists()
    assert Path(second.home, "only-second").read_text() == "second"
    moved = Path(first.home + "-moved")
    Path(first.home).rename(moved)
    Path(first.home).mkdir()
    Path(first.home, "unowned").write_text("preserve")
    with pytest.raises(subprocess.CalledProcessError):
        first.wipe_state()
    assert Path(first.home, "unowned").read_text() == "preserve"


def test_wsl_driver_does_not_inherit_distribution_environment():
    from pool_check.device import WslHostedDevice
    driver = WslHostedDevice.__new__(WslHostedDevice)
    driver.distro, driver.checkout, driver.home = "Ubuntu", "/root/poolhouse", "/tmp/private"
    argv = driver.driver_argv()
    assert argv[argv.index("env") + 1] == "-i"


def test_wsl_clean_refuses_nested_mount(tmp_path, monkeypatch):
    import os

    import pytest
    from pool_check import wsl_clean

    root = tmp_path / "root"
    root.mkdir()
    mounted = root / "mount"
    mounted.mkdir()
    (mounted / "unowned").write_text("preserve")
    info = root.stat()
    monkeypatch.setattr(wsl_clean, "mount_id", lambda fd: 2 if os.fstat(fd).st_ino == mounted.stat().st_ino else 1)
    with pytest.raises(RuntimeError, match="contains a mount"):
        wsl_clean.clean(str(root), f"{info.st_dev}:{info.st_ino}")
    assert (mounted / "unowned").read_text() == "preserve"


def test_wsl_stop_keeps_directory_handle_when_path_changes(tmp_path, monkeypatch):
    import os

    from pool_check import wsl_clean

    root = tmp_path / "owned"
    root.mkdir()
    (root / "node").mkdir()
    (root / "node" / "marker").write_text("owned")
    info = root.stat()

    def pinned_stop(state):
        fd = int(state.name)
        root.rename(tmp_path / "moved")
        root.mkdir()
        (root / "node").mkdir()
        (root / "node" / "marker").write_text("unrelated")
        marker = os.open("marker", os.O_RDONLY, dir_fd=fd)
        try:
            assert os.read(marker, 20) == b"owned"
        finally:
            os.close(marker)
        return True

    monkeypatch.setattr(wsl_clean, "mount_id", lambda fd: 1)
    monkeypatch.setattr(wsl_clean, "stop_node", pinned_stop)
    monkeypatch.setattr(wsl_clean, "node_health", lambda _state: None)
    monkeypatch.setattr(wsl_clean, "supervised", lambda _state: False)
    assert wsl_clean.node_action(str(root), f"{info.st_dev}:{info.st_ino}", "stop", [])
    assert (root / "node" / "marker").read_text() == "unrelated"


def test_wsl_stop_rejects_symlinked_node(tmp_path, monkeypatch):
    import pytest
    from pool_check import wsl_clean

    root = tmp_path / "owned"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()
    (root / "node").symlink_to(other, target_is_directory=True)
    info = root.stat()
    monkeypatch.setattr(wsl_clean, "stop_node", lambda _state: pytest.fail("stopped another node"))
    with pytest.raises(OSError):
        wsl_clean.node_action(str(root), f"{info.st_dev}:{info.st_ino}", "stop", [])


def test_wsl_cleanup_rejects_symlinked_node_and_preserves_other_tree(tmp_path):
    import pytest
    from pool_check import wsl_clean

    root = tmp_path / "owned"
    other = tmp_path / "other"
    root.mkdir()
    other.mkdir()
    (other / "device.json").write_text("preserve")
    (root / "node").symlink_to(other, target_is_directory=True)
    info = root.stat()
    identity = f"{info.st_dev}:{info.st_ino}"
    with pytest.raises(OSError):
        wsl_clean.node_action(str(root), identity, "files", ["*.json"])
    with pytest.raises(OSError):
        wsl_clean.node_action(str(root), identity, "tree", ["device.json"])
    assert (other / "device.json").read_text() == "preserve"


def test_wsl_stop_preserves_missing_started_node_as_unconfirmed(tmp_path):
    import pytest
    from pool_check import wsl_clean

    root = tmp_path / "owned"
    root.mkdir()
    info = root.stat()
    identity = f"{info.st_dev}:{info.st_ino}"
    assert wsl_clean.node_action(str(root), identity, "stop", ["absent"])
    with pytest.raises(RuntimeError, match="stop is unconfirmed"):
        wsl_clean.node_action(str(root), identity, "stop", ["expected"])


def test_wsl_stop_refuses_live_supervisor(tmp_path, monkeypatch):
    from pool_check import wsl_clean

    root = tmp_path / "owned"
    (root / "node").mkdir(parents=True)
    info = root.stat()
    monkeypatch.setattr(wsl_clean, "mount_id", lambda fd: 1)
    monkeypatch.setattr(wsl_clean, "stop_node", lambda _state: True)
    monkeypatch.setattr(wsl_clean, "node_health", lambda _state: None)
    monkeypatch.setattr(wsl_clean, "supervised", lambda _state: True)
    assert not wsl_clean.node_action(str(root), f"{info.st_dev}:{info.st_ino}", "stop", ["expected"])


def test_wsl_start_waits_for_stop_to_finish(monkeypatch):
    import subprocess
    import threading

    from pool_check.device import WslHostedDevice

    device = WslHostedDevice(name="wsl", port=1)
    device.home, device._home_identity = "/tmp/owned", "1:2"
    device.state_text = "/tmp/owned/node"
    entered = threading.Event()
    release = threading.Event()
    started = threading.Event()

    def run(_argv, **_kwargs):
        entered.set()
        assert release.wait(5)
        return subprocess.CompletedProcess([], 0, "1\n", "")

    def wire(*_argv, **_kwargs):
        started.set()
        return {"result": {}}

    monkeypatch.setattr(device, "run", run)
    monkeypatch.setattr(device, "wire", wire)
    stopper = threading.Thread(target=device.stop_node)
    starter = threading.Thread(target=device.start_node)
    stopper.start()
    assert entered.wait(5)
    starter.start()
    assert not started.wait(.1)
    release.set()
    stopper.join(5)
    starter.join(5)
    assert not stopper.is_alive() and not starter.is_alive()
    assert started.is_set() and device._node_may_exist


def test_wsl_stop_does_not_claim_exit_of_live_unresponsive_node(tmp_path, monkeypatch):
    import subprocess

    from pool_check import wsl_clean

    root = tmp_path / "owned"
    (root / "node").mkdir(parents=True)
    info = root.stat()
    process = subprocess.Popen(["/bin/sleep", "30"])
    try:
        monkeypatch.setattr(wsl_clean, "mount_id", lambda fd: 1)
        monkeypatch.setattr(wsl_clean, "stop_node", lambda _state: True)
        monkeypatch.setattr(wsl_clean, "node_health", lambda _state: None)
        monkeypatch.setattr(wsl_clean, "supervised", lambda _state: False)
        assert process.poll() is None
        assert not wsl_clean.node_action(str(root), f"{info.st_dev}:{info.st_ino}", "stop", ["expected"])
    finally:
        process.kill()
        process.wait()
