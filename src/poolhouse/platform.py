"""Platform process, signal, file, and desktop operations."""

from __future__ import annotations

import contextlib
import ctypes
import os
import platform as _platform
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

__all__ = [
    "UNKNOWN_EXIT",
    "arch",
    "detached_kwargs",
    "end_child",
    "exit_said",
    "is_apple_silicon",
    "is_windows",
    "name_process",
    "on_quit",
    "private_dir",
    "private_file",
    "process_group_kwargs",
    "quit_signals",
    "quitting",
    "reap_in_background",
    "shared_libraries",
    "start_grouped",
    "start_process",
    "stop_gently",
    "stop_pid",
    "terminate_process_group",
]

# subprocess only defines these on Windows; the values are Win32's own and do not change.
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
CTRL_BREAK_EVENT = getattr(signal, "CTRL_BREAK_EVENT", 1)
PR_SET_NAME = 15
UNKNOWN_EXIT = 1 << 30
"""What a child's exit code is taken to be for a process that is gone when the way it ended was not seen (`exit_said`)."""


def sysctl_number(name: str) -> int:
    """The integer the macOS or BSD kernel gives for ``name``, asked in this process; `OSError` when it cannot be read."""
    value, size = ctypes.c_int64(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int64))
    if ctypes.CDLL(None, use_errno=True).sysctlbyname(name.encode(), ctypes.byref(value), ctypes.byref(size), None, 0) != 0:
        raise OSError(ctypes.get_errno(), f"the system value {name} cannot be read")
    return value.value


def is_windows() -> bool:
    """Read when asked, never cached, so a test can say otherwise."""
    return _platform.system() == "Windows"


def arch() -> str:
    """This processor as release assets name it: ``arm64``, ``x64``, or '' for any other. Read when asked."""
    machine = _platform.machine().lower()
    return "arm64" if machine in ("arm64", "aarch64") else "x64" if machine in ("x86_64", "amd64") else ""


def is_apple_silicon() -> bool:
    """Read when asked: a Mac with an arm64 CPU, the machines llama.cpp's Metal backend runs on."""
    return _platform.system() == "Darwin" and _platform.machine() == "arm64"


def name_process(name: str) -> bool:
    """Linux and WSL: what `ps` and `ss -p` call this process, so a listener is Poolhouse and not python (15 bytes at most). True when set.

    macOS names a process by its executable (`runtime_identity`) and Windows by its file; neither takes a name set from inside.
    """
    if not sys.platform.startswith("linux"):
        return False
    try:
        return ctypes.CDLL(None, use_errno=True).prctl(PR_SET_NAME, name.encode()[:15], 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


def shared_libraries(executable: str | Sequence[str], inspect: Callable[[list[str]], tuple[int, str]]) -> list[str]:
    """Return non-system absolute install names reported by the platform loader inspector."""
    selected = [executable] if isinstance(executable, str) else list(executable)
    query = ["otool", "-L", *selected] if _platform.system() == "Darwin" else ["ldd", *selected]
    _code, out = inspect(query)
    found = re.findall(r"(?:=>\s+|^\s+)(/\S+)", out, re.M)
    return [path for path in found if not path.startswith(("/usr/lib", "/System", "/lib"))]


# -- starting and stopping a child -----------------------------------------------------
def start_process(argv, **kwargs):
    """Start a child in its own platform process group."""
    return subprocess.Popen(argv, **process_group_kwargs(), **kwargs)


def start_grouped(argv, **kwargs):
    """Start a child in this process's own group, so whoever leads that group ends the child with it."""
    return subprocess.Popen(argv, **kwargs)


def terminate_process_group(proc, *, force=False):
    """Terminate a child and its process group."""
    if is_windows():
        proc.kill() if force else proc.terminate()
    else:
        os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)


