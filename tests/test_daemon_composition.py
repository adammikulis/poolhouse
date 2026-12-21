"""The device daemon's command hands its arguments to the daemon."""

from poolhouse import backlog_keep, strays
from poolhouse.api import pool
from poolhouse.board import model_uploads, service_binding
from poolhouse.cli import daemon as composition, phone_actions
from poolhouse.fleet import autostart
from poolhouse.isolation import member_box
from poolhouse.schedule import keeper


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
    assert (handed.pool_actions, handed.announcer, handed.compute_service, handed.member_box, handed.phone_actions, handed.keepers) == (
        pool, model_uploads.board_notice, service_binding.Keeper, member_box, phone_actions, (backlog_keep.keep, keeper.keep, strays.keep))


def test_autostart_uses_composed_daemon(monkeypatch):
    monkeypatch.setattr(autostart.shutil, 'which', lambda name: None)
    assert autostart._executable()[-1] == "poolhouse.cli.daemon"
