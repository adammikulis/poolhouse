"""Who runs this process, as the node and the operating system attest it (docs/design-isolated-launcher.md, 8.3).

Whether a caller is an agent or a terminal is decided from the process tree and never from the environment (a person's session and the
session that adds a project are no agents). The node reads the processes behind a request by the process id the operating system reports for
the other end of its socket, so a request cannot name its own, and answers with the registered sessions that still run a process the caller has
above it (`lineage`, `sessions`). An agent the node places in a session this way may do what every other may, a main session and a helper of
one alike. A caller none of them runs in is a terminal, or a process that left its tree (the node cannot attest what is not in the tree: a
process that double-forks away from its agent is read as a terminal, which is the limit of any process check and is stated in the design).
The environment is read only to narrow: a marked caller the node places in no session is neither. The node's state is the account's own
(`home.guarded`), so a caller cannot answer for itself with a node of its own.

An unattended agent (an agent job, a board's local agent) launches, widens and registers nothing on its setup, nor does what it starts.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import psutil

from poolhouse import caller, home, node_health, session_identity
from poolhouse.board.place import PLACER
from poolhouse.isolation.refusals import sentence

__all__ = ["UNATTENDED", "Ancestry", "Session", "Unattested", "attest", "node_state", "refusal", "require_attended", "unattended"]

MOST = 64
"""The most sessions one answer is read for; a tree holds a lead and its helpers."""

UNATTENDED = ("poolhouse.agent_job_run", "poolhouse.agent_task_run", "poolhouse.delegate_run", "poolhouse.workspace.localcoding", "poolhouse.workspace.localloop")
"""The process markers of unattended agents. Running jobs keep their immutable runtime, so the previous runner marker remains protected
even though no new command or module launches under that name."""


class Unattested(PermissionError):
    """The node could not say who is asking; the message says why in one plain sentence, and nothing is guessed."""


@dataclass(frozen=True, slots=True)
class Session:
    """A registered session the caller runs in: its board, its name, its parent (empty for a main session), its harness and whether it is a
    person's session."""

    board: str
    name: str
    parent: str
    harness: str
    person: bool = False


@dataclass(frozen=True, slots=True)
class Ancestry:
    """The sessions the node found above the caller; none for a terminal."""

    sessions: tuple[Session, ...]

    @property
    def agent(self) -> bool:
        return bool(self.sessions)

    def may_launch(self, env: Mapping[str, str] | None = None) -> bool:
        """Whether the caller may launch coding agents, widen a launch, and register or remove a project: an agent the node places in a session
        above it, a lead or a helper of one, or a terminal outside every agent. A marked caller the node places in no session is neither."""
        return self.agent or not caller.marked(env)


def _words(process: psutil.Process) -> list[str]:
    """The command line of ``process``; empty for one that has ended or is another account's, which runs no agent of this one."""
    try:
        return process.cmdline()
    except (psutil.Error, OSError):
        return []


def _may_be_one(one: Path, other: Path) -> bool:
    """Whether the two paths may name one folder, by identity (as `os.path.samefile` compares), so another letter case or another way to it is
    no other folder. A folder that exists is not one that does not; two that are not made yet, or one that cannot be read, cannot be told apart."""
    found = []
    for path in (one, other):
        try:
            found.append(path.stat())
        except FileNotFoundError:
            found.append(None)
        except OSError:
            return True
    if None in found:
        return found == [None, None]
    return os.path.samestat(*found)


def _apart(runner: psutil.Process) -> bool:
    """Whether this process is a test run on a state of its own, which is not the setup ``runner`` limits: neither the state root ``runner``
    runs on nor the account's. A test run is the one place a root is redirected (`home.under_test`), so an agent runs the tests it was given,
    those that start agents among them, on state made for them. A runner whose environment cannot be read is taken to run on this state."""
    if not home.under_test():
        return False
    try:
        theirs = runner.environ()
    except (psutil.Error, OSError):
        return False
    named = theirs.get(home.ROOT_ENV)
    root = home.expand(named) if named else Path(theirs.get("HOME") or home.user_home()) / home.DEFAULT_NAME
    mine = home.home().resolve()   # resolved first: a ``..`` after a folder not made yet would otherwise hide where the path leads
    return not any(_may_be_one(mine, limited) for limited in (root.resolve(), home.account_roots()[0]))


def unattended() -> bool:
    """Whether the process table shows, above this process at any depth, the runner of an unattended agent (`UNATTENDED`) whose setup this
    process acts on. Only a test run on a state of its own acts on another (`_apart`); otherwise a variable changes nothing here. A runner is
    not something it started itself, so it launches the agent it was made to run. A process whose parent had already ended has no runner above
    it: the gap of every check of a process tree (8.3)."""
    process = psutil.Process()
    own = _words(process)[1:]
    # on Windows a virtual environment's interpreter starts the interpreter as its child with the same arguments: that parent is the same run
    same_run = os.name == "nt"
    seen = {process.pid}
    while True:
        try:
            process = process.parent()
        except (psutil.Error, OSError):   # nothing above can be read
            return False
        if process is None or process.pid in seen:
            return False
        words = _words(process)
        runs = any(flag == "-m" and module in UNATTENDED for flag, module in pairwise(words))
        if runs and not (same_run and words[1:] == own) and not _apart(process):
            return True
        same_run = False
        seen.add(process.pid)


def refusal(action: str, key: str) -> caller.AgentRefused:
    """The refusal of ``action`` with the sentence ``key``, audited; a confinement that cannot write the audit log is refused all the same."""
    with contextlib.suppress(OSError):
        caller.record("refused", action=action, why=key)
    return caller.AgentRefused(sentence(key))


@home.real_roots
def require_attended(action: str) -> None:
    """Refuse ``action`` at once, audited, to a process shown below the runner of an unattended agent (`unattended`), in a sandbox or without
    one."""
    if unattended():
        raise refusal(action, "unattended_caller")


@home.real_roots
def node_state() -> Path:
    """The state of the node this account runs: the account's own, never one the environment names (`home.guarded`)."""
    return home.guarded("node")


def _session(raw: object) -> Session:
    if (not isinstance(raw, dict) or not all(isinstance(raw.get(key), str) for key in ("board", "name", "parent", "harness"))
            or not isinstance(raw.get("person"), bool)):
        raise ValueError("a session is its board, name, parent, harness and whether it is a person's")
    return Session(raw["board"], raw["name"], raw["parent"], raw["harness"], raw["person"])


@home.real_roots
def attest(state: Path | None = None) -> Ancestry:
    """The sessions the caller runs in, as the node of ``state`` (default: the account's) reads them from the caller's own process.

    Raises `Unattested` with the reason when the node does not answer, is older than this code, or could not read the process asking."""
    try:
        answer = session_identity.ReadConnection(state or node_state()).query("lineage")
    except (OSError, ValueError, KeyError, node_health.Refused) as why:
        raise Unattested("Refused: the node did not answer, so who is asking cannot be told; the node starts with Poolhouse itself.") from why
    sessions, lineage = answer.get("sessions"), answer.get("lineage")
    if not isinstance(sessions, list) or not isinstance(lineage, list):
        raise Unattested("Refused: this node is older than Poolhouse and cannot tell who is asking; Poolhouse's update replaces it.")
    if not lineage:
        raise Unattested("Refused: the node could not read the process that asked, so who it is cannot be told.")
    try:
        return Ancestry(tuple(each for each in (_session(each) for each in sessions[:MOST]) if not each.person and each.harness != PLACER))
    except ValueError as why:
        raise Unattested("Refused: the node's answer about who is asking was not in the form Poolhouse reads.") from why
