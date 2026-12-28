"""Build a runtime from one commit, verify it, select it, recover from a broken selection and roll back.

This is the local layer of the deploy: a `Plan` goes in and an `Outcome` comes out. It knows nothing of sessions, the
board, authority or the node, so it runs on a machine that has none of them. The one lock it takes is the OS lock
`deploy.lock`; launchers and command bridges are planned, snapshotted and written under it. What may be built is decided
by `runtime_source.admit` and `runtime_trust.primary_for`, and what may be selected by `runtime.verify`. A failed build is
recorded for `runtime status` and never stops the next attempt. `runtime_cli` is the boundary that attributes the command,
tells the board and moves the node (`tests/test_runtime_layering.py`).
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import dataclass
from pathlib import Path

from poolhouse import (
    node_build,
    runtime,
    runtime_bridges,
    runtime_git,
    runtime_identity,
    runtime_launchers,
    runtime_store,
)
from poolhouse.fleet import runtime_wheel
from poolhouse.fleet.environment import Environment
from poolhouse.lock import Busy, only_one
from poolhouse.runtime_source import (
    FLOOR,
    DeployError as DeployError,
    Reviewed,
    admit,
    floor_of,
    parse_epoch,
    resolve_commit,
)

BUILD_TIMEOUT = 1800.0
SMOKE_TIMEOUT = 60.0
IDENTITY_RETRY_S = 600.0
"""Seconds a failed attempt to run the selected runtime as Poolhouse is not repeated (it may ask the keychain for a certificate)."""
HOOKS = ("claude-session-start", "claude-session-end", "claude-subagent-start", "claude-subagent-stop")
FAULTS = ("Traceback", "ModuleNotFoundError", "No module named", "ImportError")
FAILURES = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


RECOVERABLE = (*FAILURES, DeployError)


@dataclass(frozen=True, slots=True)
class Plan:
    """What to deploy: the source checkout, the commit built from it, the launcher directory (or None) and the epoch floor.

    `agent` is the label recorded in the tree's creation record; `queue_s` is how long to wait for a deploy that is
    already running before reporting `busy`.
    """

    checkout: Path
    commit: str
    launchers: Path | None
    floor: int = 0
    timeout: float = BUILD_TIMEOUT
    agent: str = ""
    allow_unmerged: bool | Reviewed = False
    automatic_from: tuple[str, ...] | None = None
    boundary_wait_s: float = 0.0
    queue_s: float = 0.0
    release: Callable[[Path, str], AbstractContextManager] = lambda _directory, _commit: nullcontext()
    """Held around the swap of the installed launchers, with their directory and the new commit: frees one a running host holds."""


class Superseded(DeployError):
    """An automatic refresh no longer owns the selection it observed."""


def automatic_selection() -> tuple[str, ...]:
    """Snapshot the fully verified runtime an automatic refresh may advance."""
    chosen = runtime.available()
    return (str(chosen.prefix), chosen.commit, chosen.version, chosen.identity, str(runtime_store.epoch_of(chosen.prefix))) if chosen else ()


def _automatic(plan: Plan) -> None:
    if plan.automatic_from is None:
        return
    current = automatic_selection()
    if (not current or current != plan.automatic_from
            or resolve_commit(plan.checkout) != plan.commit
            or runtime_git.git(plan.checkout, "merge-base", current[1], plan.commit, check=False) != current[1]):
        raise Superseded("automatic refresh was superseded; the selected runtime was preserved")


@dataclass(frozen=True, slots=True)
class Outcome:
    """What an ensure, recover or rollback did."""

    action: str
    commit: str = ""
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.action != "failed"


Builder = Callable[[Plan, Path, Path], runtime.Runtime]


def source_epoch(source: Path) -> int:
    """The runtime epoch a built source tree declares."""
    path = source / FLOOR
    return parse_epoch(path.read_text(encoding="utf-8")) if path.is_file() else 0


def host_python() -> Path:
    """The Python that builds runtime environments."""
    found = Environment(runtime.directory() / "bootstrap").host_python()
    if found is None:
        raise OSError("install Python 3.13 to prepare an isolated runtime")
    return runtime_identity.unbound(found)


def build(plan: Plan, stage: Path, prefix: Path) -> runtime.Runtime:
    """Build the plan's commit into a new immutable runtime tree at `prefix`."""
    creator = runtime_store.creator_record(plan.agent, "ensure")
    target = runtime_wheel.Target(prefix, creator, host_python())
    built = runtime_wheel.build(plan.checkout, plan.commit, stage, timeout=plan.timeout, target=target)
    try:
        runtime_identity.adopt(built)
        node_build.add_to(built, stage / "source", plan.commit, timeout=plan.timeout)
    except RECOVERABLE:
        runtime_store.discard(built.prefix)
        raise
    return built


