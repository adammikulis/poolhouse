"""Run an agent shell command with an owned process handle.

``python -m ... [ENV.json] SECONDS SHELL COMMAND``: the command's output goes on as it is printed. No length of time ends a command that is
printing or working: it is ended only when for SECONDS it has printed no byte and its processes (and what they started) have used no processor
time, and it then says how long it ran and what it did before it went quiet. That is exit status 124. What the command writes to its standard output
and its standard error is one stream, in the order it was written (the harness shows both as one).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import IO

from poolhouse import log, owned_process, process_work

QUIET_STATUS = 124
DRAIN_S = 1.0
"""Seconds a command's output is still waited for after its shell ended: what a program that outlives the shell holds open is not."""


def ended_text(seconds: float, ran: float, quiet: float, printed: float | None) -> str:
    """What the model is told of a command ended for silence: its limit, how long it ran, how long it was quiet and what it did before."""
    before = f"it printed output until {printed:.0f}s into the run" if printed is not None else "it printed nothing"
    return (f"poolhouse: the command was ended after {ran:.0f}s: for the last {quiet:.0f}s it printed no output and used no processor time, which "
            f"is more than its limit of {seconds:g}s of silence ({before}). A command that prints or works is never ended for its length; for one "
            "that waits on purpose, give a longer `timeout` in milliseconds.")


class _Pipe(threading.Thread):
    """Passes what the command's one pipe holds to ours as it comes (a thread, not a selector: Windows selects on sockets only)."""

    def __init__(self, source: IO[bytes], sink: IO[bytes], silence: process_work.Silence) -> None:
        super().__init__(daemon=True)
        self.source, self.sink, self.silence = source, sink, silence

    def run(self) -> None:
        try:
            while block := self.source.read1(65536):
                self.silence.heard()
                self.sink.write(block)
                self.sink.flush()
        except (OSError, ValueError):   # our own end closed, or the command's was taken away
            return


def run(argv: list[str] | None = None) -> int:
    *given, seconds, shell, command = sys.argv[1:] if argv is None else argv
    seconds = float(seconds)
    environment = None
    if given:
        with Path(given[0]).open(encoding="utf-8") as held:
            environment = json.load(held)
    loose = ["-o", "NO_EQUALS", "-o", "NO_NOMATCH"] if Path(shell).name == "zsh" else []
    command_flag = "/c" if os.name == "nt" else "-c"
    owner = owned_process.start([shell, *loose, command_flag, command], env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)   # one pipe: the order of what the command writes to either is kept

    def stopped(number, _frame):
        owner.cancel()
        raise SystemExit(128 + number)

    for number in (signal.SIGTERM, signal.SIGINT, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):
        signal.signal(number, stopped)
    silence = process_work.Silence(owner.pid, seconds)
    pipe = _Pipe(owner.process.stdout, sys.stdout.buffer, silence)
    pipe.start()
    try:
        while owner.poll() is None:
            if silence.over():
                quiet, ran = silence.quiet(), time.monotonic() - silence.began
                owner.cancel()
                pipe.join(DRAIN_S)
                log.say(ended_text(seconds, ran, quiet, silence.printed), flush=True)
                return QUIET_STATUS
            time.sleep(.05)
        pipe.join(DRAIN_S)
        status = owner.wait()
        return status if status >= 0 else 128 - status
    except BrokenPipeError:
        return 141
    finally:
        owner.cancel()


if __name__ == "__main__":
    raise SystemExit(run())