def process_group_kwargs() -> dict[str, Any]:
    """The ``Popen`` keywords that put a child in a process group of its own.

    On POSIX that is a new session, so a signal aimed at the child does not also reach the
    daemon and a signal aimed at the daemon's terminal does not also kill the job. On
    Windows ``start_new_session`` is silently ignored -- the child would share the
    daemon's console group and a Ctrl+Break meant for one job would hit every job -- and
    ``CREATE_NEW_PROCESS_GROUP`` is what gives it a group ``CTRL_BREAK_EVENT`` can be
    aimed at.
    """
    if is_windows():
        return {"creationflags": CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def detached_kwargs() -> dict[str, Any]:
    """The ``Popen`` keywords for a child that outlives the terminal that started it.

    `process_group_kwargs` plus ``CREATE_NO_WINDOW`` on Windows: the child gets a console of
    its own that has no window, so closing the starter's window does not end it, and every
    ``git``, ``python`` or ``cargo`` it runs inherits that hidden console. ``DETACHED_PROCESS``
    gave it no console at all, so each of those children got a new one, which Windows Terminal
    showed as a window that stole focus and stayed on screen. The child's console is not the
    starter's, so it cannot receive ``CTRL_BREAK_EVENT`` and `stop_gently` falls through to
    ``TerminateProcess`` for it.
    """
    if is_windows():
        return {"creationflags": CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW}
    return {"start_new_session": True}


def stop_gently(proc: Any) -> str:
    """Ask ``proc`` to stop in a way a checkpointing loop can catch. Returns what was sent.

    POSIX: ``SIGTERM``, which ``signal.signal(SIGTERM, ...)`` in the job catches. Windows
    has no SIGTERM to send -- ``send_signal(SIGTERM)`` there is ``TerminateProcess``, which
    nothing can catch -- so a ``CTRL_BREAK_EVENT`` is sent to the job's process group,
    which reaches it as ``SIGBREAK`` (``signal.signal(signal.SIGBREAK, ...)``). That needs
    the job to have been started with ``process_group_kwargs()`` and to share a console
    with the daemon; a daemon running with no console (a Scheduled Task with no window)
    gets ``OSError`` from the attempt and falls back to ``terminate()``, and this says so
    in what it returns so the log can record which one the job actually received.
    """
    if not is_windows():
        proc.send_signal(signal.SIGTERM)
        return "SIGTERM"
    try:
        proc.send_signal(CTRL_BREAK_EVENT)
        return "CTRL_BREAK_EVENT"
    except OSError:
        proc.terminate()
        return "TerminateProcess"


def stop_pid(pid: int) -> str:
    """`stop_gently` for a process there is no ``Popen`` for -- a bench the daemon adopted
    after ``python -m poolhouse.bench --detach`` started it. Returns what was sent.

    POSIX: ``SIGTERM`` by pid, which the bench turns into an exit that releases its model
    and its lock. Windows: ``os.kill`` with ``CTRL_BREAK_EVENT`` reaches the process group
    ``pid`` heads, the way `stop_gently` does through a handle; a group whose console is not ours
    -- a bench started ``CREATE_NO_WINDOW`` -- refuses it with ``OSError``, and then
    ``os.kill`` with any other signal is ``TerminateProcess``, which nothing can catch, so
    what was actually sent is said. A pid that is gone raises ``OSError`` either way.
    """
    if not is_windows():
        os.kill(pid, signal.SIGTERM)
        return "SIGTERM"
    try:
        os.kill(pid, CTRL_BREAK_EVENT)
        return "CTRL_BREAK_EVENT"
    except OSError:
        os.kill(pid, signal.SIGTERM)
        return "TerminateProcess"


def exit_said(returncode: int | None) -> str:
    """What a child's ``returncode`` means in words: ``exited with status 3``, ``killed by
    SIGKILL`` (POSIX reports a signal death as ``-N``), ``still running``, or `UNKNOWN_EXIT`'s ``how it ended was not seen``."""
    if returncode is None:
        return "still running"
    if returncode == UNKNOWN_EXIT:
        return "how it ended was not seen"
    if returncode < 0:
        try:
            return f"killed by {signal.Signals(-returncode).name}"
        except ValueError:
            return f"killed by signal {-returncode}"
    return f"exited with status {returncode}"


def end_child(proc: Any, *, grace_s: float = 5.0) -> int | None:
    """Stop a child this process started and wait for it, so it never stays defunct. Returns its
    ``returncode`` (``None`` only when even a kill did not take effect within ``grace_s``).

    The one way to end a ``Popen``: it asks (``terminate``), waits ``grace_s``, kills, and waits
    again. A child that already exited is only collected, and its real exit status is what comes
    back. Whoever calls ``proc.wait()`` or ``proc.poll()`` on the same object at the same time
    gets the same status; nothing here reaps behind the ``Popen``'s back.
    """
    if proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.terminate()
        try:
            proc.wait(timeout=grace_s)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=grace_s)
    return proc.returncode


def reap_in_background(proc: Any) -> None:
    """Collect a child nobody will wait on (a fire-and-forget launch) when it exits, so a
    long-lived process does not leave a defunct entry behind for every one it started."""
    threading.Thread(target=proc.wait, daemon=True, name=f"reap-{proc.pid}").start()


