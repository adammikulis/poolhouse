"""The Windows window signs into its existing WSL daemon."""

import hashlib
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from poolhouse.fleet import launch, wsl, wsl_command, wsl_window


def _transport(monkeypatch, result=None):
    calls = []
    monkeypatch.delenv("POOLHOUSE_HOME", raising=False)
    monkeypatch.delenv("POOLHOUSE_CACHE", raising=False)

    def read(*args):
        calls.append(args)
        if "python3" in args:
            return "/home/device/.poolhouse/bin/poolhouse"
        if args[-3:] == ("runtime", "status", "--json"):
            return json.dumps({"healthy": True, "selected": "a" * 40, "prefix": "/owned/runtime"})
        return result or "http://127.0.0.1:8770/ui/?launch_ticket=one-use"

    monkeypatch.setattr(wsl_command, "read", read)
    return calls


def test_windows_window_uses_the_selected_linux_runtime_and_default_root(monkeypatch):
    calls = _transport(monkeypatch)
    assert wsl_window.page_url(8770, [], {"launcher_control": "instance"}).endswith("=one-use")
    assert calls[1][-4:] == ("/home/device/.poolhouse/bin/poolhouse", "runtime", "status", "--json")
    assert calls[2][1:4] == ("/owned/runtime/bin/python", "-I", "-c")
    assert calls[2][-3:] == ("", "8770", json.dumps({"launcher_control": "instance"}))


@pytest.mark.parametrize("value", ["", "http://127.0.0.1:8771/ui/?launch_ticket=x", "http://other/ui/?launch_ticket=x",
                                   "javascript:alert(1)", "http://127.0.0.1:8770/ui/",
                                   "http://127.0.0.1:8770/ui/?launch_ticket=x&next=outside"])
def test_windows_window_refuses_any_other_url(monkeypatch, value):
    _transport(monkeypatch, value)
    if not value:
        monkeypatch.setattr(wsl_command, "read", lambda *_args: "")
    with pytest.raises(wsl.WSLError):
        wsl_window.page_url(8770, [], {})


def test_windows_window_translates_only_explicit_root(monkeypatch):
    calls = _transport(monkeypatch)
    original = wsl_command.read

    def read(*args):
        return "/mnt/c/custom" if args[0] == "wslpath" else original(*args)

    monkeypatch.setattr(wsl_command, "read", read)
    wsl_window.page_url(8770, ["--root", "C:\\custom"], {})
    assert calls[-1][-3] == "/mnt/c/custom"


def test_windows_window_reports_unavailable_wsl_without_credentials(monkeypatch):
    def unavailable(*_args):
        raise wsl.WSLError("private launch_ticket=secret")

    monkeypatch.setattr(wsl_command, "read", unavailable)
    with pytest.raises(wsl.WSLError) as got:
        wsl_window.page_url(8770, [], {})
    assert "secret" not in str(got.value)


def test_linux_ticket_requires_its_owned_daemon(monkeypatch, tmp_path):
    monkeypatch.setattr(wsl_window.runtime, "selected", lambda: None)
    with pytest.raises(wsl.WSLError):
        wsl_window.ticket(tmp_path, 8770, {})


@pytest.mark.parametrize("changed", ["commit", "runtime_prefix_digest", "launcher_control", "root", "port"])
def test_linux_ticket_refuses_wrong_runtime_instance_root_or_port(monkeypatch, tmp_path, changed):
    chosen = SimpleNamespace(python=Path(sys.executable), prefix=tmp_path, commit="a" * 40)
    running = {"commit": chosen.commit, "runtime_prefix_digest": hashlib.sha256(str(tmp_path.resolve()).encode()).hexdigest(),
               "launcher_control": "owned"}
    if changed in running:
        running[changed] = "wrong"
    monkeypatch.setattr(wsl_window.runtime, "selected", lambda: chosen)
    monkeypatch.setattr(wsl_window, "request_json", lambda *args, **kwargs: running)
    monkeypatch.setattr(wsl_window.daemon_control, "_record", lambda *_args: {"instance": "wrong" if changed == "root" else "owned"})
    monkeypatch.setattr(wsl_window.launch_secret, "read", lambda *_args: {"port": 8771 if changed == "port" else 8770})
    monkeypatch.setattr(wsl_window.launch_open, "ticket_url", lambda *_args: pytest.fail("issued a ticket to the wrong daemon"))
    with pytest.raises(wsl.WSLError):
        wsl_window.ticket(tmp_path, 8770, {"launcher_control": "owned"})


def test_stale_windows_launcher_reuses_the_selected_linux_daemon(monkeypatch):
    monkeypatch.setattr(launch, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(launch, "already_running", lambda _port: {"commit": "a" * 40})
    monkeypatch.setattr(launch.wsl_window, "selected", lambda: {"selected": "a" * 40})
    monkeypatch.setattr(launch, "state", lambda: {"commit": "old-windows-build"})
    monkeypatch.setattr(launch, "_replace", lambda *_args: pytest.fail("replaced the selected daemon with old Windows code"))
    known, rest = launch._arguments(["--no-browser"])
    assert launch._settle(known, rest, lambda: None) == 0


@pytest.mark.parametrize("port", [0, -1, 65536, True, "8770"])
def test_window_rejects_invalid_port_before_transport(monkeypatch, port):
    monkeypatch.setattr(wsl_command, "read", lambda *_args: pytest.fail("used transport for invalid port"))
    with pytest.raises(wsl.WSLError):
        wsl_window.page_url(port, [], {})


def test_installed_wsl_runtime_never_reinstalls_a_stale_windows_wheel(monkeypatch):
    monkeypatch.setattr(wsl_window, "installed", lambda: True)
    monkeypatch.setattr(wsl_window, "selected", lambda: {"prefix": "/selected"})
    monkeypatch.setattr(wsl_command, "read", lambda *_args: pytest.fail("bootstrapped over the selected runtime"))
    assert wsl.prepare() == "/selected/bin/python"


def test_failed_selected_runtime_never_falls_back_to_windows_wheel(monkeypatch):
    monkeypatch.setattr(wsl_window, "installed", lambda: True)

    def refused():
        raise wsl.WSLError("selection failed")

    monkeypatch.setattr(wsl_window, "selected", refused)
    monkeypatch.setattr(wsl_command, "read", lambda *_args: pytest.fail("bootstrapped over a failed selection"))
    with pytest.raises(wsl.WSLError, match="selection failed"):
        wsl.prepare()


def test_window_startup_failure_is_recorded_for_the_launcher(monkeypatch):
    monkeypatch.setattr(launch, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(launch, "_health", lambda _port: {"launcher_control": "owned"})

    def refused(*_args):
        raise wsl.WSLError("ticket failed")

    monkeypatch.setattr(wsl_window, "page_url", refused)
    failed = threading.Event()
    launch._open_when_ready(8770, True, threading.Event(), window=launch._Window([], failed))
    assert failed.is_set()
