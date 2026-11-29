"""Run an agent shell command with an owned process handle."""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path

from poolhouse import log, owned_process


def run(argv: list[str] | None = None) -> int:
    *given, seconds, shell, command = sys.argv[1:] if argv is None else argv
    seconds = float(seconds)
    environment = None
    if given:
        with Path(given[0]).open(encoding="utf-8") as held:
            environment = json.load(held)
    loose = ["-o", "NO_EQUALS", "-o", "NO_NOMATCH"] if Path(shell).name == "zsh" else []
    command_flag = "/c" if os.name == "nt" else "-c"
    owner = owned_process.start([shell, *loose, command_flag, command], env=environment)

    def stopped(number, _frame):
        owner.cancel()
        raise SystemExit(128 + number)

    for number in (signal.SIGTERM, signal.SIGINT, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):
        signal.signal(number, stopped)
    try:
        deadline = time.monotonic() + seconds
        while owner.poll() is None:
            if time.monotonic() >= deadline:
                owner.cancel()
                log.say(f"poolhouse: the command was ended at its timeout of {seconds:g}s", flush=True)
                return 124
            time.sleep(.02)
        status = owner.wait()
        return status if status >= 0 else 128 - status
    finally:
        owner.cancel()


if __name__ == "__main__":
    raise SystemExit(run())