# -- shutting the daemon itself down ----------------------------------------------------
def quit_signals() -> list[int]:
    """Every signal that means 'shut down, cleanly' on this platform.

    ``SIGTERM`` everywhere -- launchd, systemd and a person's ``kill`` all send it. On
    Windows a console closing, ``Ctrl+Break``, and a stop from the Task Scheduler's own
    ``schtasks /End`` (which is a ``TerminateProcess`` and cannot be caught -- see the
    README) arrive as ``SIGBREAK`` when they arrive at all, so it is hooked as well.
    """
    out = [signal.SIGTERM]
    if is_windows() and hasattr(signal, "SIGBREAK"):
        out.append(signal.SIGBREAK)
    return out


def on_quit(callback: Callable[[int, Any], None]) -> list[int]:
    """Install ``callback`` for every quit signal. Returns the ones actually hooked.

    Only the main thread may set a signal handler; called from anywhere else this hooks
    nothing rather than raising, since a daemon started from a worker thread (the tests do
    that) still has to serve.
    """
    if threading.current_thread() is not threading.main_thread():
        return []
    hooked: list[int] = []
    for signum in quit_signals():
        with contextlib.suppress(ValueError, OSError, AttributeError):
            signal.signal(signum, callback)
            hooked.append(signum)
    return hooked


@contextlib.contextmanager
def quitting(callback: Callable[[int, Any], None]) -> Iterator[list[int]]:
    """Hold ``callback`` on every quit signal for the block, then put the earlier handlers back."""
    earlier = {signum: signal.getsignal(signum) for signum in quit_signals()}
    hooked = on_quit(callback)
    try:
        yield hooked
    finally:
        for signum in hooked:
            if earlier[signum] is not None:
                signal.signal(signum, earlier[signum])


# -- a file for this user only ----------------------------------------------------------
def private_file(path: Path | str) -> None:
    """Make ``path`` readable and writable by its owner and nobody else.

    ``chmod(0o600)`` on POSIX. On Windows ``chmod`` knows only the read-only attribute, so
    ``0o600`` changes nothing about who may read the file; the equivalent is to strip the
    inherited ACL and grant the owner alone, which is what ``icacls`` does. Best effort:
    a file under the user's own profile is already unreadable to other accounts, and a
    refused ``icacls`` must not stop a key from being written.
    """
    p = Path(path)
    if not is_windows():
        p.chmod(0o600)
        return
    owner = os.environ.get("USERNAME", "")
    if not owner:
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["icacls", str(p), "/inheritance:r", "/grant:r", f"{owner}:F"],
            capture_output=True, check=False, timeout=30)


def _windows_sid() -> str:
    """The SID of the account this process runs as (from ``whoami /user``), or an empty string. A SID
    is used rather than ``USERNAME``, which can be unset or name a different account than the token."""
    try:
        done = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                              check=False, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    fields = [field.strip('"') for field in done.stdout.strip().split(",")]
    return fields[-1] if done.returncode == 0 and re.fullmatch(r"S-1-\d+(-\d+)+", fields[-1]) else ""


def private_dir(path: Path | str) -> bool:
    """Make the directory ``path`` (and what is made in it later) for its owner alone.

    ``chmod(0o700)`` on POSIX. On Windows two ``icacls`` calls, in this order so a failure never
    leaves a directory nobody can use: grant the account's SID full control inherited by files and
    subdirectories, then drop the inherited entries (SYSTEM, Administrators, Users). Whether it took
    effect: False when the SID is unknown or either call failed, so a caller can say so; it never raises.
    """
    p = Path(path)
    if not is_windows():
        p.chmod(0o700)
        return True
    sid = _windows_sid()
    if not sid:
        return False
    for args in (["/grant:r", f"*{sid}:(OI)(CI)F"], ["/inheritance:r"]):
        try:
            done = subprocess.run(["icacls", str(p), *args], capture_output=True, check=False, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return False
        if done.returncode != 0:
            return False
    return True


def open_path(path: Path | str) -> str:
    """Open ``path`` with whatever this desktop opens files with -- ``open`` on macOS,
    the shell association on Windows, ``xdg-open`` elsewhere -- and return the command
    used, or the reason it could not."""
    import shutil
    import subprocess

    where = str(path)
    if is_windows():
        try:
            os.startfile(where)  # type: ignore[attr-defined]  # noqa: S606 - the user's own file
            return "startfile"
        except OSError as exc:
            return f"could not open {where}: {exc}"
    tool = "open" if sys.platform == "darwin" else "xdg-open"
    if shutil.which(tool) is None:
        return f"could not open {where}: no {tool} on this machine"
    reap_in_background(subprocess.Popen([tool, where], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    return tool