def _clean_environment(home: Path, bin_dir: Path) -> dict[str, str]:
    kept = {key: value for key, value in runtime.environment().items()
            if not key.startswith(("POOLHOUSE_", "POOLHOUSE_")) and key not in {"CLAUDE_ENV_FILE", "CLAUDE_CONFIG_DIR"}}
    return {**kept, "HOME": str(home), "POOLHOUSE_HOME": str(home / "state"),
            "POOLHOUSE_NONINTERACTIVE": "1", "POOLHOUSE_RUNTIME_ENSURE": "off",
            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}


def smoke(chosen: runtime.Runtime, source: Path, stage: Path) -> None:
    """Import the runtime under -I, run its CLI help and the Claude hooks against a temporary state root."""
    runtime.verify(chosen)
    home, bin_dir = stage / "smoke-home", stage / "smoke-bin"
    home.mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    runtime_launchers.install(bin_dir, chosen, follow_selection=False)
    env = _clean_environment(home, bin_dir)
    front = bin_dir / ("poolhouse.exe" if os.name == "nt" else "poolhouse")
    done = subprocess.run([str(front), "workspace", "--help"], capture_output=True, text=True,
                          timeout=SMOKE_TIMEOUT, env=env, cwd=home)
    if done.returncode or not done.stdout.strip():
        raise DeployError(f"poolhouse workspace --help exited {done.returncode}: {done.stderr.strip()[-300:]}")
    event = json.dumps({"session_id": "runtime-smoke", "cwd": str(home), "model": "runtime-smoke",
                        "agent_id": "smoke", "agent_type": "smoke", "description": "runtime smoke"})
    for name in HOOKS:
        script = source / "scripts" / "hooks" / name
        if not script.is_file():
            continue
        done = subprocess.run([str(chosen.python), str(script)], input=event, capture_output=True, text=True,
                              timeout=SMOKE_TIMEOUT, env={**env, "CLAUDE_PROJECT_DIR": str(source)}, cwd=home)
        if done.returncode or any(fault in done.stderr for fault in FAULTS):
            raise DeployError(f"hook {name} exited {done.returncode}: {done.stderr.strip()[-300:]}")


def _note(update: dict) -> None:
    with suppress(OSError):
        runtime_store.write_state(update)


def _record(plan: Plan) -> None:
    _note({"checkout": str(plan.checkout), "launchers": str(plan.launchers) if plan.launchers else None})


