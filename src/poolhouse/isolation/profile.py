"""The profile of one confinement: the engine policy a launch runs under, and a digest of everything in it.

`build` turns a `Spec` and the grants in force into one `sandbox.Policy`: the stage and the agent home are writable (the stage is read-only
for `read-only` and for plan mode, and a session with a writable stage runs the programs in both), as is the session's own temporary folder,
the harness's install tree, the interpreter, the system toolchain, the derived toolchain folders and the granted reads are readable, and the
control names are frozen in the stage. On macOS the box is open (`sandbox.seatbelt_open`): it also reads and runs the installed tools and
everything of the system but the private trees, the shared temporary folder among them, reaches this machine's loopback except the model
server's port, and uses the GPU. On Linux it refuses
what it does not grant, and the network is the model bridge's port and the egress proxy's. In both no address is bound by the session (an
editing session serves on its window's ports, `isolation.ports`) and the unix sockets are those of writable trees on macOS, the session
bridge's, the window's and those of a harness's own server. The same object runs the harness and the probe of the proof, so what the proof
shows is what the harness gets (docs/design-isolated-launcher.md, 3.2, 5.2 and 8.1).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from poolhouse import home, safelaunch, secretpaths
from poolhouse.coding_workspace_state import CONTROL_PREFIXES
from poolhouse.isolation import toolchain
from poolhouse.isolation.grants import Grant
from poolhouse.isolation.spec import Spec
from poolhouse.isolation.toolchain import system_toolchain
from poolhouse.sandbox import Limits, Net, Policy
from poolhouse.sandbox.policies import SYSTEM_EXEC, SYSTEM_ROOT, interpreter_programs
from poolhouse.sandbox.run import fair_share

__all__ = ["Profile", "base_python", "build", "git_directory", "granted_reads", "interpreter_reads", "search_path"]

GIT_DIRECTORY = ".git"
"""The stage's git directory, which the launcher reads again after the run (its index names what is captured): a session reads it, so `git diff` and
`git status` work, and writes nothing in it, so a commit in the box fails."""
PERSONAL_PROGRAMS = (".cargo/bin", ".local/bin", ".bun/bin")
"""Folders of programs a package manager installs under the home folder, which a macOS box has at the end of its ``PATH``."""
WINDOWS_PROGRAMS = (r"PowerShell\7", "nodejs")
"""Folders of installed programs, on the system drive, that a Windows box has on its ``PATH``; every account reads them."""
PREFERENCES = {"codex": ("com.openai.codex",)}
"""The preference domains a harness reads on macOS (found by running it under the profile: Codex fails to start without its own domain, which it
reads for the settings an administrator manages), and no other."""

@dataclass(frozen=True, slots=True)
class Profile:
    """The policy, the directories it names, the grants it holds and the digest the probe echoes."""

    policy: Policy
    stage: str
    home: str
    path: tuple[str, ...]
    grants: tuple[Grant, ...]
    digest: str
    harness: str = ""
    interactive: bool = False
    read_only: bool = False
    python: str = ""
    """Windows: the interpreter the box reads and runs."""
    start: str = ""
    """A closed Windows box: where a process of it starts (`Spec.start`); empty for ``stage``."""

    def refuses_write(self, path: str) -> bool:
        """Whether this profile lets nothing write ``path`` (absolute): it is in no tree a session writes, in a private one that no tree it writes
        lies inside, or in one the profile freezes there. Links are followed, as the box follows them; a device is nobody's file."""
        real = os.path.realpath(path)
        if real.startswith("/dev/"):
            return False

        def folded(each: str) -> tuple[str, ...]:
            return tuple(secretpaths.fold(part) for part in Path(each).parts)

        def deepest(trees: Sequence[str]) -> int:
            """The depth of the longest of ``trees`` that holds the path; 0 when none does."""
            roots = (folded(os.path.realpath(tree)) for tree in trees)
            return max((len(root) for root in roots if folded(real)[:len(root)] == root), default=0)

        written = deepest(self.policy.write)
        return bool(deepest(self.policy.deny_write)) or not written or deepest(self.policy.private) > written


def base_python() -> str:
    """The interpreter the bridge client and the probe run with on Windows: the installed one and not a virtual environment's, whose launcher and
    whose packages a box is given nothing of (they are standard library only)."""
    return os.path.realpath(getattr(sys, "_base_executable", sys.executable))


