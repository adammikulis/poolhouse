"""Pytest plugin: records, per test file, what a run read, listed, probed, imported, wrote and warned about."""
from __future__ import annotations

import contextlib
import functools
import json
import os
import stat
import sys
import tempfile
import threading
from pathlib import Path

import pytest
from testreuse_facts import BUILT_DIRS, stat_fields

ROOT = Path(os.environ.get("DEV_TEST_REUSE_ROOT", ".")).resolve()
RECORD = Path(os.environ.get("DEV_TEST_REUSE_RECORD", ""))
REAL_STATE = tuple(Path.home() / part for part in (".poolhouse", "Library/Keychains", ".ssh", ".gnupg",
                                                     ".cache/huggingface", ".config"))
IGNORED = (".git", ".pytest_cache", ".testmondata", "__pycache__", ".ruff_cache", ".mypy_cache")
TEMP_ROOTS = (Path("/tmp"), Path("/var/tmp"))  # noqa: S108 - where tests put short socket roots; writable like the system temp
CARGO_CACHE = Path(os.environ.get("DEV_TEST_CARGO_DIR") or Path.home() / ".cache" / "test-cargo")
"""The shared Rust build folder (`scripts/testnode.py`): a build cache rewritten only to what the sources say."""
SHARED_TEMP = tuple({*TEMP_ROOTS, *(p.resolve() for p in TEMP_ROOTS)})
SHARED_TMP = tuple({Path("/tmp"), Path("/tmp").resolve()})  # noqa: S108 - the folder whose foreign files a read or listing may not depend on
WRITABLE = tuple({Path(tempfile.gettempdir()), Path(tempfile.gettempdir()).resolve(), Path("/dev"), CARGO_CACHE, CARGO_CACHE.resolve(),
                  *SHARED_TEMP})
MADE: set[Path] = set()
"""Places under the shared ``/tmp`` that this process has created; a read of anything else under it is a violation."""
ALLOWED_ROOT_WRITES = (".pytest_cache", "__pycache__", ".testmondata", ".coverage")
MUTATING = {"os.mkdir": (0,), "os.rmdir": (0,), "os.remove": (0,), "os.rename": (0, 1), "os.symlink": (1,),
            "os.link": (1,), "os.truncate": (0,), "os.chmod": (0,), "shutil.rmtree": (0,),
            "shutil.copyfile": (1,), "shutil.move": (1,)}
DIR_FDS = {"os.remove": (1,), "os.rmdir": (1,), "os.mkdir": (2,), "os.rename": (2, 3), "shutil.rmtree": (1,)}
PATHS = (str, bytes, os.PathLike)
SHARED = "*"
FILES: dict[str, dict] = {}
CURRENT: list[str] = []
NODES: set[str] = set()
DIED: list[str] = []
ENABLED = bool(os.environ.get("DEV_TEST_REUSE_RECORD"))
BUSY: list[bool] = []
OPEN_CALLS = threading.local()
_STAT = os.stat
_OWN_TESTS = Path(__file__).resolve().parent.parent / "tests"


def _entry(rel: str) -> dict:
    return FILES.setdefault(rel, {"reads": set(), "dirs": set(), "stats": set(), "links": {}, "marks": set(),
                                  "violations": set(), "skipped": False, "collected": 0, "stamps": {}, "fd_stats": {}, "unobserved": set()})


def _under(path: Path, base: Path) -> bool:
    return path == base or base in path.parents


def _text(path: object) -> str:
    return os.fsdecode(os.fspath(path))


def _source_of(path: str) -> str:
    """The checkout-relative path for ``path``, with a compiled file mapped to its source; empty if outside."""
    try:
        target = Path(path)
        if target.suffix == ".pyc" and target.parent.name == "__pycache__":
            target = target.parent.parent / (target.name.split(".")[0] + ".py")
        rel = target.resolve().relative_to(ROOT)
    except (ValueError, OSError):
        return ""
    return "" if any(p in IGNORED for p in rel.parts) else rel.as_posix()


def _fd_path(descriptor: int) -> str:
    """The path a descriptor names, or empty when the platform cannot say."""
    try:
        return str(Path(f"/proc/self/fd/{descriptor}").readlink())
    except OSError:
        pass
    try:
        import fcntl

        return fcntl.fcntl(descriptor, fcntl.F_GETPATH, b"\0" * 1024).split(b"\0", 1)[0].decode()
    except (ImportError, AttributeError, OSError):
        return ""


def _resolve(path: object, dir_fd: object = None) -> str:
    """The absolute text of ``path``, relative to ``dir_fd`` when one is given; empty if that cannot be resolved."""
    text = _text(path)
    if isinstance(dir_fd, int) and dir_fd >= 0 and not Path(text).is_absolute():
        base = _fd_path(dir_fd)
        return str(Path(base) / text) if base else ""
    return str(Path(text).absolute())


