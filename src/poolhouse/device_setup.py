"""Set this device up to join a pool, the same one command on macOS, Linux, Windows and WSL.

    python -m poolhouse.device_setup [--dry-run] [--wait SECONDS]

It lists every change this device needs, makes them,
and ends with READY, or NOT READY and the one fix. Per platform: Windows and WSL get inbound firewall rules (only where the shell is
already an administrator's; otherwise that is the one step left for last, printed as the exact command, since nothing here raises an
administrator prompt and every step that needs none is done first) and WSL gets
mirrored networking, which is a line in the Windows user's .wslconfig that this never writes (it says what to add; where the line is there already
WSL restarts, which ends this session, so run the same command again); every platform gets the node (a binary already
present, else a cargo build; this never installs Rust), started with its network on, then the join check.
Rerunning changes nothing that is already right. No secret is printed.
"""

from __future__ import annotations

import contextlib
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from poolhouse import device_host, node_binary, node_join, node_join_check, runtime
from poolhouse.command import Group, flag
from poolhouse.log import say, warn
from poolhouse.node_launch import default_state

SECTION = "[wsl2]"
SETTING = "networkingMode"
WANTED = "mirrored"
WSL_FIX = ("add networkingMode=mirrored under [wsl2] in the Windows user's %UserProfile%\\.wslconfig (Poolhouse never writes that file), "
           "run `wsl --shutdown`, then run this again")
RUST_FIX = "Rust is not installed here, and Poolhouse never installs it: install it from https://rustup.rs, then run this again"
OFFSITE_DIRECTORIES = ("bundle", "dist")


def is_mirrored(text: str) -> bool:
    """Whether ``text`` of a .wslconfig sets `networkingMode=mirrored` under [wsl2]."""
    inside = False
    for line in text.splitlines():
        if line.strip().startswith("["):
            inside = line.strip().lower() == SECTION
            continue
        key, _, value = line.partition("=")
        if inside and key.strip().lower() == SETTING.lower():
            return value.strip().lower() == WANTED
    return False


@dataclass(frozen=True)
class Source:
    """Where the node binary comes from: `runtime`, `found`, `build` (cargo is here) or `missing` (it is not)."""
    kind: str
    path: str = ""


def node_source(repo: Path, *, selected: Path | None, cargo: str | None) -> Source:
    """The first of: the selected runtime's node, a release binary already in the repository, a cargo build; else Rust is missing."""
    if selected is not None and node_binary.location(selected).is_file():
        return Source("runtime", str(node_binary.location(selected)))
    for folder in (repo / "app" / "target" / "release", *(repo / name for name in OFFSITE_DIRECTORIES)):
        if (folder / node_binary.name()).is_file():
            return Source("found", str(folder / node_binary.name()))
    return Source("build") if cargo else Source("missing")


@dataclass(frozen=True)
class Needs:
    """What this device lacks: the kind of machine, its WSL networking mode, the .wslconfig setting, firewall rules, a node."""
    kind: str
    mode: str
    mirrored_set: bool
    firewall_missing: bool
    source: Source

    @property
    def restart_wsl(self) -> bool:
        return self.kind == "wsl" and self.mode == "nat" and self.mirrored_set

    @property
    def config_missing(self) -> bool:
        return self.kind == "wsl" and self.mode == "nat" and not self.mirrored_set


def plan(needs: Needs, *, port: int = node_join.DEFAULT_PORT, beacon: int = node_join.DEFAULT_BEACON_PORT) -> list[str]:
    """Each change the setup will make on this device, one line each, or the one it stops at."""
    steps = []
    if needs.firewall_missing:
        steps.append(f"add Windows inbound allow rules for TCP {port} and UDP {beacon} (only where this shell is already an administrator's; otherwise done last: the exact command is printed)")
    if needs.config_missing:
        steps.append(f"stop: {WSL_FIX}")
        return steps
    if needs.restart_wsl:
        steps.append("restart WSL (mirrored networking takes effect then), which ends this session; run the same command again afterwards")
        return steps
    steps.append({"runtime": "use the node of the selected runtime", "found": f"use the node binary at {needs.source.path}",
                  "build": "build the node with cargo (a few minutes)",
                  "missing": f"stop: {RUST_FIX}"}[needs.source.kind])
    if needs.source.kind != "missing":
        steps.append(f"start the node with its network on (TCP {port}, UDP discovery {beacon}), and run the join check")
    return steps


