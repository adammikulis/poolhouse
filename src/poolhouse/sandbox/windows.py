"""The Windows box: what confines a coding agent on native Windows, with no administrator, account or driver.

* A restricted token at low integrity (`windows_start`): it writes nothing labelled above low, so only the trees a policy writes and the few folders
  Windows labels low, and it opens no other process of the account to read or run in it. A random restricting SID names the box.
* Labels: a path frozen in a written tree is labelled medium, and an open handle keeps it and the folders above it where they are. Poolhouse's own
  state is labelled so that no box reads it (`seal`). No entry of an ACL is relied on: a box can leave a SID of its own out of a token it makes.
* A job object ends every process with the box (`Tree.end`).

Not held: the network (a policy says `Net.host` or is refused); reading what the account reads, ending its programs and keeping one box from another,
since a box holds the account's SID, without which it opens no named pipe of its own (Codex, `asyncio`) and no folder made for its owner alone
(`mkdtemp`, pytest); the screen, camera and microphone; bounds on memory, processes and disk.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from poolhouse.sandbox import process_tree
from poolhouse.sandbox.backend import NO_REFUSAL_LOG, Availability, SandboxUnavailable, Wrapped
from poolhouse.sandbox.policy import NetMode, Policy

__all__ = ["START", "Tree", "Windows", "boxed", "holds", "new_sid", "seal"]

START = str(Path(__file__).with_name("windows_start.py"))
"""The program that starts a command in its box, run as a file."""
EVENT_ACCESS = 0x1F0003
LOW_LABEL = "(ML;{};NW;;;LW)"
SEALED_LABEL = "(ML;{};NWNR;;;ME)"
OPEN_LABEL = "(ML;{};NW;;;ME)"
"""Mandatory labels: writable at low integrity; neither read nor written below medium; read but not written below medium."""
NO_READ_UP, LABEL_INFORMATION = 0x2, 0x10
AS_IT_IS = 0x02200000
"""`CreateFileW` flags: open a folder too, and a link as the link."""


def new_sid() -> str:
    """A SID no account, group or other box has."""
    a, b, c = (secrets.randbits(31) for _ in range(3))
    return f"S-1-5-21-{a}-{b}-{c}-1001"


def _account() -> str:
    import win32api
    import win32security as security

    token = security.OpenProcessToken(win32api.GetCurrentProcess(), 0x8)   # TOKEN_QUERY
    return security.ConvertSidToStringSid(security.GetTokenInformation(token, security.TokenUser)[0])


def _label(path: str, label: str) -> None:
    """Set the mandatory label of ``path``, which what is in it takes."""
    import win32security as security

    sddl = "S:" + label.format("OICI" if Path(path).is_dir() else "")
    sacl = security.ConvertStringSecurityDescriptorToSecurityDescriptor(sddl, security.SDDL_REVISION_1).GetSecurityDescriptorSacl()
    security.SetNamedSecurityInfo(path, security.SE_FILE_OBJECT, LABEL_INFORMATION, None, None, None, sacl)


def _unreadable(path: str) -> bool:
    """Whether the label of ``path`` refuses a read from below."""
    import win32security as security

    sacl = security.GetNamedSecurityInfo(path, security.SE_FILE_OBJECT, LABEL_INFORMATION).GetSecurityDescriptorSacl()
    return sacl is not None and any(sacl.GetAce(at)[1] & NO_READ_UP for at in range(sacl.GetAceCount()))


def _under(path: str, folder: str) -> bool:
    return os.path.normcase(path).startswith(os.path.normcase(folder).rstrip("\\") + os.sep)


def seal(folder: str | os.PathLike[str]) -> None:
    """Close ``folder`` to every box, which otherwise reads what the account reads: Poolhouse's state, whose keys would let a box act as
    Poolhouse. A label Windows holds, set once; what is made there later takes it."""
    path = os.path.realpath(folder)
    if not _unreadable(path):
        _label(path, SEALED_LABEL)


def _hold(path: str) -> object:
    """A handle on ``path`` that shares no delete: while it is open, neither it nor a folder above it is renamed or removed, whoever asks."""
    import win32con
    import win32file

    shared = win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE
    return win32file.CreateFile(path, win32con.GENERIC_READ, shared, None, win32con.OPEN_EXISTING, AS_IT_IS, None)


def _close(held: list[object]) -> None:
    for each in held:
        each.Close()


def _grant(policy: Policy) -> list[object]:
    """Label each tree ``policy`` writes low and each path it freezes in one medium, open what it reads inside a sealed folder, and return the
    handles that keep the frozen paths where they are. A box reads what its account reads (`windows_start`), so nothing is granted for a read. A
    name a written tree does not hold yet cannot be frozen; publication refuses it (`isolation.publication`)."""
    for path in policy.write:
        _label(path, LOW_LABEL)
    held = []
    for path in policy.deny_write:
        if os.path.lexists(path) and any(_under(path, root) for root in policy.write):
            _label(path, OPEN_LABEL)
            held.append(_hold(path))
    for path in (*policy.read, *policy.exec, *policy.read_files, *policy.read_dirs):
        if os.path.lexists(path) and _unreadable(path):
            _label(path, OPEN_LABEL)
    return held


def holds(pid: int, sid: str) -> bool:
    """Whether the live process ``pid`` is in the box of ``sid``: the operating system's own list of its token's restricting SIDs."""
    return sid in _restricting(pid)


def boxed(pid: int) -> bool:
    """Whether the live process ``pid`` is in some box: its token has restricting SIDs."""
    return bool(_restricting(pid))


def _restricting(pid: int) -> frozenset[str]:
    import pywintypes
    import win32api
    import win32security as security

    try:
        process = win32api.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        token = security.OpenProcessToken(process, 0x8)
        found = security.GetTokenInformation(token, security.TokenRestrictedSids)
        return frozenset(security.ConvertSidToStringSid(each) for each, _ in found)
    except pywintypes.error:
        return frozenset()


class Tree:
    """The box one `spawn` started: the program that holds its job (``process``), the event that ends it and the handles on its frozen paths
    (``held``). The job is the whole of it, so nothing started inside is outside it."""

    def __init__(self, process: subprocess.Popen[bytes], stop: object, sid: str, held: list[object]) -> None:
        self.process, self.stop, self.sid, self.held = process, stop, sid, held
        self.complete = True

    def member(self, pid: int) -> bool:
        return holds(pid, self.sid)

    def usage(self) -> list[tuple[int, int]]:
        return []   # the job holds no bound to watch

    def end(self, stalled: float) -> process_tree.Ended:
        """Tell the box's program to end every process of the job; it ends only when none is left. The frozen paths are then let go, so what
        removes the box's folders can."""
        import win32event

        win32event.SetEvent(self.stop)
        try:
            self.process.wait(timeout=stalled)
        except subprocess.TimeoutExpired:
            self.process.kill()   # its job closes with it and ends the box, but nothing then says when the last process went
            self.process.wait()
            return process_tree.Ended(unseen=True)
        finally:
            _close(self.held)
        return process_tree.Ended()

    def release(self) -> None:
        return None


