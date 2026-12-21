"""The device daemon's command."""

import sys

from poolhouse import backlog_keep, runtime, strays
from poolhouse.api import pool
from poolhouse.board import model_uploads, service_binding
from poolhouse.cli import phone_actions
from poolhouse.fleet import daemon
from poolhouse.isolation import member_box
from poolhouse.schedule import keeper


def main(argv: list[str] | None = None) -> int:
    runtime.forward("poolhouse.cli.daemon", list(sys.argv[1:] if argv is None else argv))
    return daemon.run(argv, handed=daemon.DaemonOptions(pool_actions=pool, announcer=model_uploads.board_notice,
                                                        compute_service=service_binding.Keeper, member_box=member_box, phone_actions=phone_actions,
                                                        keepers=(backlog_keep.keep, keeper.keep, strays.keep)))


if __name__ == "__main__":
    raise SystemExit(main())