def survey(repo: Path) -> Needs:
    """Look at this machine and say what it lacks."""
    kind = device_host.current_kind()
    windows = kind in ("windows", "wsl")
    mode = node_join_check.wsl_mode(node_join_check.route_address()) if kind == "wsl" else "mirrored"
    config = device_host.wslconfig_path(kind) if kind == "wsl" else None
    mirrored = config is not None and config.is_file() and is_mirrored(config.read_text(encoding="utf-8"))
    return Needs(kind, mode, mirrored, windows and device_host.firewall_missing(), node_source(repo, selected=runtime.selection_prefix(), cargo=shutil.which("cargo")))


def announce(steps: list[str]) -> None:
    """Show the steps before they are made. Nothing is asked and nothing waits."""
    say("This will change on this device:\n" + "\n".join(f"  - {s}" for s in steps))


@dataclass(frozen=True)
class Prepared:
    """What preparing left: ``restarting`` when WSL had to restart, ``admin`` the one step only an administrator can do, with its exact command."""
    restarting: bool = False
    admin: str = ""


def administrator_step() -> str:
    """The firewall rules as the one step that waits for an administrator: what it is and the exact script to run once in an administrator PowerShell."""
    return f"the inbound rules need an administrator, and nothing here asks for one: run this once in an administrator PowerShell: {device_host.rules_script()}"


def prepare(needs: Needs) -> Prepared:
    """Do the Windows-side changes a non-administrator shell may make. Rules it may not add are no reason to stop: every other step goes on
    and the rules come back as ``admin``, the last thing said. WSL needing its restart is ``restarting``."""
    admin = ""
    if needs.firewall_missing:
        with contextlib.suppress(PermissionError):
            device_host.add_firewall()
        if device_host.firewall_missing():
            admin = administrator_step()
    if needs.config_missing:
        raise node_join.PoolError(f"{WSL_FIX}{f'; and {admin}' if admin else ''}")
    if needs.restart_wsl:
        say("Restarting WSL; run the same command again afterwards.")
        device_host.restart_wsl()
        return Prepared(restarting=True, admin=admin)
    return Prepared(admin=admin)


def binary_of(needs: Needs, repo: Path) -> Path | None:
    """The node binary to pin for this device: the selected runtime's or one found in the repository; None where the join check builds it."""
    if needs.source.kind == "missing":
        raise node_join.PoolError(RUST_FIX)
    if needs.source.kind == "build":
        return None  # the join check builds it and chooses it (`node_launch.provide`)
    return Path(needs.source.path)


def closing(check: node_join_check.Check, ok: bool, admin: str) -> str:
    """The last lines: how the walk ended, and, when the one administrator's step is still open, that step last with its exact command."""
    if not admin:
        return node_join_check.summary(check)
    if ok:
        return f"Every step that needs no administrator is done and works. NOT READY until this is done: {admin}"
    return f"{node_join_check.summary(check)}\nAnd one step is an administrator's: {admin}"


def _setup(a) -> int:
    repo = Path(__file__).resolve().parents[2]
    try:
        needs = survey(repo)
        steps = plan(needs)
        if a.dry_run:
            say("\n".join(f"  - {s}" for s in steps))
            return 0
        announce(steps)
        done = prepare(needs)
        if done.restarting:
            return 0
        check = node_join_check.Check(state=default_state(), port=node_join.DEFAULT_PORT, beacon_port=node_join.DEFAULT_BEACON_PORT,
                                      wait_s=a.wait, binary=binary_of(needs, repo))
        node_join.consent(check.port, check.beacon_port)
        ok = node_join_check.walk(check)
        say(closing(check, ok, done.admin))
        return 0 if ok and not done.admin else 1
    except OSError as exc:
        warn(f"device-setup: NOT READY. {exc}")
        return 1


GROUP = Group("poolhouse.device_setup", "Set this device up to join a pool: the same command on macOS, Linux, Windows and WSL.", run=_setup, options=[
    flag("--dry-run", action="store_true", help="list the changes and make none"),
    flag("--wait", type=float, default=90.0, help="seconds to wait for another device at each step that needs it"),
])

main = GROUP.run


if __name__ == "__main__":
    sys.exit(main())
