"""Run an agent shell command with an owned process handle.

``agent_task_shell [ENV.json] SECONDS SHELL COMMAND``: the command's output goes on as it is printed. No length of time ends a command that is
printing or working: it is ended only when for SECONDS it has printed no byte and its processes (and what they started) have used no processor
time, and it then says how long it ran and what it did before it went quiet. That is exit status 124.
"""

from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path

from poolhouse import log, owned_process, process_work

QUIET_STATUS = 124
LOOK_S = 1.0
"""Seconds between two looks at the processor time the command's processes have used."""
BUSY = 0.05
"""Processor seconds, per second of waiting, that count as work: a few percent of one core, which a program that only waits does not use."""


def ended_text(seconds: float, ran: float, quiet: float, printed: float | None) -> str:
    """What the model is told of a command ended for silence: its limit, how long it ran, how long it was quiet and what it did before."""
    before = f"it printed output until {printed:.0f}s into the run" if printed is not None else "it printed nothing"
    return (f"poolhouse: the command was ended after {ran:.0f}s: for the last {quiet:.0f}s it printed no output and used no processor time, which "
            f"is more than its limit of {seconds:g}s of silence ({before}). A command that prints or works is never ended for its length; for one "
            "that waits on purpose, give a longer `timeout` in milliseconds.")


def _forward(descriptor: int, selector: selectors.BaseSelector, sinks: dict[int, int]) -> int:
    """Pass what one of the command's pipes holds to ours; the bytes passed, 0 at its end."""
    block = os.read(descriptor, 65536)
    if not block:
        selector.unregister(descriptor)
        return 0
    sink, sent = sinks[descriptor], 0
    while sent < len(block):
        sent += os.write(sink, block[sent:])
    return len(block)


def run(argv: list[str] | None = None) -> int:
    *given, seconds, shell, command = sys.argv[1:] if argv is None else argv
    seconds = float(seconds)
    environment = None
    if given:
        with Path(given[0]).open(encoding="utf-8") as held:
            environment = json.load(held)
    loose = ["-o", "NO_EQUALS", "-o", "NO_NOMATCH"] if Path(shell).name == "zsh" else []
    command_flag = "/c" if os.name == "nt" else "-c"
    owner = owned_process.start([shell, *loose, command_flag, command], env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def stopped(number, _frame):
        owner.cancel()
        raise SystemExit(128 + number)

    for number in (signal.SIGTERM, signal.SIGINT, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):
        signal.signal(number, stopped)
    sinks = {owner.process.stdout.fileno(): 1, owner.process.stderr.fileno(): 2}
    try:
        with selectors.DefaultSelector() as pipes:
            for descriptor in sinks:
                pipes.register(descriptor, selectors.EVENT_READ)
            began = active = looked = time.monotonic()
            printed: float | None = None
            used = process_work.worked(owner.pid)
            while True:
                now = time.monotonic()
                for key, _ in pipes.select(.05):
                    if _forward(key.fd, pipes, sinks):
                        active, printed = time.monotonic(), time.monotonic() - began
                if owner.poll() is not None:
                    while any(_forward(key.fd, pipes, sinks) for key, _ in pipes.select(0)):
                        pass
                    break
                if now - looked >= LOOK_S:
                    more = process_work.worked(owner.pid)
                    if more - used >= BUSY * (now - looked):
                        active = now
                    used, looked = more, now
                if now - active >= seconds:
                    owner.cancel()
                    log.say(ended_text(seconds, now - began, now - active, printed), flush=True)
                    return QUIET_STATUS
        status = owner.wait()
        return status if status >= 0 else 128 - status
    except BrokenPipeError:
        return 141
    finally:
        owner.cancel()


if __name__ == "__main__":
    raise SystemExit(run())
