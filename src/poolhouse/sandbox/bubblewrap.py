"""Linux bubblewrap namespaces, native availability and policy arguments."""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import sysconfig
import threading
from collections.abc import Iterable, Sequence
from functools import lru_cache
from pathlib import Path

from poolhouse.platform import start_process, terminate_process_group
from poolhouse.sandbox import netforward, netrelay
from poolhouse.sandbox.backend import NO_REFUSAL_LOG, Availability, Exposure, Wrapped, program_of
from poolhouse.sandbox.confinement import MARKER
from poolhouse.sandbox.policy import NetMode, Policy, PolicyError, checked_path

__all__ = ["ACCOUNT_AND_HOST_FILES", "EXPOSURES", "FORWARDER", "SOCKETS", "Bubblewrap", "arguments", "forwarding"]

FORWARDER = "/run/poolhouse/netforward.py"
SOCKETS = "/run/poolhouse/net"
"""Where the confined process finds the forwarder of `poolhouse.sandbox.netforward` and the sockets of the parent's relay."""

ACCOUNT_AND_HOST_FILES = Exposure(
    "X3", "Linux", "the account and host files the namespace binds read-only, which the toolchain reads",
    paths=("/etc/ssl", "/etc/ld.so.cache", "/etc/resolv.conf", "/etc/hosts", "/etc/localtime", "/etc/passwd", "/etc/group"))
EXPOSURES = (ACCOUNT_AND_HOST_FILES,)
"""What a confined process learns that the namespace cannot hide: the profile binds exactly these files from the host's /etc and no
other, so one readable outside them is a deviation. The machine id, the DMI identifiers and the host's network interfaces are not among them (G13)."""
SYSTEM_READ = ("/usr", "/bin", "/sbin", "/lib", "/lib64", *ACCOUNT_AND_HOST_FILES.paths)
NAME_LOOKUP = ("/etc/resolv.conf", "/etc/hosts")
"""The host's files for resolving names; a policy with no network resolves nothing and does not get them."""


def _interpreter() -> tuple[str, list[str], list[str]]:
    """The Python that runs the forwarder inside the namespace: it, and the trees it needs read-only (itself, its standard library and,
    for a shared build, its library), and the directories of installed packages inside those trees, which are hidden."""
    executable = os.path.realpath(sys.executable)
    trees = {executable, *(os.path.realpath(sysconfig.get_path(key)) for key in ("stdlib", "platstdlib"))}
    library = Path(sysconfig.get_config_var("LIBDIR") or "/") / (sysconfig.get_config_var("LDLIBRARY") or "")
    if sysconfig.get_config_var("Py_ENABLE_SHARED") and library.is_file():
        trees.add(os.path.realpath(library))
    hidden = [str(Path(tree) / "site-packages") for tree in sorted(trees) if (Path(tree) / "site-packages").is_dir()]
    return executable, sorted(trees), hidden


def forwarding(policy: Policy) -> list[str]:
    """The command that precedes the confined one when the policy names ports: the forwarder, which listens on those ports of the
    namespace's loopback and carries each connection to the parent's socket for it. Empty when the policy names none."""
    if policy.net.mode != NetMode.PORTS:
        return []
    return [_interpreter()[0], "-I", "-S", FORWARDER, SOCKETS, ",".join(map(str, policy.net.ports)), "--"]


def _within(path: str, trees: Iterable[str]) -> bool:
    return any(path == tree or path.startswith(tree.rstrip("/") + "/") for tree in trees)


def _links(program: str, bound: Iterable[str]) -> list[str]:
    """The binds that make a program named by a symlink (a virtual environment's interpreter) resolve inside the namespace. The link, and each
    link on the way to what it names, leads to a path of the host's, which the namespace has only where something was bound at it: a name that
    is itself a link (an alias of a versioned folder) and lies outside the ``bound`` trees is bound to what it resolves to, shallowest first, so
    the chain ends at the program."""
    out: list[str] = []
    made: set[str] = set()
    at = program
    for _ in range(40):
        if not os.path.islink(at):
            break
        at = os.path.normpath(os.path.join(os.path.dirname(at), os.readlink(at)))
        for step in (*reversed(Path(at).parents), Path(at)):
            name = str(step)
            if name not in made and os.path.islink(name) and not _within(name, bound):
                made.add(name)
                out += ["--ro-bind", os.path.realpath(name), name]
    return out


