"""What a sandboxed process may touch: files, network, programs, environment, time and resources."""

from __future__ import annotations

import os
import re
import stat
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

__all__ = ["AllowUnsandboxed", "Limits", "Net", "NetMode", "Policy", "PolicyError",
           "checked_path", "checked_paths"]

CONTROL = re.compile(r"[\x00-\x1f\x7f]")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class PolicyError(ValueError):
    """A policy that names something the sandbox cannot hold to."""


def checked_path(value: str | os.PathLike[str], *, what: str = "path", link: bool = False,
                 future: bool = False) -> str:
    """Validate an absolute canonical path; ``future`` permits missing tails and ``link``
    permits a symlink at the final component."""
    text = os.fspath(value)
    if not isinstance(text, str) or not text:
        raise PolicyError(f"{what}: an empty or non-text path")
    if CONTROL.search(text):
        raise PolicyError(f"{what}: {text!r} holds a control character")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise PolicyError(f"{what}: {text!r} is not valid UTF-8") from None
    if os.name == "nt":
        drive, tail = os.path.splitdrive(text)
        if not re.fullmatch(r"[A-Za-z]:", drive) or not tail.startswith(("/", "\\")):
            raise PolicyError(f"{what}: {text!r} is not an absolute local drive path")
        segments = tail.replace("\\", "/")
        if ":" in tail:
            raise PolicyError(f"{what}: {text!r} names an alternate data stream")
    else:
        segments = text
    if not segments.startswith("/"):
        raise PolicyError(f"{what}: {text!r} is not absolute")
    if ".." in segments.split("/"):
        raise PolicyError(f"{what}: {text!r} climbs with ..")
    if segments != "/" and segments.endswith("/"):
        raise PolicyError(f"{what}: {text!r} ends with a slash")
    if "//" in segments:
        raise PolicyError(f"{what}: {text!r} holds an empty segment")
    if "/./" in segments or segments.endswith("/."):
        raise PolicyError(f"{what}: {text!r} holds a . segment")
    if not future and not os.path.lexists(text):
        raise PolicyError(f"{what}: {text!r} does not exist")
    parent, leaf = os.path.split(text)
    real = str(Path(os.path.realpath(parent or "/")) / leaf) if link else os.path.realpath(text)
    if os.path.normcase(real) != os.path.normcase(text):
        raise PolicyError(f"{what}: {text!r} passes through a symlink and resolves to "
                          f"{real!r}; name the resolved path")
    return text


def checked_paths(values: Iterable[str | os.PathLike[str]], *, what: str) -> tuple[str, ...]:
    """`checked_path` of each, in order, without repeats."""
    return tuple(dict.fromkeys(checked_path(v, what=what) for v in values))