def _writing(mode: object, flags: object) -> bool:
    if isinstance(mode, str) and any(c in mode for c in "wax+"):
        return True
    return isinstance(flags, int) and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND))


def _write_ok(absolute: str) -> bool:
    """Whether a write may happen: inside the checkout only to its cache directories, elsewhere only to temp."""
    try:
        target = Path(absolute).resolve()
    except OSError:
        return False
    if target.name == "__pycache__" or (target.parent.name == "__pycache__" and ".pyc" in target.name):
        return True  # Python's own bytecode cache, anywhere: regenerable from source, not test output
    if _under(target, ROOT):
        parts = target.relative_to(ROOT).parts
        return parts[:1] in [(name,) for name in BUILT_DIRS] or any(part.startswith(ALLOWED_ROOT_WRITES) for part in parts)
    return any(_under(target, base) for base in WRITABLE)


def _shared(absolute: str) -> Path | None:
    """The resolved path of ``absolute`` when it is the shared ``/tmp`` or inside it."""
    if not absolute.startswith(tuple(map(str, SHARED_TMP))):
        return None
    try:
        target = Path(absolute).resolve()
    except OSError:
        return None
    return target if any(_under(target, base) for base in SHARED_TMP) else None


def _made(absolute: str) -> None:
    """Remember a place under the shared ``/tmp`` that this process creates."""
    target = _shared(absolute)
    if target is not None:
        MADE.add(target)


def _foreign(absolute: str) -> bool:
    """Whether ``absolute`` is under the shared ``/tmp`` and neither made by this process nor inside a place it made."""
    target = _shared(absolute)
    # Checkout inputs are fingerprinted separately, including when the checkout
    # lives in /tmp. Do not exempt /tmp itself if it was selected as the root.
    if target is not None and ROOT not in SHARED_TMP and _under(target, ROOT):
        return False
    return target is not None and not any(_under(target, made) for made in MADE)


def _from_conftest() -> bool:
    """Whether the open comes from the suite's own isolation guard in ``tests/conftest.py``."""
    guard = str(ROOT / "tests" / "conftest.py")
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_code.co_filename == guard:
            return True
        frame = frame.f_back
    return False


def _naming_the_foreign() -> bool:
    """Whether the listing is the one a coding box's profile is made from (`isolation.toolchain.private_trees`): the names in the shared
    ``/tmp`` are only refused to the box, so no result of a test depends on which they are."""
    own = str(ROOT / "src" / "poolhouse" / "isolation" / "toolchain.py")
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_code.co_filename == own and frame.f_code.co_name == "private_trees":
            return True
        frame = frame.f_back
    return False


def _note_path(bucket: dict, absolute: str, kind: str) -> None:
    """Record a path the test read or probed, and the target of a symlink on the way to it."""
    lexical = Path(absolute)
    rel = _source_of(absolute)
    if not rel:
        return
    bucket[kind].add(rel)
    if kind == "reads" and rel.split("/", 1)[0] in BUILT_DIRS and rel not in bucket["stamps"]:
        with contextlib.suppress(OSError):
            seen = Path(absolute).stat()
            bucket["stamps"][rel] = [seen.st_mtime_ns, seen.st_size]
    try:
        relative = lexical.relative_to(ROOT)
    except ValueError:
        return
    here = ROOT
    for part in relative.parts:
        here = here / part
        if here.is_symlink():
            bucket["links"][here.relative_to(ROOT).as_posix()] = str(here.readlink())