def switch(chosen: runtime.Runtime, plan: Plan) -> None:
    """Prepare owned commands and atomically publish the selected runtime; the caller holds the deploy lock."""
    with runtime_git.crossing(plan.checkout, note="runtime cutover"):
        _automatic(plan)
        admit(plan.checkout, chosen.commit, allow_unmerged=plan.allow_unmerged if chosen.commit == plan.commit else False)
        floor = max(plan.floor, floor_of(plan.checkout, resolve_commit(plan.checkout)))
        if runtime_store.epoch_of(chosen.prefix) < floor:
            raise DeployError(f"runtime epoch is below the source floor {floor}")
        expected = runtime_bridges.planned(plan.checkout, chosen.commit, plan.launchers)
        if expected:
            runtime.verify(chosen)
            if runtime_launchers.entrypoints(chosen) != runtime_bridges.declared(plan.checkout, chosen.commit):
                raise DeployError("runtime command metadata does not match the reviewed source")
        installed = plan.launchers is not None and plan.launchers == runtime_launchers.directory()
        with plan.release(plan.launchers, chosen.commit) if installed else nullcontext():
            original = _snapshot(plan.launchers)
            bridges = runtime_bridges.snapshot(expected)
            published = False
            try:
                runtime_identity.adopt(chosen)
                if plan.launchers is not None:
                    if plan.launchers == runtime_launchers.directory():
                        runtime.plain(plan.launchers)
                        plan.launchers.mkdir(mode=0o700, parents=True, exist_ok=True)
                        runtime.protect(plan.launchers)  # on Windows the mode above is not enough: it grants the system and administrators too
                        runtime._owned(plan.launchers)
                    runtime_launchers.install(plan.launchers, chosen, follow_selection=plan.launchers == runtime_launchers.directory())
                runtime_bridges.install(expected, bridges)
                _automatic(plan)
                runtime.publish(chosen)
                published = True
                _record(plan)
            finally:
                if not published:
                    try:
                        _restore(plan.launchers, original)
                    finally:
                        runtime_bridges.restore(bridges, expected)


def _snapshot(directory: Path | None) -> dict[Path, tuple[bytes, int]]:
    """The bytes and mode of every console launcher in a directory."""
    if directory is None:
        return {}
    return {path: (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
            for path in directory.glob("poolhouse*") if path.is_file() and not path.is_symlink()}


def _restore(directory: Path | None, original: dict[Path, tuple[bytes, int]]) -> None:
    """Put the snapshotted launchers back and remove console launchers that were not there."""
    if directory is None:
        return
    with suppress(OSError):
        changes: dict[Path, Path | None] = {path: None for path in directory.glob("poolhouse*")
                                            if path not in original and path.is_file() and not path.is_symlink()}
        try:
            for path, (data, mode) in original.items():
                temporary = changes[path] = runtime_launchers.staging(directory)
                temporary.write_bytes(data)
                temporary.chmod(mode)
            runtime_launchers.replace_files(changes)
        finally:
            for temporary in changes.values():
                if temporary is not None:
                    temporary.unlink(missing_ok=True)


def build_and_switch(plan: Plan, builder: Builder = build) -> runtime.Runtime:
    """Build, smoke and select the plan's commit; a failure before the selection keeps the previous runtime."""
    prefix = runtime.directory() / plan.commit / uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="poolhouse-runtime-") as temporary:
        stage = Path(temporary).resolve()
        built, published, deferred = builder(plan, stage, prefix), False, False
        try:
            runtime_store.mark_created(built.prefix, plan.agent, "ensure")
            if built.commit != plan.commit:
                raise DeployError(f"built {built.commit}, expected {plan.commit}")
            smoke(built, stage / "source", stage)
            epoch = source_epoch(stage / "source")
            if epoch < plan.floor:
                raise DeployError(f"built epoch {epoch} is below the floor {plan.floor}")
            runtime_store.mark_verified(built, epoch, node_build.mark(built.prefix))
            try:
                switch(built, plan)
            except Busy:
                deferred = True
                raise
            published = True
        finally:
            if not published and not deferred:
                runtime_store.discard(built.prefix)
        return built


def acceptable(plan: Plan, chosen: runtime.Runtime) -> bool:
    """Whether a runtime is not rejected and carries at least the plan's epoch floor."""
    return not runtime_store.rejected(chosen.prefix) and runtime_store.epoch_of(chosen.prefix) >= plan.floor


