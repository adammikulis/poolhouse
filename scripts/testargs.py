"""Shared tier runner arguments and pytest remainder."""
from __future__ import annotations

import argparse

FOREGROUND = ("quick", "fast", "full", "slow", "all", "gate")
JOB_COMMANDS = ("submit", "status", "wait", "result", "cancel", "subscribe", "_job")


def argument_parser(base: str, description: str = __doc__) -> argparse.ArgumentParser:
    """The tier runner's options."""
    parser = argparse.ArgumentParser(description=description,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tier", choices=[*FOREGROUND, "heavy", "record", "ratchet", *JOB_COMMANDS])
    parser.add_argument("--update", action="store_true", help="ratchet: record a lower time")
    parser.add_argument("--allow-increase", action="store_true",
                        help="ratchet --update: record a higher time (refused for an agent)")
    parser.add_argument("--over", type=float, default=12.0, help="heavy: seconds per module")
    parser.add_argument("-n", "--workers", type=int, default=0,
                        help="xdist worker ceiling (default: 0 = automatic pool up to what the broker grants); -n 1 runs sequentially")
    parser.add_argument("--background", action="store_true",
                        help="admit this run as background: interactive runs go first and it runs at lower CPU priority")
    parser.add_argument("--no-reuse", action="store_true",
                        help="execute every named test file again, stored pass or not; only for watching a mutated test fail")
    parser.add_argument("--timeout", type=float, default=3600.0, help="wait: seconds to wait")
    parser.add_argument("--task", default="", help="submit/tier runs: the task whose watchers hear how the job ends; subscribe: the task to follow")
    parser.add_argument("--base", default=base, help="branch quick diffs against")
    parser.add_argument("--slow", action="store_true", help="quick: include slow tests")
    parser.add_argument("--full", action="store_true", help="gate: run every check even when the diff reaches none")
    parser.add_argument("--explain", action="store_true", help="quick: say what selected what")
    parser.add_argument("--on", default="", help="run the tier on this pool device (a name or fingerprint), or `all` of them")
    parser.add_argument("--split", action="store_true", help="--on: divide the test files between this machine and the devices")
    parser.add_argument("--artifact-output", action="store_true", help="macOS with --confine: keep test output in private inert artifacts")
    parser.add_argument("--confine", action="store_true", help="macOS: run pytest under the Seatbelt confinement kernel")
    return parser



def pytest_arguments(argv: list[str]) -> list[str]:
    """The pytest arguments after the runner consumes its own options."""
    return argument_parser("").parse_known_args(argv)[1]
