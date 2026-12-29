"""The seam between a policy and an operating system's sandbox: what a backend answers, and how
one is chosen."""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from poolhouse.sandbox.policy import Policy, PolicyError

__all__ = ["CUT_REFUSAL_LOG", "CUT_UNTRACED_LOG", "LOST_REFUSAL_LOG", "NO_REFUSAL_LOG", "SILENT_REFUSAL_LOG",
           "UNPARSED_REFUSAL_LOG", "UNREPORTED_FAILURE_LOG", "Availability", "Backend", "Exposure", "SandboxUnavailable", "Wrapped",
           "program_of"]

NO_REFUSAL_LOG = "this backend keeps no refusal log"
LOST_REFUSAL_LOG = "the refusal log could not be read"
CUT_REFUSAL_LOG = "a refusal report of a process of this run was cut off by the kernel"
CUT_UNTRACED_LOG = "a refusal report was cut off by the kernel and could not be traced to a process of another run"
SILENT_REFUSAL_LOG = "the command failed with \"Operation not permitted\" and no refusal report of it reached the log"
UNPARSED_REFUSAL_LOG = "a refusal report of this run could not be read"
UNREPORTED_FAILURE_LOG = "the command failed and the refusal log carried no report of it"


class SandboxUnavailable(RuntimeError):
    """No sandbox can hold this policy here, and running without one was not chosen."""


@dataclass(frozen=True, slots=True)
class Exposure:
    """A fact a confined process can still learn on a platform whose mechanism cannot hide it without breaking the tools the process
    runs (docs/design-isolated-launcher.md, 5.7). It names what stays visible, and the system names and files that carry it: the
    same constants the backend grants, so the declaration cannot drift from the grant."""

    id: str
    platform: str
    what: str
    sysctls: tuple[str, ...] = ()
    sysctl_prefixes: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Availability:
    """Whether a backend can run here, and the sentence saying why not."""

    ok: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Wrapped:
    """The argv that runs the command inside the sandbox, and what a run reads back."""

    argv: list[str]
    tag: str = ""
    notes: tuple[str, ...] = field(default_factory=tuple)


class Backend(Protocol):
    """One way of confining a process: ``wrap`` turns a command and a policy into the command
    that runs it confined, ``watch`` readies the backend to report refusals before the command
    starts, ``started`` says which process the run started as (that process runs nothing until it returns,
    and one that raises ends the run before the command has run), ``denials`` reads back what the sandbox
    refused (None when it cannot be known), ``unreadable`` says why it could not be known and ``finish``
    says the run has ended."""

    name: str
    confines_network: bool
    """Whether a box of this backend can be kept from the network: what a job of another device needs."""

    def available(self) -> Availability: ...

    def wrap(self, argv: Sequence[str], policy: Policy) -> Wrapped: ...

    def watch(self, tag: str) -> None: ...

    def started(self, tag: str, pid: int) -> None: ...

    def denials(self, tag: str, since: float) -> list[dict[str, str]] | None: ...

    def unreadable(self, tag: str) -> str: ...

    def finish(self, tag: str) -> None: ...


def program_of(argv: Sequence[str], env_path: str) -> str:
    """The absolute path ``argv[0]`` runs as, searched along ``env_path`` when it has no slash."""
    if not argv or not argv[0]:
        raise PolicyError("no command to run")
    first = argv[0]
    if "/" in first:
        if not first.startswith("/"):
            raise PolicyError(f"command {first!r} is not an absolute path")
        found = first
    else:
        found = shutil.which(first, path=env_path) or ""
        if not found:
            raise PolicyError(f"command {first!r} is not on PATH={env_path!r}")
    return found