def healthy(plan: Plan) -> runtime.Runtime | None:
    """The selected runtime when it verifies and meets the floor, else None."""
    chosen = runtime.available()
    return chosen if chosen is not None and acceptable(plan, chosen) else None


def fallback(plan: Plan) -> runtime.Runtime | None:
    """The newest verified runtime that still verifies and meets the floor."""
    held = runtime_store.read_state().get("held")
    held = held.get("commit") if isinstance(held, dict) else None
    ranked = sorted(runtime_store.candidates(), key=lambda candidate: candidate.commit == held)
    for candidate in ranked:
        if runtime_store.epoch_of(candidate.prefix) < plan.floor:
            continue
        try:
            return runtime.verify(candidate)
        except FAILURES:
            continue
    return None


def settled(plan: Plan) -> str:
    """"current" or "held" when the selection file names an intact tree that needs no build, else empty; runs nothing."""
    row = runtime_store.selection()
    prefix = Path(str(row.get("prefix", "")))
    if not runtime_store.intact(prefix) or runtime_store.epoch_of(prefix) < plan.floor:
        return ""
    if row.get("commit") == plan.commit:
        return "current"
    held = runtime_store.read_state().get("held")
    return "held" if isinstance(held, dict) and held.get("commit") == plan.commit else ""


def current(plan: Plan) -> bool:
    """Whether the selection file already names this commit's intact tree."""
    return settled(plan) == "current"


def _reject_below_floor(plan: Plan, keep: Path) -> None:
    for candidate in runtime_store.candidates():
        if candidate.prefix != keep and runtime_store.epoch_of(candidate.prefix) < plan.floor:
            runtime_store.reject(candidate.prefix, "below the source checkout's runtime floor")


def prepare_root() -> Path:
    root = runtime.directory()
    if not root.exists():
        root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        root.mkdir(mode=0o700)
        runtime.protect(root)
    return root


def ensure(plan: Plan, *, force: bool = False, builder: Builder = build) -> Outcome:
    """Make the plan's commit the selected runtime, recovering a broken selection first."""
    state = "" if force else settled(plan)
    if state:
        held = runtime_store.read_state().get("held") or {}
        return Outcome(state, plan.commit, "; ".join(filter(None, [str(held.get("reason", "")) if state == "held" else "", *_selection_identity(plan)])))
    root = prepare_root()
    try:
        if plan.boundary_wait_s > 0:
            runtime_git.until_free(plan.checkout, plan.boundary_wait_s)
        with only_one(root / "deploy.lock", wait=plan.queue_s > 0, timeout=plan.queue_s, note="ensure"):
            _automatic(plan)
            return _ensured(plan, force, builder)
    except Superseded as exc:
        return Outcome("superseded", plan.commit, str(exc))
    except Busy as exc:
        return Outcome("busy", plan.commit, str(exc))


def _recovered(plan: Plan) -> tuple[runtime.Runtime | None, list[str]]:
    chosen = healthy(plan)
    if chosen is not None:
        return chosen, []
    chosen = fallback(plan)
    if chosen is None:
        return None, []
    try:
        switch(chosen, plan)
    except RECOVERABLE as exc:
        return chosen, [f"could not select {chosen.commit[:7]}: {exc}"]
    return chosen, [f"selected {chosen.commit[:7]} in place of a broken selection"]


def binder(plan: Plan) -> str:
    """The one command that binds a runtime to the Poolhouse executable from the installed software: the launcher the plan installs."""
    return f"{plan.launchers / 'poolhouse' if plan.launchers is not None else 'poolhouse'} runtime ensure"


def _identity(chosen: runtime.Runtime, plan: Plan) -> list[str]:
    """What it took to make the selected runtime run as Poolhouse, or why it cannot (here, or because this process is not the
    installed software and says so); a failure never takes a working runtime down."""
    try:
        done = runtime_identity.adopt(chosen)
    except runtime_identity.IdentityError as exc:
        _note({"identity_failure": {"commit": chosen.commit, "at": time.time(), "detail": str(exc)[-1000:]}})
        return [f"not running as Poolhouse: {exc}"]
    _note({"identity_failure": None})
    note = done or runtime_identity.unbound_note(chosen, binder(plan))
    return [note] if note else []


