"""Which repository a runtime deploy may build from, who the caller is, and the audit record every deploy command leaves.

Nothing here refuses a command for lack of a person, a lead agent or a session: the commit and repository admission in
`runtime_source` and `primary_for` decide what is built, and the audit record says who asked. What the boundary asks of an
agent's session for a rollback or a reviewed deploy is `runtime_cli`'s, and this module imports none of it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from poolhouse import home, runtime_git, runtime_store
from poolhouse.activity import writer
from poolhouse.caller import is_terminal, marked
from poolhouse.runtime_source import DeployError, floor_of

KIND = "runtime.deploy"
DETAIL_LIMIT = 150
UNATTENDED_MARKER = "POOLHOUSE_NONINTERACTIVE"


def at_terminal() -> bool:
    """Whether stdin and stdout are terminals: a label on the audit record, never a condition of a command."""
    return is_terminal(sys.stdin) and is_terminal(sys.stdout)


def caller() -> str:
    """"person" at a terminal, "agent" when an agent harness started the process, else "unattended" (an installer, a login unit, CI)."""
    found = marked()
    if not found:
        return "person" if at_terminal() else "unattended"
    return "unattended" if found == UNATTENDED_MARKER else "agent"


def recorded_primary() -> Path | None:
    """The primary checkout of the source recorded by an earlier deploy, or None."""
    named = runtime_store.read_state().get("checkout")
    if not isinstance(named, str) or not named:
        return None
    try:
        return runtime_git.main_worktree(home.expand(named).resolve())
    except DeployError:
        return None


def primary_for(supplied: Path, *, deploying: bool = True) -> Path:
    """The primary checkout to deploy from: the recorded one when `supplied` is a worktree of it.

    With no source recorded, the first repository named is the source. Once one is recorded, only a process no agent
    started may name another repository.
    """
    recorded = recorded_primary()
    if recorded is not None and runtime_git.common_dir(supplied) == runtime_git.common_dir(recorded):
        return recorded
    if recorded is None or not deploying or not marked():
        return runtime_git.main_worktree(supplied)
    raise DeployError(f"{supplied} is not a worktree of the recorded repository {recorded}; another source repository is named from a terminal outside the agent")


def _git(primary: Path, *words: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(primary), *words], capture_output=True, text=True, timeout=60, env=runtime_git.environment())


def tip(primary: Path) -> str:
    """The commit the primary checkout's development branch points at."""
    if _git(primary, "symbolic-ref", "-q", "HEAD").returncode:
        raise DeployError(f"{primary} is on a detached HEAD; check out the development branch")
    done = _git(primary, "rev-parse", "HEAD")
    if done.returncode:
        raise DeployError(f"git rev-parse HEAD failed in {primary}: {done.stderr.strip()[:200]}")
    return done.stdout.strip()


def floor(primary: Path) -> int:
    """The runtime epoch floor declared at the development branch tip."""
    return floor_of(primary, tip(primary))


def ignore_redirects() -> list[str]:
    """Remove agent redirects; return only those that differ from the account's state root."""
    if not marked():
        return []
    names = [home.ROOT_ENV, home.CACHE_ENV, *home.OVERRIDES.values()]
    warnings = []
    for name in names:
        value = os.environ.pop(name, None)
        if not value:
            continue
        if name == home.ROOT_ENV:
            try:
                if home.expand(value).resolve() == home.account_roots()[0].resolve():
                    continue
            except (OSError, RuntimeError, ValueError):
                pass
        warnings.append(name)
    return warnings


def audit(command: str, commit: str, result: str, *, agent: str | None = None, detail: str = "") -> bool:
    """Append a sealed activity record for one deploy command, naming the caller; True when it was written. Never raises.

    `agent` is the authenticated agent behind the command, "" for an agent whose session cannot be authenticated (recorded as
    unavailable) and None for a command with no agent behind it, which is a person's at a terminal or the system's.
    """
    terminal = agent is None and at_terminal()
    actor = f"agent:{agent}" if agent else "agent:unavailable" if agent == "" else "person" if terminal else "system:runtime"
    return writer.record(KIND, actor=actor, subject=commit, outcome=result,
                         meta={"command": command, "agent": agent or "", "person": terminal, "caller": caller(),
                               "detail": detail[:DETAIL_LIMIT]})