def _audit(event: str, args: tuple) -> None:
    if BUSY or not (CURRENT or event == "os.mkdir"):
        return
    BUSY.append(True)
    try:
        if event == "os.mkdir" and args and isinstance(args[0], PATHS):
            _made(_resolve(args[0], args[2] if len(args) > 2 else None))
        if not CURRENT:
            return
        bucket = _entry(CURRENT[-1])
        if event == "open" and isinstance(args[0], PATHS):
            absolute = _resolve(args[0], _open_directory(args))
            writing = _writing(args[1], args[2])
            if writing and not _write_ok(absolute):
                bucket["violations"].add(f"wrote {absolute}")
            elif writing:
                _made(absolute)
            else:
                _note_path(bucket, absolute, "reads")
                if _foreign(absolute):
                    bucket["violations"].add(f"read {absolute}, in the shared /tmp and not made by this run")
            if any(_under(Path(absolute), base) for base in REAL_STATE) and (writing or not _from_conftest()):
                bucket["violations"].add(f"touched {absolute}")
        elif event == "sqlite3.connect" and args and isinstance(args[0], PATHS) and not _text(args[0]).startswith(
                (":memory:", "file:")):
            _note_path(bucket, _resolve(args[0]), "reads")
        elif event in ("os.listdir", "os.scandir") and args and isinstance(args[0], (str, bytes, os.PathLike)):
            listed = str(Path(_text(args[0])).absolute())
            rel = _source_of(listed + "/x")
            if rel:
                bucket["dirs"].add(Path(rel).parent.as_posix())
            if _foreign(listed) and not _naming_the_foreign():
                bucket["violations"].add(f"listed {listed}, in the shared /tmp and not made by this run")
        elif event in MUTATING:
            fds = DIR_FDS.get(event, ())
            for place, index in enumerate(MUTATING[event]):
                if len(args) > index and isinstance(args[index], PATHS):
                    fd = args[fds[place]] if place < len(fds) and len(args) > fds[place] else None
                    absolute = _resolve(args[index], fd)
                    if absolute and event == "os.remove" and Path(absolute).is_symlink():
                        absolute = str(Path(absolute).parent)   # removing a link writes the folder that holds it, never what it names
                    if absolute and not _write_ok(absolute) and not (event == "os.mkdir" and Path(absolute).is_dir()):
                        bucket["violations"].add(f"{event.split('.')[-1]} {absolute}")
    finally:
        BUSY.pop()


def _open_directory(arguments: tuple) -> object:
    stack = getattr(OPEN_CALLS, "stack", ())
    if not stack or len(arguments) < 3 or arguments[1] is not None:
        return None
    path, flags, descriptor = stack[-1]
    cloexec = getattr(os, "O_CLOEXEC", 0)
    if _text(arguments[0]) == _text(path) and (arguments[2] & ~cloexec) == (flags & ~cloexec):
        return descriptor
    return None


def _probe_open(original):
    @functools.wraps(original)
    def wrapper(path, flags, mode=0o777, *, dir_fd=None):
        stack = getattr(OPEN_CALLS, "stack", None)
        if stack is None:
            stack = OPEN_CALLS.stack = []
        stack.append((path, flags, dir_fd))
        try:
            return original(path, flags, mode, dir_fd=dir_fd)
        finally:
            stack.pop()
    return wrapper


def _note_probe(path: object, dir_fd: object) -> None:
    if CURRENT and not BUSY and isinstance(path, PATHS):
        BUSY.append(True)
        try:
            absolute = _resolve(path, dir_fd)
            if absolute:
                _note_path(_entry(CURRENT[-1]), absolute, "stats")
        finally:
            BUSY.pop()


def _cannot_alias(result: os.stat_result, raw: str) -> bool:
    """True when no checkout file can be read through the descriptor.

    A pipe, socket or device is never a file. A directory or a regular file with a single link whose canonical
    path lies outside the checkout is not a checkout file, and a hard link to one would have a second link.
    """
    mode = result.st_mode
    if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
        return True
    if not raw or not Path(raw).is_absolute() or _under(Path(os.path.realpath(raw)), ROOT):
        return False
    return stat.S_ISDIR(mode) or result.st_nlink == 1


def _note_descriptor(descriptor: int, result: os.stat_result, original, infrastructure: bool = False) -> None:
    bucket = _entry(CURRENT[-1])
    if BUSY:
        bucket["unobserved"].add("fstat during another probe")
        return
    BUSY.append(True)
    try:
        raw = _fd_path(descriptor)
        if infrastructure and _cannot_alias(result, raw):
            return
        path = Path(raw)
        if not raw or not path.is_absolute() or path.resolve(strict=True) != path:
            bucket["unobserved"].add("fstat without a canonical path")
            return
        rel = _source_of(raw)
        fields = stat_fields(result)
        if (not rel or not stat.S_ISREG(result.st_mode)
                or fields != stat_fields(_STAT(path))
                or fields != stat_fields(original(descriptor))):
            bucket["unobserved"].add("fstat without a stable checkout file")
            return
        previous = bucket["fd_stats"].get(rel, fields)
        bucket["fd_stats"][rel] = fields if previous == fields else None
        if previous != fields:
            bucket["unobserved"].add("fstat metadata changed during execution")
        _note_path(bucket, raw, "reads")
        _note_path(bucket, raw, "stats")
        if (path.resolve(strict=True) != path or fields != stat_fields(_STAT(path))
                or fields != stat_fields(original(descriptor))):
            bucket["unobserved"].add("fstat changed during observation")
    except (OSError, ValueError, TypeError):
        import traceback
        open("/tmp/diag_fstat.txt", "a").write("DIAGFSTAT " + repr(locals().get("raw")) + "\n" + traceback.format_exc() + "\n")
        bucket["unobserved"].add("fstat observation unavailable")
    finally:
        BUSY.pop()


