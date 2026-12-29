"""The device daemon's command."""

import socket
import sys

from poolhouse import backlog_keep, keystore, phone_approvals, runtime, strays
from poolhouse.api import pool
from poolhouse.board import model_uploads, service_binding
from poolhouse.fleet import daemon, runtime_paths
from poolhouse.fleet.settings import Settings
from poolhouse.isolation import member_box
from poolhouse.schedule import keeper

ANDROID_APP = "--android-app"
"""The Android app's word: it starts this command beside the phone's node (`app/android/phone`, `NodeService`)."""


def main(argv: list[str] | None = None, *, start_node=None) -> int:
    """Run the daemon with the pool actions and keepers. ``start_node`` is how a bundle starts the node it carries."""
    words = list(sys.argv[1:] if argv is None else argv)
    if ANDROID_APP in words:
        return _in_the_phone_app([word for word in words if word != ANDROID_APP])
    runtime.forward("poolhouse.cli.daemon", words)
    return daemon.run(argv, handed=daemon.DaemonOptions(pool_actions=pool, announcer=model_uploads.board_notice,
                                                        compute_service=service_binding.Keeper, member_box=member_box,
                                                        keepers=(backlog_keep.keep, keeper.keep, strays.keep, pool.keep_tailscale),
                                                        start_node=start_node))


def _in_the_phone_app(words: list[str]) -> int:
    """The daemon of a phone. The first line of standard input is the master key of its keystore, 64 hex digits, which the app unwrapped with
    Android Keystore. It answers this device only, on a port it chooses (the launch record names it), and every app on the phone reaches
    that port, so it answers its page only signed in. It needs no first-run questions, fetches no model and no release by itself, and takes
    no other device's job: Android gives it no box to run one in."""
    keystore.hold_app_master(bytes.fromhex(sys.stdin.readline().strip()))  # first: it refuses anywhere but on a phone
    path = runtime_paths.default_root() / "settings.json"
    settings = Settings.load(path)
    settings.setup_done, settings.auto_update, settings.autodownload_models = True, False, False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    settings.save(path)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    return daemon.run([*words, "--host", "127.0.0.1", "--port", str(port)],
                      handed=daemon.DaemonOptions(pool_actions=pool, keepers=(pool.keep_tailscale, phone_approvals.keep), signed_only=True,
                                                  compute_service=service_binding.Keeper, asks_only=True))


if __name__ == "__main__":
    raise SystemExit(main())
