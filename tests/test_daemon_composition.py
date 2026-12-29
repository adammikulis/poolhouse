"""The device daemon's command hands its arguments to the daemon."""

import io

import pytest

from poolhouse import backlog_keep, phone_approvals, strays
from poolhouse.api import pool
from poolhouse.board import model_uploads, service_binding
from poolhouse.cli import daemon as composition
from poolhouse.fleet import autostart, launch, runtime_paths
from poolhouse.fleet.settings import Settings
from poolhouse.isolation import member_box
from poolhouse.schedule import keeper
from tests.kit.ports import free_port


def test_daemon_entrypoint_runs_the_daemon_with_its_arguments(monkeypatch):
    received = []

    def start(argv, **services):
        received.append((argv, services))
        return 7

    monkeypatch.setattr(composition.daemon, "run", start)
    assert composition.main(["--no-web"]) == 7
    [(argv, services)] = received
    handed = services["handed"]
    assert argv == ["--no-web"]
    assert (handed.pool_actions, handed.announcer, handed.compute_service, handed.member_box, handed.keepers) == (
        pool, model_uploads.board_notice, service_binding.Keeper, member_box, (backlog_keep.keep, keeper.keep, strays.keep, pool.keep_tailscale))


def test_the_launcher_started_on_its_own_hands_its_daemon_what_the_daemon_command_hands_it(monkeypatch, tmp_path):
    """``python -m poolhouse.fleet.launch`` is what the Windows login task runs."""
    received = []
    monkeypatch.setattr(composition.daemon, "run", lambda _argv, *, handed: received.append(handed) or 0)
    monkeypatch.setattr(launch.runtime, "forward", lambda *_args: None)
    monkeypatch.setattr(launch, "_open_when_ready", lambda *_args: None)
    monkeypatch.setattr(launch.windows_firewall, "check", lambda: True)
    assert launch.main(["--no-browser", "--port", str(free_port()), "--root", str(tmp_path)]) == 0
    [handed] = received
    assert handed.pool_actions is pool
    assert handed.keepers == (backlog_keep.keep, keeper.keep, strays.keep, pool.keep_tailscale)


def test_autostart_uses_composed_daemon(monkeypatch):
    monkeypatch.setattr(autostart.shutil, 'which', lambda name: None)
    assert autostart._executable()[-1] == "poolhouse.cli.daemon"


def test_the_phone_app_gets_a_daemon_that_answers_the_phone_alone_and_holds_the_key_it_was_handed(tmp_path, monkeypatch):
    keyring = pytest.importorskip("keyring")
    received = []
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path))
    monkeypatch.setattr(composition.daemon, "run", lambda argv, **services: received.append((argv, services["handed"])) or 0)
    monkeypatch.setattr(composition.sys, "stdin", io.StringIO("07" * 32 + "\n"))
    monkeypatch.setattr(composition.sys, "platform", "android")
    held = keyring.get_keyring()
    try:
        assert composition.main(["--android-app", "--name", "Pixel"]) == 0
        ring = keyring.get_keyring()
        assert ring.get_password("poolhouse", "master/1:app") == "v1:BwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwc="
    finally:
        keyring.set_keyring(held)
    [(argv, handed)] = received
    assert argv[:2] == ["--name", "Pixel"] and argv[2:4] == ["--host", "127.0.0.1"] and argv[4] == "--port" and int(argv[5]) > 0
    assert (handed.pool_actions, handed.announcer, handed.member_box, handed.keepers) == (pool, None, None, (pool.keep_tailscale, phone_approvals.keep))
    assert handed.compute_service is service_binding.Keeper and handed.asks_only, "no other device answers an unbound phone"
    assert handed.signed_only, "every app on the phone reaches its port"
    settings = Settings.load(runtime_paths.default_root() / "settings.json")
    assert (settings.setup_done, settings.auto_update, settings.autodownload_models) == (True, False, False)
