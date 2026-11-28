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
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from poolhouse import home as state_home
from poolhouse.fleet.member_view import OUT, job_folder
from poolhouse.isolation import toolchain
from poolhouse.isolation.profile import interpreter_programs, interpreter_reads
from poolhouse.sandbox import Net, Policy, SandboxUnavailable, backend
from poolhouse.sandbox.policy import Limits

__all__ = ["Confined", "confine", "policy", "unavailable"]


SEARCH_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def _package_root() -> str:
    """The folder a child interpreter imports `poolhouse` from."""
    return str(Path(os.path.realpath(Path(__file__).resolve().parents[1])).parent)


def _code() -> tuple[str, ...]:
    """What the interpreter and Poolhouse's code are read from: the interpreter's prefixes and the folder the `poolhouse` package is imported
    from. A folder that holds this account's home, or is it, is never granted: that would give the job every file of the owner."""
    person = Path(os.path.realpath(state_home.user_home()))
    found = [*interpreter_reads(), *toolchain.interpreter_trees(), _package_root()]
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
    private = (*toolchain.private_trees(), *toolchain.tool_credentials(), *(os.path.realpath(each) for each in hidden))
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


def confine(member_home: Path, job_id: str, *, shared: Path | None = None, hidden: Sequence[Path] = ()) -> Confined:
    """The `Confined` start of job ``job_id`` for the member whose folder is ``member_home``."""
    box = policy(member_home, job_id, shared=shared, hidden=hidden)
    return Confined(box, dict(box.env))


def unavailable() -> str:
    """Why no member's job can be boxed on this machine, or "" when one can."""
    state = backend().available()
    return "" if state.ok else f"this device cannot box another device's job ({state.reason}), so it runs none"
