"""Memory for test admission: what the machine has left, what each kind of work has been measured to use, what the
running work uses now, and ending the processes a dead lease holder left behind.

A figure is per worker (a test permit, or one compiler job of a build). The history is one file beside the leases, so every
checkout on the machine learns from every other's runs. A process is ended only when it was seen in the tree of the lease
holder and still has the start time it had then, never for its name."""
from __future__ import annotations

import contextlib
import json
import math
import os
from pathlib import Path

from poolhouse import files

try:
    import psutil

    from poolhouse import procscan
    from poolhouse.hub import memory
except ImportError:  # an interpreter with no psutil (a bare build runner): work is admitted without the memory check
    psutil = procscan = memory = None

MIB, GIB = 1024**2, 1024**3
HISTORY = "memory.json"
KEPT = 8
"""The measured peaks kept for one kind of work; the expected use is the largest of them."""
COORDINATOR, WORK, BUILD = "coordinator", "work", "build"
COORDINATOR_KEY, COLLECTION_KEY = "coordinator", "collection"
UNMEASURED = {COORDINATOR: 256 * MIB, WORK: 600 * MIB, BUILD: 2 * GIB}
"""Per worker, used only until the first measurement of that kind of work."""
SHARED_PROGRAMS = frozenset({"adb", "gpg-agent", "llama-server", "mspdbsrv", "sccache", "ssh-agent", "vctip"})
"""Helpers one run may start and every later one uses: never a run's own to end, and neither is what they start."""
SHARED_JAVA = ("GradleDaemon", "KotlinCompileDaemon")
AVAILABLE_ENV = "DEV_TEST_MEMORY_AVAILABLE_MB"
RESERVE_ENV = "DEV_TEST_MEMORY_RESERVE_MB"


def _megabytes(name: str) -> int | None:
    raw = os.environ.get(name, "")
    return int(raw) * MIB if raw.isdigit() else None