def interpreter_reads() -> tuple[str, ...]:
    """The trees the interpreter that runs the bridge client and the probe reads: its own prefixes, and no more of Homebrew than the
    system toolchain already grants."""
    return tuple(sorted({os.path.realpath(sys.prefix), os.path.realpath(sys.base_prefix)}))


def git_directory() -> tuple[str, ...]:
    """The directory of a git a confined shell runs first: not Apple's `/usr/bin/git`, a selector that only hands on to another one."""
    found = safelaunch.which("git")
    real = os.path.realpath(found) if found else ""
    return (str(Path(real).parent),) if real and real != "/usr/bin/git" else ()


def _digest(policy: Policy, grants: Sequence[Grant], spec: Spec) -> str:
    """A digest of what the policy grants and of the grants in force. The environment contributes the names it sets and never a value,
    so a token the launcher minted is never in a digest."""
    body = {"harness": spec.harness, "name": policy.name, "read": policy.read, "write": policy.write, "exec": policy.exec,
            "net": [policy.net.mode.value, policy.net.ports, policy.net.accept, policy.net.refused], "env": sorted(policy.env), "strict": policy.strict,
            "open": policy.open, "private": policy.private,
            "preferences": policy.preferences, "user_records": policy.user_records,
            "deny_write": policy.deny_write, "unix_sockets": policy.unix_sockets, "unix_namespaces": policy.unix_namespaces, "closed": policy.closed,
            "signal_children": policy.signal_children, "read_metadata": policy.read_metadata, "read_files": policy.read_files,
            "limits": [policy.limits.processes, policy.limits.wall_seconds, policy.limits.cpu_seconds, policy.limits.file_bytes,
                       policy.limits.open_files], "gpu": policy.gpu,
            "grants": sorted(f"{grant.kind}:{grant.subject}:{grant.fingerprint}" for grant in grants)}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def granted_reads(grants: Sequence[Grant]) -> list[str]:
    """The trees ``grants`` let a session read: each folder granted for reading and what of each granted toolchain folder it reaches."""
    return [each for grant in grants if grant.kind in ("read", "toolchain")
            for each in (toolchain.reach(grant.subject) if grant.kind == "toolchain" else (grant.subject,))]


def build(spec: Spec, grants: Sequence[Grant] = (), env: Mapping[str, str] | None = None, limits: Limits | None = None) -> Profile:
    """The profile of ``spec`` with ``grants`` in force and ``env`` the whole environment the harness gets (`isolation.environment`). On macOS it
    is an open box (`Policy.open`): what a shell there could do is allowed, and the private trees, other processes, the network beyond loopback
    and the ways out are refused. Elsewhere it refuses what it does not grant."""
    opened = sys.platform == "darwin"
    if sys.platform == "win32":
        return _windows(spec, grants, env, limits)
    reads = granted_reads(grants)
    runs = [each for grant in grants if grant.kind == "toolchain" for each in toolchain.reach(grant.subject)]
    settings, linked = toolchain.system_settings()
    temporary = [spec.temp] if spec.temp else []
    writable = [spec.home, *temporary] if spec.read_only_stage else [spec.stage, spec.home, *temporary]
    own = () if spec.read_only_stage else (spec.stage, spec.home)
    """What an editing session runs of its own: the programs it wrote, a project's `scripts/test` among them. It already runs them through a shell
    or an interpreter, in this same box, so this reaches nothing new."""
    readable = [spec.stage, spec.install, *interpreter_reads(), *system_toolchain(), *git_directory(), *reads, *spec.environments,
                *([spec.patches] if spec.patches else []),
                *((*toolchain.installed().values(), *toolchain.interpreter_trees()) if opened else ())]
    ports = (spec.model_port, *([spec.proxy_port] if spec.proxy_port else []))
    net = Net.loopback(accept=spec.window, refused=tuple(set(spec.withheld) - {*ports, *spec.window})) if opened \
        else Net.only(*ports, accept=spec.window)
    policy = Policy(f"coding-{spec.harness}", read=tuple(dict.fromkeys(readable)), write=tuple(writable),
                    exec=tuple(dict.fromkeys([*SYSTEM_EXEC, *interpreter_programs(), spec.install, *system_toolchain(), *runs,
                                              *git_directory(), *spec.environments, *own])),
                    net=net, env=dict(env or {}), strict=True, signal_children=True, preferences=PREFERENCES.get(spec.harness, ()), user_records=True,
                    unix_sockets=tuple(each for each in (spec.session_socket, spec.window_socket) if each),
                    unix_namespaces=(spec.server,) if spec.server else (),
                    read_files=settings, read_metadata=linked,
                    deny_write=(*(str(Path(spec.stage) / name) for name in (*CONTROL_PREFIXES, GIT_DIRECTORY)), *spec.frozen),
                    limits=limits or Limits(wall_seconds=None, output_bytes=None, processes=fair_share()),
                    open=opened, private=(*toolchain.private_trees(), *toolchain.tool_credentials()) if opened else ())
    return Profile(policy, spec.stage, spec.home, search_path(spec, grants), tuple(grants), _digest(policy, grants, spec), spec.harness,
                   spec.interactive, spec.read_only_stage)


