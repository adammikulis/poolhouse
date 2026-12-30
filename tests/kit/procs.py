"""Child processes, stand-in executables and psutil rows, for the tests that start, stop, run or read one."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import types
from collections.abc import Iterator
from pathlib import Path

from poolhouse import strays


def sleeper(seconds: int = 60, **popen) -> subprocess.Popen:
    """A real process that only sleeps, started as ``popen`` says; the caller ends it."""
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"], **popen)


def stop_all(started: list[subprocess.Popen], *, trees: bool = False) -> None:
    """Kill and reap each process a test started; with ``trees``, its descendants too."""
    for child in started:
        if trees:
            for each in strays.descendants_alive(child.pid):
                each.kill()
        child.kill()
        child.wait()


@contextlib.contextmanager
def sleeping(seconds: int = 60) -> Iterator[subprocess.Popen]:
    """A real process that only sleeps, killed and reaped when the block ends."""
    proc = sleeper(seconds)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def ended(proc: subprocess.Popen, within: float = 10.0) -> bool:
    """Whether ``proc`` exits within ``within`` seconds."""
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(within)
    return proc.poll() is not None


def executable(path: Path, text: str = "#!/bin/sh\nexit 0\n") -> Path:
    """``text`` at ``path``, marked executable; the folder is made."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


# -- psutil, as far as anything here reads it


def fake_process(argv: list[str], rss: int | list[int], *, pid: int = 0, state: str = "running"):
    """One row of ``psutil.process_iter(attrs=...)``: its argv, its resident set, its state. A list of ``rss`` is a resident set that changes with each
    ``memory_info()`` and stays at the last."""
    series, read = ([rss] if isinstance(rss, int) else list(rss)), []
    info = {"name": Path(argv[0]).name, "cmdline": argv, "memory_info": types.SimpleNamespace(rss=series[0])}
    if pid:
        info["pid"] = pid

    def memory_info():
        got = series[min(len(read), len(series) - 1)]
        read.append(got)
        return types.SimpleNamespace(rss=got, vms=got * 2)

    def children(recursive=False):
        assert recursive is True
        return []

    return types.SimpleNamespace(info=info, pid=pid, status=lambda: state, memory_info=memory_info, children=children,
                                 as_dict=lambda attrs=None, ad_value=None: {k: info.get(k, ad_value) for k in attrs or info})


def fake_memory(*, total: int, available: int, wired: int, **more: float):
    """What ``psutil.virtual_memory()`` answers, with the fields the readers here use and any ``more`` (free, inactive, percent...)."""
    return types.SimpleNamespace(total=total, available=available, wired=wired, **more)
