"""The box another pool device's work runs in here: it reads only what the work needs, writes only its own output folder, shares no memory
with another process and reaches no network.

Work a member asks for (a job, a benchmark, a Studio node) runs this account's programs, so without a box it could read the owner's
projects, prompts and keys and write anywhere they can. The box refuses everything it does not grant (`sandbox.Policy`, deny-by-default):
it reads the system's libraries, the interpreter, Poolhouse's code and the folders named for this work, writes the output folder alone, uses
the GPU, and has no network, no shared memory made outside it and no system service that answers for its caller. Where no box can be made
the work is not run, and the member is told why (`unavailable`).

The daemon's command hands this module to the daemon (`fleet.daemon.DaemonOptions.member_box`): the compute layer does not import the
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
from poolhouse.isolation.profile import interpreter_reads
from poolhouse.log import warn
from poolhouse.sandbox import Net, Policy, SandboxUnavailable, backend, process_tree
from poolhouse.sandbox.hold import Hold
from poolhouse.sandbox.policies import SYSTEM_EXEC, interpreter_programs
from poolhouse.sandbox.policy import Limits

__all__ = ["Confined", "confine", "confine_work", "policy", "unavailable", "work_policy"]


SEARCH_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
LIBRARIES = ("/opt/homebrew/Cellar", "/opt/homebrew/opt", "/opt/homebrew/lib")
"""Homebrew's installed programs: an interpreter built on this computer loads its libraries from them."""
END_STALL_S = 10.0
"""Seconds without one of an ended job's processes going after which the wait for the rest is given up and they are named."""


def _package_root() -> str:
    """The folder a child interpreter imports `poolhouse` from."""
    return str(Path(os.path.realpath(Path(__file__).resolve().parents[1])).parent)


def _granted(trees: Sequence[str], hidden: Sequence[Path]) -> tuple[str, ...]:
    """``trees`` without any that is, or holds, this account's home, Poolhouse's state or one of ``hidden``: granting such a folder would
    give the work the owner's keys with it."""
    apart = [Path(os.path.realpath(each)) for each in (state_home.user_home(), state_home.home(), *hidden)]
    return tuple(dict.fromkeys(each for each in trees if not any(kept.is_relative_to(each) for kept in apart)))


def _code(hidden: Sequence[Path]) -> tuple[str, ...]:
    """What the interpreter and Poolhouse's code are read from: the interpreter's prefixes, the folder the `poolhouse` package is imported
    from and Homebrew's installed programs."""
    found = [*interpreter_reads(), _package_root(), *(each for each in LIBRARIES if Path(each).is_dir())]
    return _granted(found, hidden)


def _box(name: str, *, read: Sequence[str], write: str, programs: Sequence[str], env: dict[str, str]) -> Policy:
    """The one box another device's work runs in. ``strict`` leaves out the shared memory and the system services a looser deny-by-default
    box reads; ``user_records`` answers the one question a starting interpreter asks, who its user is."""
    return Policy(name, read=tuple(read), write=(write,), exec=tuple(dict.fromkeys((*programs, *SYSTEM_EXEC))), net=Net.deny(), env=env,
                  limits=Limits(wall_seconds=None, output_bytes=None), gpu=True, strict=True, user_records=True, signal_children=True)


def _environment(out: Path, home_folder: Path, job_id: str, files_root: Path) -> dict[str, str]:
    return {"PATH": SEARCH_PATH, "HOME": str(home_folder), "TMPDIR": str(out / ".tmp"), "PYTHONUNBUFFERED": "1", "PYTHONSAFEPATH": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "POOLHOUSE_HOME": str(out / "state"), "POOLHOUSE_JOB_ID": job_id,
            "POOLHOUSE_JOB_DIR": str(out), "POOLHOUSE_FILES_ROOT": str(files_root), "POOLHOUSE_OUT": str(out)}


def policy(member_home: Path, job_id: str, *, shared: Path | None = None, hidden: Sequence[Path] = ()) -> Policy:
    """The box job ``job_id`` of the member whose folder is ``member_home`` runs in; it reads that folder, ``shared`` (the folder the owner
    shares with every member) and the code, and writes the job's own folder under the member's ``out`` and nothing else. ``hidden`` is where the daemon keeps what is not this
    member's (its root, which holds the owner's token, its files root and its measuring home): no granted code folder may hold one."""
    member_home = Path(os.path.realpath(member_home))   # a box names resolved paths only; ``--root`` may pass through a link
    job_folder(member_home, OUT, job_id, ".tmp")
    out = member_home / OUT / job_id
    granted = [str(Path(os.path.realpath(shared.parent)) / shared.name)] if shared is not None and shared.is_dir() else []
    env = {**_environment(out, member_home, job_id, member_home), "PYTHONPATH": _package_root()}
    return _box(f"member-box-{job_id}", read=(str(member_home), *_code(hidden), *granted), write=str(out),
                programs=interpreter_programs(), env=env)


def work_policy(job_id: str, *, output: Path, staged: Path, python: Path, hidden: Sequence[Path] = ()) -> Policy:
    """The box the Studio node ``job_id`` another device sent runs in: it reads the resources staged for it (``staged``) and the runtime
    whose interpreter is ``python``, and writes ``output`` alone. Both folders exist or are made by the daemon before the node starts."""
    output = Path(os.path.realpath(output))
    job_folder(output, ".tmp")
    runtime = Path(python).absolute().parent.parent
    real = Path(os.path.realpath(python))
    base = real.parent.parent
    app = base / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    trees = _granted([os.path.realpath(runtime), str(base), *(each for each in LIBRARIES if Path(each).is_dir())], hidden)
    reads = (*trees, *([os.path.realpath(staged)] if Path(staged).is_dir() else []))
    programs = (str(real), *((os.path.realpath(app),) if app.is_file() else ()))
    return _box(f"member-work-{job_id}"[:64], read=reads, write=str(output), programs=programs,
                env=_environment(output, output, job_id, output))


@dataclass(frozen=True)
class Confined:
    """How one member's job is started: ``wrap`` turns its command into the one that runs it in the box, ``env`` is all it sees."""

    box: Policy
    env: dict[str, str] = field(default_factory=dict)

    def wrap(self, command: list[str]) -> list[str]:
        """``command`` run inside the box; `SandboxUnavailable` where none can be made. This interpreter is started with ``-P``: it never
        imports from the folder it runs in or a script's own, where another device's files could stand in for Poolhouse's."""
        if command and command[0] == sys.executable and sys.version_info >= (3, 11):
            command = [command[0], "-P", *command[1:]]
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


def confine_work(job_id: str, *, output: Path, staged: Path, python: Path, hidden: Sequence[Path] = ()) -> Confined:
    """The `Confined` start of the Studio node ``job_id`` another device sent (`work_policy`)."""
    box = work_policy(job_id, output=output, staged=staged, python=python, hidden=hidden)
    return Confined(box, dict(box.env))


def unavailable() -> str:
    """Why no member's job can be boxed on this machine, or "" when one can."""
    chosen = backend()
    state = chosen.available()
    reason = state.reason if not state.ok else "" if chosen.confines_network else "its sandbox does not confine the network"
    return f"this device cannot box another device's job ({reason}), so it runs none" if reason else ""