def reserve() -> int:
    """Bytes left to the rest of the machine: ``DEV_TEST_MEMORY_RESERVE_MB``, default 2 GiB or a thirty-second of what is installed."""
    named = _megabytes(RESERVE_ENV)
    return max(2 * GIB, memory.total_memory() // 32 if memory else 0) if named is None else named


def headroom() -> tuple[int, str] | None:
    """`poolhouse.hub.memory.headroom`; ``DEV_TEST_MEMORY_AVAILABLE_MB`` stands in for it. None without psutil."""
    named = _megabytes(AVAILABLE_ENV)
    if memory is None:
        return None
    return (named, AVAILABLE_ENV) if named is not None else memory.headroom()


def shown(value: int) -> str:
    return f"{value / GIB:.1f} GiB" if value >= GIB else f"{value // MIB} MiB"


def kind_of(label: str) -> tuple[str, str]:
    """The role and history key of a lease label: a run's coordinator, a test file's permit, a collection or a build."""
    if label.endswith(": coordinator"):
        return COORDINATOR, COORDINATOR_KEY
    if label.startswith("pytest ") and label.endswith(("bootstrap", "collection")):
        return WORK, COLLECTION_KEY
    if "::" in label:
        return WORK, label.split("::", 1)[0]
    if label.endswith(" build"):
        return BUILD, label
    return WORK, label


def load(directory: Path, name: str = HISTORY) -> dict[str, list[int]]:
    """The measured peaks per key in the history ``name``; empty when there is none or it cannot be read."""
    try:
        with files.reading(directory / name) as handle:
            found = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {key: [int(v) for v in values if isinstance(v, int) and v > 0]
            for key, values in found.items() if isinstance(values, list)}


def learn(directory: Path, key: str, peak: int, name: str = HISTORY) -> None:
    """Add one measured peak per worker; the caller holds the directory mutex."""
    if peak <= 0:
        return
    history = load(directory, name)
    history[key] = [*history.get(key, []), peak][-KEPT:]
    temporary = directory / f".{name}.{os.getpid()}.tmp"
    temporary.write_text(json.dumps(history))
    files.promote(temporary, directory / name)


def expected(history: dict[str, list[int]], role: str, key: str) -> tuple[int, bool]:
    """Bytes one worker of this work is expected to use, and whether that was measured for it. A test file with no record
    takes the nine-in-ten figure of the measured test files, when there are five or more of them."""
    if history.get(key):
        return max(history[key]), True
    if role == WORK:
        others = sorted(max(v) for k, v in history.items() if k.startswith("tests/") and v)
        if len(others) >= 5:
            return others[math.ceil(len(others) * 0.9) - 1], False
    return UNMEASURED[role], False


def pool_cap(directory: Path, ceiling: int) -> int:
    """The most test workers worth starting now: each idle one holds memory, so no more than the headroom holds, never under one."""
    found = headroom()
    if found is None:
        return ceiling
    each = expected(load(directory), WORK, "")[0]
    return max(1, min(ceiling, (found[0] - reserve()) // each))


def _bytes_of(process: psutil.Process) -> int:
    info = process.memory_info()
    return max(int(info.rss), int(getattr(info, "private", 0)))


def parents() -> dict[int, list[int]]:
    """Each live process's children, from one pass over the process table."""
    found: dict[int, list[int]] = {}
    if psutil is None:
        return found
    for pid, parent in psutil._ppid_map().items():  # `children()` builds this same map once per root
        if pid != parent:
            found.setdefault(parent, []).append(pid)
    return found


def runs_tests(argv: list[str]) -> bool:
    """Whether the command line is `poolhouse test`: a run's own runner, though the program is Poolhouse's."""
    return any(Path(word).name.removesuffix(".exe") in ("poolhouse", "poolhouse.cli") and argv[at + 1 : at + 2] == ["test"]
               for at, word in enumerate(argv[:5]))


def shared(process: psutil.Process) -> bool:
    """Whether ``process`` serves more than the run that started it: a build tool's daemon, a model server, or any Poolhouse
    program but `poolhouse test` (its node and the services started when first needed). Left alive when in doubt: what stays costs only memory."""
    name = process.name().lower().removesuffix(".exe")
    if name in SHARED_PROGRAMS:
        return True
    if name.startswith("poolhouse"):
        return not runs_tests(process.cmdline())
    if not name.startswith(("python", "java")):
        return False
    argv = process.cmdline()
    if name.startswith("java"):
        return any(daemon in word for word in argv for daemon in SHARED_JAVA)
    module = argv[argv.index("-m") + 1] if "-m" in argv[:-1] else ""
    script = Path(argv[1]).name if len(argv) > 1 else ""
    return (module.split(".")[0] == "poolhouse" or script.startswith("poolhouse")) and not runs_tests(argv)


def measure(holder: int, others: set[int], children: dict[int, list[int]], note=None,
            roots: list[int] | tuple = ()) -> tuple[int, list[list[float]]]:
    """The bytes the tree of ``holder`` uses, leaving out the trees of the ``others`` leases' holders, and every process of
    the whole tree below it as ``[pid, start time]``. ``roots`` are processes of the tree whose parent has gone. A `shared`
    helper is in neither, nor is what it started. A process older than the one its parent number names was started by an
    earlier process of that number: it is not in the tree. ``note`` is told each process and its start time, shared helpers
    included, since the processor time they take is the run's while it lives."""
    used, tree = 0, []
    seen: set[int] = set()
    began = _start_of(holder) if roots else 0.0
    pending = [*((root, False, began, False) for root in roots), (holder, False, 0.0, False)]    # popped from the end
    while pending:
        pid, excluded, parent_started, aside = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        excluded = excluded or (pid != holder and pid in others)
        try:
            process = psutil.Process(pid)
            started = process.create_time()
            if pid != holder and started < parent_started:
                continue
            if pid != holder and not aside and shared(process):
                if note is None:
                    continue
                aside = True
            if note is not None and not excluded:
                note(process, started)
            if not aside:
                if pid != os.getpid():
                    tree.append([pid, started])
                if not excluded:
                    used += _bytes_of(process)
        except (psutil.Error, OSError):
            continue
        pending.extend((child, excluded, started, aside) for child in children.get(pid, ()))
    return used, tree


def _start_of(pid: int) -> float:
    try:
        return psutil.Process(pid).create_time()
    except (psutil.Error, OSError):
        return math.inf


def orphans(holder: int, children: dict[int, list[int]]) -> list[int]:
    """The processes of the holder's process group whose parent has gone (POSIX: a run has a group of its own)."""
    found: list[int] = []
    if os.name != "posix":
        return found
    with contextlib.suppress(OSError):
        group = os.getpgid(holder)
        for pid in children.get(1, ()):
            with contextlib.suppress(OSError):
                if os.getpgid(pid) == group:
                    found.append(pid)
    return found


def descends(holder: int) -> bool:
    """Whether ``holder`` is this process or one below it: a number from another process namespace is measured as nothing."""
    if psutil is None:
        return False
    if holder == os.getpid():
        return True
    try:
        return any(parent.pid == os.getpid() for parent in psutil.Process(holder).parents())
    except (psutil.Error, OSError):
        return False


def reap(tree: object, say=lambda text: None) -> list[int]:
    """End each process of ``tree`` (``[pid, start time]`` rows) that still is the process that was seen; the pids ended."""
    seen = []
    for row in tree if psutil and isinstance(tree, list) else []:
        with contextlib.suppress(psutil.Error, OSError, ValueError, TypeError, IndexError):
            pid, started = int(row[0]), float(row[1])
            if pid != os.getpid() and procscan.alive(pid, started) and not shared(process := psutil.Process(pid)):
                seen.append(process)
    ended = [process.pid for process in procscan.end(seen, grace_s=1.0)] if seen else []
    if ended:
        say(f"testslots: ended {len(ended)} process(es) a dead test run left behind: {', '.join(map(str, ended))}")
    return ended