def _protected(policy: Policy) -> tuple[list[str], list[str]]:
    """The binds that hold the policy's protected paths, which come after the binds of the trees that hold them, in two parts. A path
    in a writable tree is bound read-only over itself (a name that does not exist over the null device, which makes an empty read-only
    placeholder in the tree, so the name cannot be created); a path to hide is covered by an empty read-only tree or by the null
    device. Nothing below such a path can be written, created, renamed or removed. The first part binds every directory between the
    writable tree and a deeper protected path over itself, shallowest first: it stays writable, and as a mount point it cannot be
    renamed or removed, so the protected name cannot be made again beside the frozen one. Below a name that does not exist, that name
    is the one held.

    The order of the second part is what keeps a hidden path hidden: a bind takes its source from the host, so one made over or below
    a hidden path would show it again. Frozen paths come first, then the hidden ones, parents before what is below them, and nothing
    is mounted below a hidden tree. A name that does not exist below a frozen tree takes no mount: nothing can be made there."""
    writable = (*policy.write, *([policy.cache] if policy.cache else []))
    hidden, above, held = set(policy.deny_read), set(), {}
    for path in dict.fromkeys((*policy.deny_read, *policy.deny_write)):
        holders = [root for root in writable if path == root or path.startswith(root + "/")]
        if not holders and not (path in hidden and os.path.lexists(path)):
            continue  # not writable here, and nothing of it to hide
        if holders:
            top = Path(min(holders, key=len))
            parts = Path(path).relative_to(top).parts
            for depth in range(1, len(parts)):
                step = str(top.joinpath(*parts[:depth]))
                if not os.path.lexists(step):
                    path = step
                    break
                above.add(step)
        if not os.path.lexists(path):
            held[path] = (False, ["--ro-bind", os.devnull, path])
        elif path in hidden and Path(path).is_dir():
            held[path] = (True, ["--tmpfs", path, "--remount-ro", path])
        else:
            held[path] = (path in hidden, ["--ro-bind", os.devnull if path in hidden else path, path])
    frozen: list[str] = []
    for path, (_, words) in sorted(held.items(), key=lambda item: (item[1][0], item[0])):  # a parent sorts before what is below it
        over = [held[str(parent)][0] for parent in Path(path).parents if str(parent) in held]
        if not (any(over) or (over and not os.path.lexists(path))):
            frozen += words
    mounted = [word for step in sorted(above) for word in ("--bind", step, step)]
    return mounted, frozen


def arguments(policy: Policy, program: str, relay: str = "") -> list[str]:
    """The bwrap options for ``policy``: a new namespace for everything, the network included (only the namespace's own loopback
    exists, and the ports a policy names are carried in from ``relay``, the parent's directory of sockets), no further user
    namespace and no capability, the allow-listed trees bound read-only or read-write, the protected paths frozen, the marker
    `sandbox.confined` reads, and a fresh /proc, /dev and /tmp."""
    if policy.net.mode == NetMode.LOOPBACK:
        raise PolicyError("net: bubblewrap cannot give a process the host's whole loopback without giving it the host's network; "
                          "name the ports with Net.only")
    if policy.net.mode == NetMode.PORTS and not relay:
        raise PolicyError("net: the ports of a policy are carried in from the parent's socket directory, and none was made")
    out = ["--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--unshare-user", "--disable-userns", "--cap-drop", "ALL"]
    out += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--ro-bind", os.devnull, MARKER]  # noqa: S108 - a mount point
    system = [p for p in SYSTEM_READ if os.path.lexists(p) and not (policy.net.mode == NetMode.DENY and p in NAME_LOOKUP)]
    trees, hidden = [*system, *policy.read, *policy.exec, program], []
    if policy.net.mode == NetMode.PORTS:
        _, needed, hidden = _interpreter()
        trees += needed
    seen: set[str] = set()
    for path in trees:
        if path not in seen:
            seen.add(path)
            if path == program and os.path.islink(path):
                # a bind over a link that a tree already holds is refused (the link is a name the namespace cannot yet resolve): the tree
                # holds the link and the binds that follow make it lead somewhere; a link no tree holds is made as the file it names
                bound = seen - {path}
                out += _links(path, bound) if _within(path, bound) else ["--ro-bind", os.path.realpath(path), path]
            else:
                out += ["--ro-bind", path, path]
    for path in hidden:
        out += ["--tmpfs", path]
    if policy.net.mode == NetMode.PORTS:
        out += ["--ro-bind", relay, SOCKETS, "--ro-bind", str(Path(netforward.__file__).resolve()), FORWARDER]
    for path in policy.write:
        out += ["--bind", path, path]
    if policy.cache:
        out += ["--bind", policy.cache, policy.cache]
    mounted, frozen = _protected(policy)
    out += mounted
    for source, target, writable in policy.binds:
        out += ["--bind" if writable else "--ro-bind", source, target]
    out += frozen
    for endpoint in policy.unix_sockets:   # a socket's file is bound as it is: connecting to it is a write of it
        out += ["--bind", endpoint, endpoint]
    if policy.gpu:
        for path in ("/dev/dxg", "/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia-uvm",
                     "/dev/nvidia-uvm-tools", "/dev/dri"):
            if Path(path).exists():
                out += ["--dev-bind", path, path]
        for path in ("/usr/lib/wsl/lib", "/usr/lib/wsl/drivers"):
            if Path(path).is_dir():
                out += ["--ro-bind", path, path]
    out += ["--remount-ro", "/"]   # last: what the namespace's own root holds (the mount points above) cannot be written, only what is bound writable
    for key, value in policy.env.items():
        out += ["--setenv", key, value]
    return out