def _excluded_tree(path: str) -> None:
    def fail(error: OSError) -> None:
        raise PolicyError(f"exclusion: cannot inspect protected tree: {error}") from error

    def check(info: os.stat_result) -> None:
        if stat.S_ISLNK(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
            raise PolicyError("exclusion: protected files must not have symlink or hardlink aliases")
        if ((stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
                and (info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022)):
            raise PolicyError("exclusion: protected trees must not be writable by other users")

    try:
        info = os.lstat(path)
        check(info)
        if stat.S_ISDIR(info.st_mode):
            for _, dirs, files, descriptor in os.fwalk(path, follow_symlinks=False, onerror=fail):
                for name in (*dirs, *files):
                    check(os.stat(name, dir_fd=descriptor, follow_symlinks=False))
        after = os.lstat(path)
        if (info.st_dev, info.st_ino) != (after.st_dev, after.st_ino):
            raise PolicyError("exclusion: protected tree changed during inspection")
    except OSError as error:
        fail(error)


def _exclusions(values: Iterable[str | os.PathLike[str]]) -> tuple[str, ...]:
    paths = tuple(dict.fromkeys(checked_path(value, what="exclusion", future=True) for value in values))
    if os.name == "nt":   # no user ids or mode bits: the box refuses changes by an entry of the path's own ACL (`sandbox.windows`)
        return paths
    for value in paths:
        path = Path(value)
        for ancestor in path.parents:
            if not os.path.lexists(ancestor):
                continue
            info = ancestor.lstat()
            sticky = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
                    or (info.st_mode & 0o022 and not sticky)):
                raise PolicyError("exclusion: replaceable ancestry is refused")
        if os.path.lexists(value):
            _excluded_tree(value)
    return paths


class NetMode(StrEnum):
    DENY = "deny"
    LOOPBACK = "loopback"
    PORTS = "ports"
    HOST = "host"


@dataclass(frozen=True, slots=True)
class Net:
    """Network access: none, this machine's loopback (``refused`` ports of it excepted), loopback on the named ports only, or the host's whole network,
    which only the Windows box takes: it does not confine the network, and a policy for it says so. On macOS no mode lets a process bind or listen on an
    address of its own: a Seatbelt rule that names a port of this machine matches that port on every address of it, the wildcard and the network
    address included, so a rule that allowed a bind would allow a listener the network reaches. A process there serves on a Unix socket
    (`Policy.unix_namespaces`) or on ``accept``: ports of the loopback it reaches over TCP and serves on only through a socket its parent bound
    and handed to it (macOS only). On Linux the namespace has a loopback of its own."""

    mode: NetMode = NetMode.DENY
    ports: tuple[int, ...] = ()
    accept: tuple[int, ...] = ()
    refused: tuple[int, ...] = ()

    @classmethod
    def deny(cls) -> Net:
        return cls()

    @classmethod
    def loopback(cls, *, accept: tuple[int, ...] = (), refused: tuple[int, ...] = ()) -> Net:
        return cls(NetMode.LOOPBACK, (), tuple(sorted(set(accept))), tuple(sorted(set(refused))))

    @classmethod
    def only(cls, *ports: int, accept: tuple[int, ...] = ()) -> Net:
        return cls(NetMode.PORTS, tuple(sorted(set(ports))), tuple(sorted(set(accept))))

    @classmethod
    def host(cls) -> Net:
        return cls(NetMode.HOST)

    def __post_init__(self) -> None:
        if self.mode == NetMode.PORTS and not self.ports:
            raise PolicyError("net: ports mode names no port")
        if (self.mode != NetMode.PORTS and self.ports) or (self.mode == NetMode.DENY and self.accept) or (self.mode != NetMode.LOOPBACK and self.refused):
            raise PolicyError(f"net: {self.mode} mode takes no ports")
        if set(self.accept) & {*self.ports, *self.refused}:
            raise PolicyError("net: an accept port is also named to be reached another way or refused")
        for port in (*self.ports, *self.accept, *self.refused):
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                raise PolicyError(f"net: {port!r} is not a port")


@dataclass(frozen=True, slots=True)
class Limits:
    """Ceilings on one run. ``wall_seconds`` kills the process group; the others are rlimits
    the child starts with. ``None`` is no ceiling. ``processes`` is how many more processes
    the run may start than the user has when it starts: the kernel refuses the fork that crosses
    it (the limit counts every process of the user, so the ceiling is that count plus this)."""

    wall_seconds: float | None = 60.0
    cpu_seconds: int | None = None
    file_bytes: int | None = None
    open_files: int | None = None
    output_bytes: int | None = 1_000_000
    processes: int | None = None

    def __post_init__(self) -> None:
        for name in ("wall_seconds", "cpu_seconds", "file_bytes", "open_files", "output_bytes", "processes"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or value <= 0):
                raise PolicyError(f"limits: {name} must be positive or None, not {value!r}")


@dataclass(frozen=True, slots=True)
class Policy:
    """A deny-by-default grant. ``read`` and ``write`` are the only trees the process can read
    and write (``write`` implies read), ``exec`` the only programs it can start, ``env`` the
    whole environment it sees, ``net`` its network. ``gpu`` adds what Metal needs and nothing
    else; ``cache`` is one directory the process may read and write besides ``write`` (shader
    and compile caches). ``unix_sockets`` grants outbound connections to exact endpoints;
    ``unix_namespaces`` separately grants bind/inbound/outbound in one private Darwin tree,
    and there the making of sockets and of no other file, without a process or listener count guarantee. ``deny_read`` freezes and hides protected
    trees; ``deny_write`` freezes them, including paths that do not yet exist. ``signal_children``
    lets the process signal the processes it started and every other process of its own
    confinement, a grandchild or one that left its group among them (macOS only: the pid namespace
    of Linux has no process outside the run to signal), and nothing else: not another run of the
    same policy."""

    name: str = "policy"
    read: tuple[str, ...] = ()
    write: tuple[str, ...] = ()
    exec: tuple[str, ...] = ()
    net: Net = field(default_factory=Net)
    env: Mapping[str, str] = field(default_factory=dict)
    limits: Limits = field(default_factory=Limits)
    gpu: bool = False
    cache: str = ""
    read_files: tuple[str, ...] = ()
    read_dirs: tuple[str, ...] = ()
    unix_sockets: tuple[str, ...] = ()
    unix_namespaces: tuple[str, ...] = ()
    strict: bool = False
    read_metadata: tuple[str, ...] = ()
    deny_read: tuple[str, ...] = ()
    deny_write: tuple[str, ...] = ()
    signal_children: bool = False
    preferences: tuple[str, ...] = ()
    """macOS only: the preference domains the process may read (a program that loads its settings through the system's preference service, as Codex
    does for the settings an administrator manages), and with them the lookups that service needs and nothing of another domain."""
    user_records: bool = False
    """macOS only: the process looks up users and groups by name and id (`getpwuid`, `getgrnam`) through the system's lookup service, which a
    `strict` policy otherwise refuses; no other service is added with it."""
    binds: tuple[tuple[str, str, bool], ...] = ()
    """Linux and WSL only: (source, target, writable), a directory bound at another path inside the namespace, such as the stage at the person's
    own project path. Another platform refuses a policy that holds one."""
    identity: str = ""
    """Windows only: the SID of the box, which its grants name (`sandbox.windows.new_sid`, or for a ``closed`` box `sandbox.windows_container.create`);
    one is made for each start where it is empty."""
    closed: bool = False
    """Windows only: a closed box (an AppContainer). It reads what it is granted and what every program may (Windows' own folders and the installed
    programs), and reaches no network but its own loopback, which ``helper`` carries further."""
    helper: tuple[str, ...] = ()
    """A closed box only: a command run in the box beside the command, which says ``ready`` on standard output before the command starts."""
    open: bool = False
    """macOS only: an open box. The process may do what it could in a shell, the GPU, browsers, the installed programs and this machine's loopback
    among it, and is refused named harms (`sandbox.seatbelt_open`): it writes only ``write``, reads nothing of a ``private`` tree that no tree of
    ``read``, ``write`` or ``exec`` inside it names, and reaches no network beyond loopback."""
    private: tuple[str, ...] = ()
    """The trees an open box may not read, write, link, run from or reach a socket in. Of the trees that hold a path, ``private`` or granted, the
    longest decides."""

    def validated(self) -> Policy:
        """This policy with every path checked, or `PolicyError`."""
        if self.private and not self.open:
            raise PolicyError("private: only an open box has private trees; every other policy refuses what it does not grant")
        if self.open and sys.platform != "darwin":
            raise PolicyError("open: only the macOS backend has an open box")
        if self.net.mode == NetMode.HOST and sys.platform != "win32":
            raise PolicyError("net: only the Windows box leaves the host's network to the process")
        if (self.closed or self.helper) and (sys.platform != "win32" or not self.closed):
            raise PolicyError("closed: only the Windows box is closed or runs a helper")
        if self.binds and sys.platform != "linux":
            raise PolicyError("binds: only the Linux and WSL backends can bind a directory at another path")
        for source, target, _ in self.binds:
            checked_path(source, what="bind source")
            checked_path(target, what="bind target", future=True)
        env = dict(self.env)
        for key, value in env.items():
            if not isinstance(key, str) or not NAME.fullmatch(key):
                raise PolicyError(f"env: {key!r} is not a variable name")
            if not isinstance(value, str) or "\x00" in value:
                raise PolicyError(f"env: the value of {key} is not text")
        namespaces = checked_paths(self.unix_namespaces, what="Unix namespace")
        if len(namespaces) > 1 or (namespaces and sys.platform != "darwin"):
            raise PolicyError("Unix namespace: requires one maintained Darwin namespace")
        for namespace in namespaces:
            info = Path(namespace).lstat()
            if (len(os.fsencode(namespace)) > 40 or not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
                raise PolicyError("Unix namespace: requires a short private owned directory")
            for parent in Path(namespace).parents:
                ancestor = parent.stat()
                sticky = ancestor.st_uid == 0 and ancestor.st_mode & stat.S_ISVTX
                if (ancestor.st_uid not in (0, os.getuid())
                        or (ancestor.st_mode & 0o022 and not sticky)):
                    raise PolicyError("Unix namespace: replaceable ancestry is refused")
        return replace(
            self, read=checked_paths(self.read, what="read"),
            deny_read=_exclusions(self.deny_read), deny_write=_exclusions(self.deny_write),
            private=tuple(dict.fromkeys(checked_path(path, what="private", future=True) for path in self.private)),
            read_files=checked_paths(self.read_files, what="read file"),
            read_dirs=checked_paths(self.read_dirs, what="read directory"),
            unix_sockets=checked_paths(self.unix_sockets, what="Unix endpoint"),
            unix_namespaces=namespaces,
            read_metadata=tuple(dict.fromkeys(checked_path(path, what="metadata", link=True)
                                             for path in self.read_metadata)),
            write=checked_paths(self.write, what="write"),
            exec=checked_paths(self.exec, what="exec"), env=env,
            cache=checked_path(self.cache, what="cache") if self.cache else "")

    def with_net(self, net: Net) -> Policy:
        return replace(self, net=net)

    def without_network(self) -> Policy:
        """This policy with the network taken away."""
        return replace(self, net=Net.deny())


@dataclass(frozen=True, slots=True)
class AllowUnsandboxed:
    """The named, logged choice to run with no sandbox when none is available. ``reason`` is
    recorded with every run."""

    reason: str

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise PolicyError("running unsandboxed needs a reason")