def _probe_fstat(original):
    @functools.wraps(original)
    def wrapper(fd):
        try:
            result = original(fd)
        except (OSError, ValueError, TypeError, OverflowError):
            if CURRENT:
                _entry(CURRENT[-1])["unobserved"].add("fstat failed")
            raise
        if CURRENT:
            if type(fd) is int:
                caller = Path(sys._getframe(1).f_code.co_filename)
                _note_descriptor(fd, result, original, not any(_under(caller, base) for base in (ROOT / "tests", _OWN_TESTS)))
            else:
                _entry(CURRENT[-1])["unobserved"].add("fstat with an indirect descriptor")
        return result
    return wrapper


def _probe_stat(original):
    @functools.wraps(original)
    def wrapper(path, *, dir_fd=None, follow_symlinks=True):
        _note_probe(path, dir_fd)
        return original(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
    return wrapper


def _probe_lstat(original):
    @functools.wraps(original)
    def wrapper(path, *, dir_fd=None):
        _note_probe(path, dir_fd)
        return original(path, dir_fd=dir_fd)
    return wrapper


def _probe_access(original):
    @functools.wraps(original)
    def wrapper(path, mode, *, dir_fd=None, effective_ids=False, follow_symlinks=True):
        _note_probe(path, dir_fd)
        return original(path, mode, dir_fd=dir_fd, effective_ids=effective_ids, follow_symlinks=follow_symlinks)
    return wrapper


if ENABLED:
    sys.addaudithook(_audit)
    for _name, _make in (("fstat", _probe_fstat), ("stat", _probe_stat), ("lstat", _probe_lstat),
                         ("access", _probe_access), ("open", _probe_open)):
        _original = getattr(os, _name)
        _wrapper = _make(_original)
        for _support in (os.supports_follow_symlinks, os.supports_effective_ids, os.supports_dir_fd,
                         os.supports_fd):
            if _original in _support:
                _support.add(_wrapper)
        setattr(os, _name, _wrapper)


def _loaded() -> set[str]:
    return {getattr(m, "__file__", None) or "" for m in list(sys.modules.values())}


def _enter(rel: str) -> set[str]:
    before = _loaded()
    CURRENT.append(rel)
    return before


def _leave(rel: str, before: set[str]) -> None:
    CURRENT.pop()
    bucket = _entry(rel)
    for path in _loaded() - before:
        source = _source_of(path) if path else ""
        if source:
            bucket["reads"].add(source)


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    path = getattr(collector, "path", None)
    rel = _source_of(str(path)) if ENABLED and isinstance(collector, pytest.Module) and path is not None else ""
    before = _enter(rel) if rel else set()
    try:
        yield
    finally:
        if rel:
            _leave(rel, before)


@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):
    shared = ENABLED and fixturedef.scope != "function"
    before = _enter(SHARED) if shared else set()
    try:
        yield
    finally:
        if shared:
            _leave(SHARED, before)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    rel = _source_of(str(item.path)) if ENABLED else ""
    if rel:
        _entry(rel)["marks"].update(m.name for m in item.iter_markers())
    before = _enter(rel) if rel else set()
    try:
        yield
    finally:
        if rel:
            _leave(rel, before)


def pytest_collection_finish(session):
    if ENABLED:
        for item in session.items:
            rel = _source_of(str(item.path))
            if rel:
                _entry(rel)["collected"] += 1


def pytest_runtest_logreport(report):
    if ENABLED and report.skipped:
        _entry(report.nodeid.split("::")[0])["skipped"] = True


def pytest_warning_recorded(warning_message, when, nodeid, location):
    if ENABLED and "isolation" in str(warning_message.message).lower():
        _entry(nodeid.split("::")[0] or "?")["violations"].add(f"warning: {warning_message.message}")


@pytest.hookimpl(optionalhook=True)
def pytest_testnodeready(node):
    NODES.add(node.gateway.id)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    if error:
        DIED.append(node.gateway.id)


def pytest_sessionfinish(session):
    if not ENABLED:
        return
    RECORD.mkdir(parents=True, exist_ok=True)
    worker = getattr(session.config, "workerinput", {}).get("workerid", "")
    meta = {"worker": worker} if worker else {"nodes": sorted(NODES), "died": DIED}
    files = {rel: {k: sorted(v) if isinstance(v, set) else v for k, v in row.items()} for rel, row in FILES.items()}
    (RECORD / f"{os.getpid()}.json").write_text(json.dumps({"meta": meta, "files": files}), encoding="utf-8")
