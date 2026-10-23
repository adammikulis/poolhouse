"""Hostile arguments at the system-tool boundaries; no model runs here."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from poolhouse import app_bundle, runtime_identity
from poolhouse.fleet import shard_host, windows_firewall

HOSTILE = "name with spaces;$(touch injected)`touch injected`'\"\nnext"


@pytest.fixture
def recorder(tmp_path):
    executable = tmp_path / HOSTILE
    executable.write_text(f"#!{sys.executable}\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n")
    executable.chmod(0o700)
    return executable


@pytest.mark.parametrize(("target", "deadline"), [(app_bundle.tool, app_bundle.TOOL_TIMEOUT),
                                                    (runtime_identity._tool, runtime_identity.TOOL_TIMEOUT)])
@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable transport")
def test_bundle_tools_keep_hostile_executable_and_arguments_literal(target, deadline, recorder, monkeypatch, tmp_path):
    run = subprocess.run
    calls = []

    def observed(argv, **options):
        calls.append((argv, options))
        return run(argv, **options)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(subprocess, "run", observed)
    result = target([str(recorder), HOSTILE])
    assert calls[0][0] == [str(recorder), HOSTILE]
    assert not calls[0][1].get("shell")
    assert calls[0][1]["timeout"] == deadline
    if result is not None:
        assert json.loads(result.stdout) == [HOSTILE]
    assert not (tmp_path / "injected").exists()


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable transport")
def test_shard_probe_keeps_hostile_interpreter_literal_and_refuses_its_nonversion(recorder, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shard_host, "_known", {})
    assert shard_host.probe(str(recorder)) == json.dumps(["-c", shard_host.PROBE])
    monkeypatch.setenv(shard_host.PYTHON_ENV, str(recorder))
    assert shard_host.resolve()[0] == ""
    assert not (tmp_path / "injected").exists()


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable transport")
def test_powershell_keeps_its_executable_and_script_in_distinct_arguments(recorder, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(windows_firewall, "POWERSHELL", str(recorder))
    assert json.loads(windows_firewall.powershell(HOSTILE)) == [
        "-NoProfile", "-NonInteractive", "-Command", HOSTILE]
    assert not (tmp_path / "injected").exists()


@pytest.mark.parametrize("failure", [FileNotFoundError("absent"), subprocess.TimeoutExpired("tool", 1)])
@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable transport")
def test_system_tool_failures_keep_the_existing_refusal_contract(failure, monkeypatch):
    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, "run", fail)
    assert runtime_identity._tool([HOSTILE]).returncode != 0
    monkeypatch.setattr(shard_host, "_known", {})
    assert shard_host.probe(HOSTILE) == ""
    assert windows_firewall.powershell(HOSTILE) == ""
    with pytest.raises(type(failure)):
        app_bundle.tool([HOSTILE])


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable transport")
def test_runtime_probe_refuses_a_hostile_prefix_without_shell_execution(tmp_path, monkeypatch):
    prefix = tmp_path / HOSTILE
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin/python").symlink_to(sys.executable)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime_identity, "PROBE", "import json,sys; print(json.dumps([sys.prefix,sys.executable]))")
    with pytest.raises(runtime_identity.IdentityError, match="not as"):
        runtime_identity._probe(prefix, Path(sys.executable))
    assert not (tmp_path / "injected").exists()


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable transport")
def test_system_tools_reap_a_child_that_exceeds_their_deadline(tmp_path, monkeypatch):
    executable = tmp_path / "sleep tool"
    executable.write_text(f"#!{sys.executable}\nimport os,time\nfrom pathlib import Path\nPath('child-pid').write_text(str(os.getpid()))\ntime.sleep(30)\nPath('completed').touch()\n")
    executable.chmod(0o700)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_bundle, "TOOL_TIMEOUT", 2.0)
    monkeypatch.setattr(runtime_identity, "TOOL_TIMEOUT", 2.0)
    monkeypatch.setattr(shard_host, "PROBE_S", 2.0)
    monkeypatch.setattr(shard_host, "_known", {})
    monkeypatch.setattr(windows_firewall, "TIMEOUT_S", 2.0)
    monkeypatch.setattr(windows_firewall, "POWERSHELL", str(executable))
    for call in (
        lambda: app_bundle.tool([str(executable)]),
        lambda: runtime_identity._tool([str(executable)]),
        lambda: shard_host.probe(str(executable)),
        lambda: windows_firewall.powershell(HOSTILE),
    ):
        (tmp_path / "child-pid").unlink(missing_ok=True)
        (tmp_path / "completed").unlink(missing_ok=True)
        with contextlib.suppress(subprocess.TimeoutExpired):
            call()
        assert not (tmp_path / "completed").exists()
        pid = int((tmp_path / "child-pid").read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX executable transport")
def test_nonzero_system_tools_never_report_a_successful_probe(tmp_path, monkeypatch):
    executable = tmp_path / "failed tool"
    executable.write_text(f"#!{sys.executable}\nimport sys\nprint('3.13')\nsys.exit(7)\n")
    executable.chmod(0o700)
    with pytest.raises(app_bundle.AppError, match="failed"):
        app_bundle.tool([str(executable)])
    assert runtime_identity._tool([str(executable)]).returncode == 7
    monkeypatch.setattr(shard_host, "_known", {})
    assert shard_host.probe(str(executable)) == ""
