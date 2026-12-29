"""Read-only authenticated attach to an existing daemon; no model behavior."""
import argparse
import hashlib
import hmac
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from poolhouse.fleet import app_identity, launch
from poolhouse.http import Server

USERS = "*S-1-5-32-545"
"""The Windows group of every account on the computer, by its SID: another account, to the access lists."""


def let_others(path, *, write: bool = False) -> None:
    """Let another account read (or write) ``path``: the mode on POSIX, the access list on Windows, where the mode says nothing."""
    if os.name != "nt":
        path.chmod((0o777 if write else 0o755) if path.is_dir() else 0o644)
        return
    inherited = "(OI)(CI)" if path.is_dir() else ""
    subprocess.run(["icacls", str(path), "/grant", f"{USERS}:{inherited}({'M' if write else 'R'})"], check=True, capture_output=True)


@pytest.fixture
def existing(tmp_path):
    root = tmp_path / "daemon"
    root.mkdir(mode=0o700)
    key = app_identity.secret(root)
    body = {"ok": True, "name": "box", "slots": 1, "free": 1, "busy": False, "commit": "old"}
    mode = ["valid"]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            challenge = self.headers.get(app_identity.HEADER, "")
            proof = hmac.new(key, challenge.encode(), hashlib.sha256).hexdigest()
            value = dict(body, proof=proof)
            if mode[0] == "wrong":
                value["proof"] = "0" * 64
            if mode[0] == "replay":
                value["proof"] = hmac.new(key, b"previous", hashlib.sha256).hexdigest()
            if mode[0] == "malformed":
                value["slots"] = True
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def log_message(self, *args):
            pass

    server = Server(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    yield root, server.server_address[1], mode
    server.shutdown()
    server.server_close()
    worker.join()


def test_ordinary_open_preserves_authenticated_different_commit(existing, monkeypatch):
    root, port, _ = existing
    monkeypatch.setattr(launch, "state", lambda: {"commit": "new"})
    monkeypatch.setattr(launch, "_replace", lambda *args: pytest.fail("ordinary open replaced host"))
    known = argparse.Namespace(port=port, restart=False, no_browser=True)
    assert launch._settle(known, ["--root", str(root)], lambda: None) == 0


@pytest.mark.parametrize("mode", ["wrong", "replay", "malformed"])
def test_ordinary_open_refuses_untrusted_health_without_replacement(existing, monkeypatch, mode):
    root, port, modes = existing
    modes[0] = mode
    monkeypatch.setattr(launch, "state", lambda: {"commit": "new"})
    monkeypatch.setattr(launch, "_replace", lambda *args: pytest.fail("untrusted host replaced"))
    known = argparse.Namespace(port=port, restart=False, no_browser=True)
    assert launch._settle(known, ["--root", str(root)], lambda: None) == 1


@pytest.mark.parametrize("damage", ["missing", "malformed", "link", "readable"])
def test_identity_refusal_does_not_repair_or_chmod(existing, damage):
    from poolhouse.fleet import launch_health

    root, port, _ = existing
    path = root / app_identity.PROOF_KEY_FILE
    if damage == "missing":
        path.unlink()
    elif damage == "malformed":
        path.write_text("short")
    elif damage == "link":
        target = root / "other"
        path.rename(target)
        # an ordinary Windows account may make no symbolic link; a second name of the key is refused all the same
        os.link(target, path) if os.name == "nt" else path.symlink_to(target)
    else:
        let_others(path)
    before = [(p.name, p.lstat().st_mode, p.lstat().st_mtime_ns) for p in root.iterdir()]
    assert launch_health.authenticated(port, root) is None
    after = [(p.name, p.lstat().st_mode, p.lstat().st_mtime_ns) for p in root.iterdir()]
    assert before == after


def test_wrong_root_is_not_reused(existing, tmp_path):
    from poolhouse.fleet import launch_health

    _, port, _ = existing
    other = tmp_path / "different"
    other.mkdir(mode=0o700)
    app_identity.secret(other)
    assert launch_health.authenticated(port, other) is None


def test_held_unresponsive_port_is_left_alone(monkeypatch):
    monkeypatch.setattr(launch, "already_running", lambda _: None)
    monkeypatch.setattr(launch, "port_held", lambda _: True)
    monkeypatch.setattr(launch, "_held_health", lambda _: None)
    monkeypatch.setattr(launch, "_replace", lambda *args: pytest.fail("replaced unresponsive host"))
    assert launch._settle(argparse.Namespace(port=8770, restart=False), [], lambda: None) == 1


@pytest.mark.parametrize("newline", [False, True])
def test_daemon_readable_directory_private_key_is_supported(existing, newline):
    from poolhouse.fleet import launch_health

    root, port, _ = existing
    let_others(root)
    path = root / app_identity.PROOF_KEY_FILE
    if newline:
        path.write_text(path.read_text() + "\n")
    before = (root.stat().st_mode, path.stat().st_mode, path.read_bytes())
    assert launch_health.authenticated(port, root) is not None
    assert (root.stat().st_mode, path.stat().st_mode, path.read_bytes()) == before


def test_writable_daemon_directory_is_not_trusted(existing):
    from poolhouse.fleet import launch_health

    root, port, _ = existing
    let_others(root, write=True)
    before = root.stat().st_mode
    assert launch_health.authenticated(port, root) is None
    assert root.stat().st_mode == before


def test_identity_replaced_during_read_is_not_trusted(existing, monkeypatch):
    from poolhouse.fleet import launch_health

    root, _, _ = existing
    path = root / app_identity.PROOF_KEY_FILE
    read = launch_health.os.read

    def replace_after_read(fd, size):
        data = read(fd, size)
        replacement = root / "replacement"
        replacement.write_text("0" * 64)
        replacement.chmod(0o600)
        replacement.replace(path)
        return data

    monkeypatch.setattr(launch_health.os, "read", replace_after_read)
    with pytest.raises(OSError):
        launch_health._read_existing(root)


@pytest.mark.parametrize("trusted", [True, False])
def test_bundled_launcher_settles_existing_host_before_runtime_forward(existing, monkeypatch, trusted):
    root, port, modes = existing
    if not trusted:
        modes[0] = "wrong"
    monkeypatch.setattr(launch.runtime, "forward", lambda *args: pytest.fail("forwarded to older runtime before attach"))
    assert launch.main(["--port", str(port), "--root", str(root), "--no-browser"]) == (0 if trusted else 1)



def test_explicit_restart_forwards_before_local_replacement(monkeypatch):
    class Forwarded(Exception):
        pass

    def forward(*args):
        raise Forwarded

    monkeypatch.setattr(launch.runtime, "forward", forward)
    monkeypatch.setattr(launch, "_settle", lambda *args: pytest.fail("replaced before runtime admission"))
    with pytest.raises(Forwarded):
        launch.main(["--restart", "--no-browser"])
