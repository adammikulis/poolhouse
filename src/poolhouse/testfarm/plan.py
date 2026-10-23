"""Which devices a test run goes to and how much of it each takes: the one owner of device selection.

    --on NAME[,NAME...]      exactly those devices (a name or a fingerprint each); naming an agent host puts tests on it
    --on all                 every other device of the pool
    --on all-but=NAME[,..]   every other device except those
    --on not-agent-hosts     every other device that is not a place agents work (`poolhouse-device role`)

A device is asked what it takes only once it is selected; its role (agent host or worker, `fleet/device_roles.py`) then decides its
weight in a split: cpus scaled by its free test slots, and nothing for an agent host that was not named. This machine is a target
only when it is not an agent host. Nothing here sends anything.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from poolhouse.fleet import device_roles, shard_split
from poolhouse.fleet.shard_spec import MOST_FILES, TEST_FILE

from .client import ShardError

ALL = "all"
ALL_BUT = "all-but="
SPARE_AGENTS = "not-agent-hosts"
SETUP_S = 3.0
SLOW_MARK = re.compile(r"mark\.slow")
LOCAL = "local"


@dataclass(frozen=True)
class Selector:
    """What ``--on`` asked for: ``names`` (the devices), ``all``, ``all-but`` (all except ``names``) or ``spare`` (all but agent hosts)."""

    kind: str
    names: tuple[str, ...] = ()


def parse(spec: str) -> Selector:
    """The selector ``spec`` writes; ShardError when it is empty or a list has an empty name."""
    spec = spec.strip()
    if spec == ALL:
        return Selector("all")
    if spec == SPARE_AGENTS:
        return Selector("spare")
    kind, text = ("all-but", spec[len(ALL_BUT):]) if spec.startswith(ALL_BUT) else ("names", spec)
    names = tuple(part.strip() for part in text.split(","))
    if not text.strip() or not all(names):
        raise ShardError(f"--on takes NAME[,NAME...], all, all-but=NAME[,NAME...] or {SPARE_AGENTS}; {spec!r} names no device")
    return Selector(kind, tuple(dict.fromkeys(names)))


def find(name: str, devices: list[dict]) -> dict:
    """The one device called ``name`` or having that fingerprint; ShardError when none or two match."""
    found = [d for d in devices if name in (d["name"], d["fingerprint"])]
    if len(found) != 1:
        names = ", ".join(d["name"] for d in devices) or "none"
        raise ShardError(f"{'no' if not found else 'two'} active pool device is called {name!r} (devices: {names})")
    return found[0]


def pick(selector: Selector, devices: list[dict]) -> list[dict]:
    """The devices the selector names, in the order it names them (the pool's order for the others)."""
    if selector.kind == "names":
        return [find(name, devices) for name in selector.names]
    if not devices:
        raise ShardError("this pool has no other active device")
    out = [find(name, devices) for name in selector.names]
    left = [d for d in devices if d not in out]
    if not left:
        raise ShardError("--on all-but= leaves no device")
    return left


@dataclass(frozen=True)
class Member:
    """A selected device that takes tests: what it said, its role, and whether a person named it."""

    device: dict
    caps: dict
    role: str
    named: bool = False

    @property
    def name(self) -> str:
        return self.device["name"]

    @property
    def weight(self) -> float:
        """Workers it can spare: cpus times the share of its test slots that are free; nothing for an agent host nobody named."""
        if self.role == device_roles.AGENTS and not self.named:
            return 0.0
        slots = max(1, int(self.caps.get("most_active", 1)))
        return self.caps["platform"]["cpus"] * max(0, min(slots, int(self.caps.get("free", slots)))) / slots


@dataclass
class Plan:
    """The outcome of choosing: members that take tests, devices that declined (with why) and agent hosts the selector left out."""

    members: list[Member] = field(default_factory=list)
    declined: list[tuple[dict, str]] = field(default_factory=list)
    spared: list[Member] = field(default_factory=list)


def make(selector: Selector, chosen: list[dict], ask: Callable[[dict], dict], marks: dict[str, str] | None = None) -> Plan:
    """Ask each device ``pick`` chose what it takes (``ask`` gives its answer) and give each a role from ``marks``."""
    marks = device_roles.load() if marks is None else marks
    plan = Plan()
    for device in chosen:
        caps = ask(device)
        if not caps["accepts"]:
            plan.declined.append((device, caps["reason"]))
            continue
        role = device_roles.role_of(marks, (device["name"], device["fingerprint"]), caps["platform"]["system"])
        member = Member(device, caps, role, named=selector.kind == "names")
        (plan.spared if selector.kind == "spare" and role == device_roles.AGENTS else plan.members).append(member)
    if selector.kind != "names":
        plan.members.sort(key=lambda m: (-m.weight, m.name))
    return plan


def local_role(marks: dict[str, str], agent_marked: bool, system: str) -> str:
    """This machine's role: an agent running here makes it an agent host, else its mark, else the platform's default."""
    return device_roles.AGENTS if agent_marked else device_roles.role_of(marks, (device_roles.SELF,), system)


def targets(members: list[Member], local: str, tier: str, files: list[str], cpus: int | None = None) -> list[shard_split.Target]:
    """The split's targets, this machine first (it takes workers only when it is no agent host); ShardError when nobody can take a share."""
    mine = float(cpus or os.cpu_count() or 1) if local == device_roles.WORKERS else 0.0
    found = [shard_split.Target(LOCAL, mine), *(shard_split.Target(m.name, m.weight, SETUP_S) for m in members if m.weight > 0)]
    if not any(t.workers > 0 for t in found):
        hosts = ", ".join(m.name for m in members) or LOCAL
        command = " ".join(["scripts/test", tier, *files, "--on NAME --split"])
        raise ShardError(f"every device left to take a share is a place agents work ({hosts}), or has no free test slot; "
                         f"name the one that should take tests anyway: {command}")
    return found


def tier_files(root: Path, tier: str) -> list[str]:
    """The test files a tier with no file named covers: every ``tests/test_*.py`` (``slow``: those that name the slow mark)."""
    names = sorted(f"tests/{p.name}" for p in (root / "tests").glob("test_*.py") if TEST_FILE.match(f"tests/{p.name}"))
    if tier != "slow":
        return names
    return [n for n in names if SLOW_MARK.search((root / n).read_text(encoding="utf-8", errors="replace"))]


def chunks(files: list[str]) -> list[list[str]]:
    """``files`` in the batches one shard may name (an empty list is one shard that runs the whole tier)."""
    return [files[i:i + MOST_FILES] for i in range(0, len(files), MOST_FILES)] or [[]]
