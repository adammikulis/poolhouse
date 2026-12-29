"""The attestation of a live harness process: it is inside the confinement it was started in, the same boundary the proof's probe ran in.

The check is the operating system's own report about the process, never anything the process says (docs/design-isolated-launcher.md,
10.3). macOS asks the kernel whether a sandbox applies to the pid (VERIFIED for a `sandbox-exec` child). Linux compares the namespaces of
the pid with the launcher's and reads its capability and privilege facts (PREDICTED: no Linux device ran it). Windows reads the restricting
SIDs of the tokens below the pid, which is the box's own program: a process of the box holds the launch's SID (VERIFIED).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

import psutil

from poolhouse.sandbox import windows
from poolhouse.sandbox.confinement import seatbelt_state

__all__ = ["Attestation", "attest"]

NAMESPACES = ("mnt", "pid", "net", "user")


@dataclass(frozen=True, slots=True)
class Attestation:
    """Whether ``pid`` is confined, and the fact that says so or the one that shows it is not."""

    pid: int
    confined: bool
    fact: str


def _seatbelt(pid: int) -> Attestation:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return Attestation(pid, False, "no such process")
    except PermissionError:
        pass
    try:
        state = seatbelt_state(pid)
    except (OSError, AttributeError):
        return Attestation(pid, False, "the kernel could not be asked")
    facts = {"refuses": "a sandbox applies to the process", "none": "no sandbox applies to the process",
             "allows": "a sandbox applies to the process but allows everything it does not name, which confines nothing",
             "unknown": "the kernel could not be asked"}
    return Attestation(pid, state == "refuses", facts[state])


def _status(pid: int) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        key, _, value = line.partition(":")
        found[key] = value.strip()
    return found


def _namespaces(pid: int) -> Attestation:
    try:
        own = {name: str(Path(f"/proc/self/ns/{name}").readlink()) for name in NAMESPACES}
        theirs = {name: str(Path(f"/proc/{pid}/ns/{name}").readlink()) for name in NAMESPACES}
        status = _status(pid)
    except OSError:
        return Attestation(pid, False, "the process could not be read")
    shared = [name for name in NAMESPACES if own[name] == theirs[name]]
    if shared:
        return Attestation(pid, False, "shares the launcher's " + ", ".join(shared) + " namespace")
    if status.get("NoNewPrivs") != "1" or int(status.get("CapEff", "1"), 16) != 0:
        return Attestation(pid, False, "holds capabilities or may gain privileges")
    return Attestation(pid, True, "own namespaces, no capability, no new privileges")


def _restricted(pid: int, box: str) -> Attestation:
    """``pid`` is the program that started the box: it is attested when a process below it holds the box's SID."""
    try:
        below = psutil.Process(pid).children(recursive=True)
    except psutil.Error:
        return Attestation(pid, False, "no such process")
    if box and any(windows.holds(each.pid, box) for each in below):
        return Attestation(pid, True, "a process of the box holds the launch's own restricting identity")
    return Attestation(pid, False, "no process below holds the launch's restricting identity")


def attest(pid: int, box: str = "") -> Attestation:
    """The operating system's report on the live process ``pid``; ``box`` is the SID of a Windows launch's box. Where the check cannot be made
    the process is not attested."""
    if sys.platform == "win32":
        return _restricted(pid, box)
    if sys.platform == "darwin":
        return _seatbelt(pid)
    if sys.platform.startswith("linux"):
        return _namespaces(pid)
    return Attestation(pid, False, "no check of a confined process exists on this platform")