class Windows:
    """Native Windows: a restricted token at low integrity in a job object."""

    name = "windows"
    confines_network = False

    def __init__(self) -> None:
        self._runs: dict[str, tuple[object, str, list[object]]] = {}

    def available(self) -> Availability:
        if sys.platform != "win32":
            return Availability(False, "a Windows box is made only on Windows")
        return Availability(True)

    def unable(self, policy: Policy) -> str:
        """Why this box cannot hold ``policy``, or empty: a protection the policy asks for and a Windows box does not give is never passed over."""
        if policy.net.mode != NetMode.HOST:
            return "a Windows box does not confine the network"
        if policy.deny_read or policy.private:
            return "a Windows box does not hide a tree its account reads"
        if policy.unix_sockets or policy.unix_namespaces:
            return "a Windows box has no Unix sockets to grant"
        return ""

    def wrap(self, argv: Sequence[str], policy: Policy) -> Wrapped:
        import win32event
        import win32security as security

        if why := self.unable(policy):
            raise SandboxUnavailable(f"{policy.name}: {why}; command was not run")
        sid = policy.identity or new_sid()
        name = f"Local\\poolhouse-box-{secrets.token_hex(16)}"
        only = security.SECURITY_ATTRIBUTES()
        acl = security.ACL()
        acl.AddAccessAllowedAce(security.ACL_REVISION, EVENT_ACCESS, security.ConvertStringSidToSid(_account()))
        only.SECURITY_DESCRIPTOR = security.SECURITY_DESCRIPTOR()
        only.SECURITY_DESCRIPTOR.SetSecurityDescriptorDacl(1, acl, 0)
        self._runs[name] = (win32event.CreateEvent(only, True, False, name), sid, _grant(policy))
        spec = json.dumps({"sid": sid, "stop": name, "launcher": os.getpid()})
        return Wrapped([sys.executable, "-I", START, spec, *argv], tag=name)

    def tree(self, tag: str, process: subprocess.Popen[bytes]) -> Tree:
        """The box of the run ``tag``, whose program is ``process``."""
        return Tree(process, *self._runs[tag])

    def watch(self, tag: str) -> None:
        return None

    def started(self, tag: str, pid: int) -> None:
        return None

    def denials(self, tag: str, since: float) -> list[dict[str, str]] | None:
        return None

    def unreadable(self, tag: str) -> str:
        return NO_REFUSAL_LOG

    def finish(self, tag: str) -> None:
        _close(self._runs.pop(tag, (None, "", []))[2])
