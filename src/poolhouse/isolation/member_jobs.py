"""The box another pool device's job runs in here: it writes its own output folder and nothing else, reads none of this account's files but
the member's own, Poolhouse's code and the interpreter, and reaches no network.

A job a member asks for (``POST /jobs``) runs this account's programs, so without a box it could read the owner's projects, prompts and keys
and write anywhere they can. On macOS it runs in an open box (`sandbox.Policy.open`): what a shell could do, the GPU among it, but the private
trees (this account's home and Poolhouse's state, which hold everything the owner has), other processes and the network stay out of reach,
and ``write`` names the member's output folder alone. Where no box can be made the job is not run, and the member is told why (`unavailable`).

The daemon's command hands this module to the daemon (`fleet.daemon.DaemonOptions.member_jobs`): the compute layer does not import the
isolation layer.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from poolhouse import home as state_home
from poolhouse.fleet.member_view import OUT, job_folder
from poolhouse.isolation import toolchain
from poolhouse.isolation.profile import interpreter_programs, interpreter_reads
from poolhouse.log import warn
from poolhouse.sandbox import Net, Policy, SandboxUnavailable, backend, process_tree
from poolhouse.sandbox.hold import Hold
from poolhouse.sandbox.policy import Limits

__all__ = ["Confined", "confine", "policy", "unavailable"]


SEARCH_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
CLOSED = ("/opt", "/private/etc")
"""System folders another device's job does not read on top of the open box's private trees: what this computer's owner installed and set up.
The interpreter's own folders inside them are granted, and so still read."""
LIBRARIES = ("/opt/homebrew/Cellar", "/opt/homebrew/opt", "/opt/homebrew/lib")
"""Homebrew's installed programs, inside `CLOSED`, still read: an interpreter built on this computer loads its libraries from them."""
END_STALL_S = 10.0
"""Seconds without one of an ended job's processes going after which the wait for the rest is given up and they are named."""


def _package_root() -> str:
    """The folder a child interpreter imports `poolhouse` from."""
    return str(Path(os.path.realpath(Path(__file__).resolve().parents[1])).parent)


def _code() -> tuple[str, ...]:
    """What the interpreter and Poolhouse's code are read from: the interpreter's prefixes and the folder the `poolhouse` package is imported
    from. A folder that holds this account's home, or is it, is never granted: that would give the job every file of the owner."""
    person = Path(os.path.realpath(state_home.user_home()))
    found = [*interpreter_reads(), *toolchain.interpreter_trees(), _package_root(), *(each for each in LIBRARIES if Path(each).is_dir())]
    return tuple(dict.fromkeys(each for each in found if not person.is_relative_to(each)))


def policy(member_home: Path, job_id: str, *, shared: Path | None = None, hidden: Sequence[Path] = ()) -> Policy:
    """The box job ``job_id`` of the member whose folder is ``member_home`` runs in; ``shared`` is the folder the owner shares with every
    member, which it reads. ``hidden`` is where the daemon keeps what is not this member's (its root, which holds the owner's token, its
    files root, which holds the other members' folders, and its measuring home): private wherever ``--root`` puts them, since outside the
    home folder and Poolhouse's state no other private tree holds them. The member's own home and the shared folder, granted, are longer
    and so still read."""
    member_home = Path(os.path.realpath(member_home))   # a box names resolved paths only; ``--root`` may pass through a link
    job_folder(member_home, OUT, job_id, ".tmp")
    out = member_home / OUT / job_id
    temporary = out / ".tmp"
    granted = [str(Path(os.path.realpath(shared.parent)) / shared.name)] if shared is not None and shared.is_dir() else []
    reads = (*_code(), *granted)
    opened = sys.platform == "darwin"
    env = {"PATH": SEARCH_PATH, "HOME": str(member_home), "TMPDIR": str(temporary), "PYTHONUNBUFFERED": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": _package_root(), "POOLHOUSE_JOB_ID": job_id,
           "POOLHOUSE_JOB_DIR": str(out), "POOLHOUSE_FILES_ROOT": str(member_home), "POOLHOUSE_OUT": str(out)}
    private = (*toolchain.private_trees(), *toolchain.tool_credentials(), *CLOSED, *(os.path.realpath(each) for each in hidden))
    return Policy(f"member-job-{job_id}", read=(str(member_home), *reads), write=(str(member_home / OUT),), exec=interpreter_programs(),
                  net=Net.deny(), env=env, limits=Limits(wall_seconds=None, output_bytes=None), open=opened,
                  private=private if opened else ())


@dataclass(frozen=True)
class Confined:
    """How one member's job is started: ``wrap`` turns its command into the one that runs it in the box, ``env`` is all it sees."""

    box: Policy
    env: dict[str, str] = field(default_factory=dict)

    def wrap(self, command: list[str]) -> list[str]:
        """``command`` run inside the box; `SandboxUnavailable` where none can be made."""
        chosen = backend()
        state = chosen.available()
        if not state.ok:
            raise SandboxUnavailable(state.reason)
        return chosen.wrap(command, self.box.validated()).argv

    def started(self, popen: Callable[..., subprocess.Popen]) -> tuple[subprocess.Popen, Callable[[], None]]:
        """The process ``popen`` starts, followed from before its first instruction, and what ends every process it started: one that
        called ``setsid`` is in no group a stop reaches. Only processes seen to descend from it are signalled (`sandbox.process_tree`)."""
        followed: list[process_tree.Tree] = []
        hold = Hold(lambda pid: followed.append(process_tree.follow(pid)))
        try:
            proc = popen(preexec_fn=hold.wait)
        finally:
            hold.finish()

        def end() -> None:
            for tree in followed:
                left = process_tree.end(tree, stalled=END_STALL_S).survivors
                process_tree.release(tree)
                if left:
                    warn(f"processes of another device's job are still running: {', '.join(map(str, left))}")

        return proc, end


def confine(member_home: Path, job_id: str, *, shared: Path | None = None, hidden: Sequence[Path] = ()) -> Confined:
    """The `Confined` start of job ``job_id`` for the member whose folder is ``member_home``."""
    box = policy(member_home, job_id, shared=shared, hidden=hidden)
    return Confined(box, dict(box.env))


def unavailable() -> str:
    """Why no member's job can be boxed on this machine, or "" when one can."""
    state = backend().available()
    return "" if state.ok else f"this device cannot box another device's job ({state.reason}), so it runs none"