_PROBE_LOCK = threading.Lock()


@lru_cache(maxsize=4)
def _probe(binary: str, identity: tuple, program: str) -> Availability:
    held = Policy("bubblewrap-probe", exec=(program,), env={}).validated()
    process = start_process([binary, *arguments(held, program), "--", program],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, env={})
    try:
        _, error = process.communicate(timeout=3)
    except subprocess.TimeoutExpired:
        terminate_process_group(process, force=True)
        process.communicate()
        return Availability(False, "bubblewrap namespace probe timed out")
    if process.returncode:
        said = error.decode(errors="replace")[:300].strip()
        if "disable-userns" in said:
            return Availability(False, "the installed bubblewrap cannot stop a confined process from starting sandboxes of its own "
                                       "(it lacks --disable-userns, added in bubblewrap 0.8.0): " + said)
        return Availability(False, "bubblewrap namespace probe failed: " + said)
    return Availability(True)


class Bubblewrap:
    """Runs a command inside bubblewrap namespaces."""

    name = "bubblewrap"

    def __init__(self) -> None:
        self._relays: dict[str, netrelay.Relay] = {}
        self._lock = threading.Lock()
        self._binary = ""
        """The bubblewrap that `available` probed; `wrap` runs that one and never looks the name up again."""

    def available(self) -> Availability:
        if not sys.platform.startswith("linux"):
            return Availability(False, "bubblewrap runs on Linux only")
        found = shutil.which("bwrap")
        if not found:
            return Availability(False, "bwrap is not installed (apt install bubblewrap)")
        try:
            binary = checked_path(os.path.realpath(found), what="bubblewrap")
            program = checked_path(os.path.realpath("/usr/bin/true"), what="probe")
            stat = Path(binary).stat()
            namespace = Path("/proc/self/ns/user")
            identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns,
                        stat.st_mode, os.geteuid(),
                        namespace.stat().st_ino if namespace.exists() else 0)
            with _PROBE_LOCK:
                state = _probe(binary, identity, program)
            self._binary = binary if state.ok else ""
            return state
        except (OSError, PolicyError) as exc:
            return Availability(False, str(exc))

    def wrap(self, argv: Sequence[str], policy: Policy) -> Wrapped:
        found = self._binary or self._lookup()
        program = checked_path(program_of(argv, policy.env.get("PATH", "")), what="command", link=True)
        if policy.net.mode != NetMode.PORTS:
            return Wrapped([found, *arguments(policy, program), "--", *argv])
        relay = netrelay.Relay(policy.net.ports)
        try:
            made = [found, *arguments(policy, program, relay.directory), "--", *forwarding(policy), *argv]
        except PolicyError:
            relay.close()
            raise
        tag = secrets.token_hex(6)
        with self._lock:
            self._relays[tag] = relay
        return Wrapped(made, tag=tag)

    @staticmethod
    def _lookup() -> str:
        found = shutil.which("bwrap")
        if not found:
            raise PolicyError("bwrap is not installed")
        return checked_path(os.path.realpath(found), what="bubblewrap")

    def watch(self, tag: str) -> None:
        return None

    def started(self, tag: str, pid: int) -> None:
        return None

    def finish(self, tag: str) -> None:
        """The run tagged ``tag`` has ended: stop its relay and remove the sockets."""
        with self._lock:
            relay = self._relays.pop(tag, None)
        if relay is not None:
            relay.close()

    def denials(self, tag: str, since: float) -> list[dict[str, str]] | None:
        return None

    def unreadable(self, tag: str) -> str:
        return NO_REFUSAL_LOG