def _selection_identity(plan: Plan) -> list[str]:
    """`_identity` for the selected runtime, which costs a start of the interpreter only while it does not run as Poolhouse yet."""
    row = runtime_store.selection()
    prefix = Path(str(row.get("prefix", "")))
    if not runtime_identity.applies():
        chosen = runtime.available()
        return [note] if chosen is not None and (note := runtime_identity.unbound_note(chosen, binder(plan))) else []
    if runtime_identity.bound(prefix, runtime.identity()):
        return []
    failure = runtime_store.read_state().get("identity_failure")
    if isinstance(failure, dict) and time.time() - float(failure.get("at", 0.0)) < IDENTITY_RETRY_S:
        return [f"not running as Poolhouse: {failure.get('detail', '')} (tried again after {IDENTITY_RETRY_S:.0f}s)"]
    chosen = runtime.available()
    return _identity(chosen, plan) if chosen is not None else []


def _ensured(plan: Plan, force: bool, builder: Builder) -> Outcome:
    chosen, steps = (healthy(plan), []) if plan.automatic_from is not None else _recovered(plan)
    held = runtime_store.read_state().get("held")
    if not force and chosen is not None and chosen.commit == plan.commit:
        runtime_store.collect({chosen.prefix})
        return Outcome("recovered" if steps else "current", plan.commit, "; ".join([*steps, *_identity(chosen, plan)]))
    if not force and chosen is not None and isinstance(held, dict) and held.get("commit") == plan.commit:
        return Outcome("recovered" if steps else "held", plan.commit, "; ".join([*steps, str(held.get("reason", ""))]))
    try:
        built = build_and_switch(plan, builder)
    except Superseded as exc:
        return Outcome("superseded", plan.commit, str(exc))
    except RECOVERABLE as exc:
        _note({"last_failure": {"commit": plan.commit, "at": time.time(), "detail": str(exc)[-1000:]}})
        return Outcome("recovered" if steps else "failed", plan.commit, "; ".join([*steps, f"build failed: {exc}"])[-1500:])
    _note({"last_failure": None, "held": None, "last_success": {"commit": plan.commit, "at": time.time()}})
    _reject_below_floor(plan, built.prefix)
    runtime_store.collect({built.prefix, *([chosen.prefix] if chosen else [])})
    detail = [*steps, f"selected {built.prefix}", *([] if plan.launchers else ["launchers not updated"]),
              *filter(None, [runtime_identity.unbound_note(built, binder(plan))])]
    return Outcome("switched", plan.commit, "; ".join(detail))


def rollback(plan: Plan, to: str = "") -> Outcome:
    """Select an earlier verified runtime and hold the commit that was selected."""
    root = prepare_root()
    try:
        with only_one(root / "deploy.lock", wait=plan.queue_s > 0, timeout=plan.queue_s, note="rollback"):
            now = runtime_store.selection(root)
            target = next((c for c in runtime_store.candidates(root)
                           if str(c.prefix) != now.get("prefix") and (not to or c.commit.startswith(to))), None)
            if target is None:
                return Outcome("failed", detail="no earlier verified runtime to select")
            try:
                runtime.verify(target)
                switch(target, plan)
            except RECOVERABLE as exc:
                return Outcome("failed", target.commit, str(exc)[-500:])
            if now.get("commit"):
                _note({"held": {"commit": now["commit"], "reason": f"rolled back to {target.commit[:7]}"}})
            return Outcome("switched", target.commit, "; ".join(filter(None, [f"selected {target.prefix}", runtime_identity.unbound_note(target, binder(plan))])))
    except Busy as exc:
        return Outcome("busy", detail=str(exc))
