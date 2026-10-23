"""What a device is for: a place agents work (an agent host) or a place tests may run (a worker).

A person says it once with `poolhouse-device role`; the record is this machine's, keyed by a device's name or fingerprint (this
machine itself under ``SELF``). A device with no record is an agent host when it is a Mac, since that is where agent sessions run
here, and a worker otherwise. The test farm spares agent hosts (docs/test-farm.md, "Sparing the machines agents work on").
"""

from __future__ import annotations

from poolhouse import home
from poolhouse.files import read_json, write_json

AGENTS = "agents"
WORKERS = "workers"
ROLES = (AGENTS, WORKERS)
SELF = "this-device"
"""The key of the machine the record is kept on."""
DEFAULT_AGENT_HOSTS = ("darwin",)
"""Platforms (`sys.platform`) whose devices count as agent hosts until a person marks them otherwise."""


def path():
    """Where this machine keeps its marks."""
    return home.state("device-roles.json")


def load() -> dict[str, str]:
    """The marks: device name or fingerprint to ``agents`` or ``workers``; nothing when there are none or the file is unreadable."""
    raw = read_json(path(), {})
    return {k: v for k, v in raw.items() if isinstance(k, str) and v in ROLES} if isinstance(raw, dict) else {}


def mark(key: str, role: str) -> None:
    """Record that ``key`` (a device name, a fingerprint or ``SELF``) is an agent host or a worker."""
    if role not in ROLES:
        raise ValueError(f"a device is for {' or '.join(ROLES)}, not {role!r}")
    marks = load()
    marks[key] = role
    path().parent.mkdir(parents=True, exist_ok=True)
    write_json(path(), marks)


def clear(key: str) -> bool:
    """Forget the mark of ``key``; whether there was one."""
    marks = load()
    found = marks.pop(key, None) is not None
    if found:
        write_json(path(), marks)
    return found


def role_of(marks: dict[str, str], keys: tuple[str, ...], system: str) -> str:
    """``agents`` or ``workers`` for the device known by ``keys`` (name, fingerprint) on platform ``system``: its mark, else the platform's default."""
    for key in keys:
        if key in marks:
            return marks[key]
    return AGENTS if system in DEFAULT_AGENT_HOSTS else WORKERS
