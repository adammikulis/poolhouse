"""Which repository a runtime deploy may build from, who the caller is, and the audit record every deploy command leaves.

Nothing here refuses a command for lack of a person, a lead agent or a session: the commit and repository admission in
`runtime_source` and `primary_for` decide what is built, and the audit record says who asked.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from poolhouse import home, person, runtime_git, runtime_store
from poolhouse.activity import writer
from poolhouse.runtime_source import DeployError, floor_of

KIND = "runtime.deploy"
DETAIL_LIMIT = 150
UNATTENDED_MARKER = "POOLHOUSE_NONINTERACTIVE"


def is_person() -> bool:
    """Whether stdin and stdout are terminals and no agent marker is set."""
    return not person.marked() and person.is_terminal(sys.stdin) and person.is_terminal(sys.stdout)


def caller() -> str:
    """"person" at a terminal, "agent" when an agent harness started the process, else "unattended" (an installer, a login unit, CI)."""
    found = person.marked()
    if not found:
        return "person" if is_person() else "unattended"
    return "unattended" if found == UNATTENDED_MARKER else "agent"


def common_dir(path: Path) -> Path:
    """The git directory shared by every worktree of the repository at `path`, read from files without running git."""
    link = path / ".git"
    if link.is_dir():
        return link.resolve()
    try:
        text = link.read_text(encoding="utf-8").strip() if link.is_file() else ""
    except (OSError, ValueError):
        text = ""
    if not text.startswith("gitdir:"):
        raise DeployError(f"{path} is not a git checkout")
    gitdir = Path(text.split(":", 1)[1].strip())
    gitdir = gitdir if gitdir.is_absolute() else path / gitdir
    pointer = gitdir / "commondir"
    if pointer.is_file():
        target = Path(pointer.read_text(encoding="utf-8").strip())
        gitdir = target if target.is_absolute() else gitdir / target
    return gitdir.resolve()


def main_worktree(path: Path) -> Path:
    """The primary checkout of the repository that holds `path`."""
    shared = common_dir(path)
    if shared.name != ".git":
        raise DeployError(f"{path} belongs to a repository with no primary checkout")
    return shared.parent


def recorded_primary() -> Path | None:
    """The primary checkout of the source recorded by an earlier deploy, or None."""
    named = runtime_store.read_state().get("checkout")
    if not isinstance(named, str) or not named:
        return None
    try:
        return main_worktree(home.expand(named).resolve())
    except DeployError:
        return None


def primary_for(supplied: Path, *, deploying: bool = True) -> Path:
    """The primary checkout to deploy from: the recorded one when `supplied` is a worktree of it.

    With no source recorded, the first repository named is the source. Once one is recorded, only a person at a
    terminal may name another repository.
    """
    recorded = recorded_primary()
    if recorded is not None and common_dir(supplied) == common_dir(recorded):
        return recorded
    if recorded is None or not deploying or is_person():
        return main_worktree(supplied)
    raise DeployError(f"{supplied} is not a worktree of the recorded repository {recorded}; only a person at a terminal may deploy another repository")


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
    """Remove the variables that move the state or cache root from an agent-started process; returns their names."""
    if not person.marked():
        return []
    names = [home.ROOT_ENV, home.CACHE_ENV, *home.OVERRIDES.values()]
    return [name for name in names if os.environ.pop(name, None)]


def audit(command: str, commit: str, result: str, *, agent: str = "", detail: str = "") -> bool:
    """Append a sealed activity record for one deploy command, naming the caller; True when it was written. Never raises."""
    return writer.record(KIND, actor=f"agent:{agent}" if agent else None, subject=commit, outcome=result,
                         meta={"command": command, "agent": agent, "person": is_person(), "caller": caller(),
                               "detail": detail[:DETAIL_LIMIT]})