def _windows(spec: Spec, grants: Sequence[Grant], env: Mapping[str, str] | None, limits: Limits | None) -> Profile:
    """The profile of a Windows box (`sandbox.windows`): the same trees as elsewhere and, for a ``closed`` box, the model port of its own loopback
    alone; for the open box of a person's own launch the whole network, which it does not confine. No
    socket, since the session bridge is a pipe that grants the box itself. A control name is frozen where it exists."""
    reads = granted_reads(grants)
    runs = [each for grant in grants if grant.kind == "toolchain" for each in toolchain.reach(grant.subject)]
    writable = [spec.home] if spec.read_only_stage else [spec.stage, spec.home]
    python = spec.python or base_python()
    interpreter = str(Path(python).parent) if spec.closed else os.path.realpath(sys.base_prefix)
    git = _windows_git(spec)
    readable = [spec.stage, spec.install, interpreter, *git, *reads, *spec.environments, *([spec.patches] if spec.patches else [])]
    policy = Policy(f"coding-{spec.harness}", read=tuple(dict.fromkeys(readable)), write=tuple(writable),
                    exec=tuple(dict.fromkeys([*SYSTEM_EXEC, python, spec.install, *runs, *git])),
                    net=Net.only(spec.model_port) if spec.closed else Net.host(), env=dict(env or {}), identity=spec.identity,
                    closed=spec.closed, helper=spec.helper,
                    deny_write=tuple(each for each in (*(str(Path(spec.stage) / name) for name in (*CONTROL_PREFIXES, GIT_DIRECTORY)), *spec.frozen)
                                     if os.path.lexists(each)),
                    limits=limits or Limits(wall_seconds=None, output_bytes=None))
    return Profile(policy, spec.stage, spec.home, search_path(spec, grants), tuple(grants), _digest(policy, grants, spec), spec.harness,
                   spec.interactive, spec.read_only_stage, python, spec.start)


def _windows_git(spec: Spec) -> tuple[str, ...]:
    """The folder of the git a Windows box runs: in a closed box the one it reads (`Spec.git`)."""
    return (spec.git,) if spec.git else git_directory()


def search_path(spec: Spec, grants: Sequence[Grant] = ()) -> tuple[str, ...]:
    """The directories of ``PATH`` a session runs with: the agent home's shims, the programs of the project's environments, the git it runs,
    the programs of Homebrew and `/usr/local`, the system (whose `git`, `cc` and `python3` select the developer tools of the machine, as outside
    a box), each granted toolchain and, on macOS, the programs this account installed for itself (`PERSONAL_PROGRAMS`)."""
    if sys.platform == "win32":
        system = SYSTEM_ROOT
        programs = (Path(rf"{Path(system).drive}\Program Files") / each for each in WINDOWS_PROGRAMS)
        return tuple(dict.fromkeys((str(Path(spec.home) / "bin"), *_windows_git(spec), *((spec.node,) if spec.node else ()),
                                    rf"{system}\System32", system,
                                    rf"{system}\System32\WindowsPowerShell\v1.0", str(Path(spec.python or base_python()).parent),
                                    *(str(each) for each in programs if each.is_dir()),
                                    *(str(Path(grant.subject) / "bin") for grant in grants if grant.kind == "toolchain"))))
    own = (Path(each) / (".bin" if Path(each).name == "node_modules" else "bin") for each in spec.environments)
    person = (str(home.user_home() / each) for each in PERSONAL_PROGRAMS) if sys.platform == "darwin" else ()
    local = tuple(each for each in system_toolchain() if each.endswith("/bin"))
    return tuple(dict.fromkeys((str(Path(spec.home) / "bin"), *(str(each) for each in own if each.is_dir()), *git_directory(), *local, *SYSTEM_EXEC,
                                *(str(Path(grant.subject) / "bin") for grant in grants if grant.kind == "toolchain"),
                                *(os.path.realpath(each) for each in person if Path(each).is_dir()))))
