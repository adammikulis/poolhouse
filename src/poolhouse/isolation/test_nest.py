"""The `sandbox-exec` of a fenced test run (macOS): `nest.c`, compiled by the launcher for one session into a folder no run writes.

macOS cannot apply a sandbox inside a sandbox. The run's fence lets this one program start outside it, and the program applies the profile
asked for with every refusal of the fence written after it. So a test that applies Seatbelt itself runs inside the fence like every other,
and no test is run without it. A fenced run is told the program's path (`ENV`), which `sandbox.seatbelt` uses in place of the system's.
A fenced run inside a fenced run has none of its own: it uses the outer one's, whose rules are the ones that hold.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import NamedTuple

from poolhouse.sandbox import confinement, seatbelt

__all__ = ["ENV", "NAME", "Rules", "build", "outer", "rule"]

ENV = confinement.NESTED_ENV
NAME = "sandbox-exec"
SOURCE = Path(__file__).with_name("nest.c")
COMPILER, SIGNER = "/usr/bin/clang", "/usr/bin/codesign"
BUILD_SECONDS = 300.0


class Rules(NamedTuple):
    """The fence as the program writes it: ``after`` every profile it is asked for, and the filters of what it refuses to ``reads``, to
    ``writes``, to look at (``looks``) and to be told of ``processes``, for the operations a profile names. ``predicate`` is the one the
    program reads the system log by, outside the fence."""

    after: str
    reads: str
    writes: str
    looks: str
    processes: str
    predicate: str


def outer() -> Path | None:
    """The program of the fenced run this process is itself in; None outside one."""
    return Path(seatbelt.BINARY) if seatbelt.BINARY != seatbelt.SYSTEM_BINARY else None


def rule(program: Path) -> str:
    """The one rule that lets a fenced run start ``program`` outside its sandbox."""
    return f"(allow process-exec (literal {seatbelt.quote(str(program))}) (with no-sandbox))"


def _array(name: str, value: str) -> str:
    """A C definition of ``name`` as the bytes of ``value``, so that nothing in it is read as C."""
    return f"static const char {name}[] = {{{', '.join(str(byte - 256 if byte > 127 else byte) for byte in value.encode())}, 0}};\n"


def build(folder: Path, readable: tuple[Path, Path], rules: Rules, *, flags: tuple[str, ...] = ()) -> Path:
    """Compile the program into ``folder``: ``readable`` are the run's folder and its temporary one, where it reads a profile file from, and
    ``rules`` the fence. It is
    signed with the hardened runtime, so no environment variable puts code into it and no process of this account attaches to it. Raises
    `OSError` where it cannot be made, naming what the compiler said."""
    folder = Path(os.path.realpath(folder))
    program, header = folder / NAME, folder / "rules.h"
    root, temporary = (os.path.realpath(each) for each in readable)
    header.write_text("".join(_array(name, value) for name, value in (("SELF", str(program)), ("ROOT", root), ("TEMP", temporary),
                                                                     ("FOLDER", str(folder)), ("FENCE", rules.after),
                                                                     ("READS", rules.reads), ("WRITES", rules.writes),
                                                                     ("LOOKS", rules.looks), ("PROCESSES", rules.processes),
                                                                     ("PREDICATE", rules.predicate))), encoding="ascii")
    for argv in ([COMPILER, "-O1", "-Wall", "-Wextra", *flags, "-include", str(header), "-o", str(program), str(SOURCE)],
                 [SIGNER, "--force", "--sign", "-", "--options", "runtime", str(program)]):
        try:
            done = subprocess.run(argv, check=False, capture_output=True, text=True, timeout=BUILD_SECONDS)
        except (OSError, subprocess.TimeoutExpired) as why:
            raise OSError(f"the test fence's sandbox-exec could not be built ({argv[0]}): {why}; it needs the Xcode command line tools") from why
        if done.returncode:
            raise OSError(f"the test fence's sandbox-exec could not be built: {Path(argv[0]).name} said {done.stderr.strip()[-1500:]}")
    program.chmod(0o500)
    return program
