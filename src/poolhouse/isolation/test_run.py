"""The tests a confined session asks for (a `test` frame of the session bridge), run by the launcher outside its box, fenced
(`isolation.test_fence`), on a copy of its stage.

Only a project's test entry point runs: ``scripts/test``, or ``poolhouse test`` where the stage carries ``scripts/testrun.py``. Each run is in a copy of the stage made when it is asked (an APFS clone on macOS),
without the secret files the stage held and nobody committed (`_secrets`), under the fence's Seatbelt profile, its own home and Poolhouse state and an allow-listed environment. Every test runs under that profile, one
that applies Seatbelt itself too (`isolation.test_nest`). The exit status, the end of the output and the whole output's digest are kept by the
launcher (`Ran`), and only those are evidence of a run (`since`); what the box prints of it is not.

A run longer than a shell command of the box may take (`FOLLOW`, under `BOX_WALL_MAX_S`) goes on, under an id the launcher answers `wait` and `result` for. What a run
starts is followed and marked; the launch's end (`stop`) ends it, a submitted job included, and the next launch sweeps one that died (`sweep`).
Only a process the runs were seen to start, or one begun since they did that is positively theirs (`_marked`), is ever signalled.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil

from poolhouse import files, home as state_home, platform, procscan, runtime_git, secretpaths, testentry
from poolhouse.isolation import test_fence
from poolhouse.isolation.environment import BOX_WALL_MAX_S, TESTS as ENV
from poolhouse.sandbox import process_tree
from poolhouse.serve import process as serve_process

__all__ = ["ENTRY", "ENV", "OUTPUT", "OWN", "Ran", "Runs", "command_of", "sweep"]

ENTRY = "scripts/test"
"""The test entry point of a project, by convention: a program of the copy."""
OWN = ("poolhouse", "test")
"""The test command of a project that carries `RUNNER`: the copy's own runner, started as `poolhouse.test_cli` starts it."""
RUNNER = testentry.RUNNER.as_posix()
OUTPUT = 64_000
"""The characters of a run's output that are handed back: its end, where every test runner prints its summary."""
MOST_WORDS, MOST_CHARS = 4096, 200_000
MOST_SECONDS = 4 * 3600.0
"""The longest a pass goes on, past which it and what it was seen to start are ended: longer than a whole tier set takes on this computer."""
STALLED = 10.0
"""Seconds without one of its killed processes ending after which the wait for the rest of them is given up."""
CLOCK_ROUNDING = 2.0
"""Seconds before the runs began that a start time is still read as since then, for a process table that rounds start times down."""
MOST_RUNS = 2
"""Runs of one session at a time; another waits for one to end. A question about a job is no run."""
FOLLOW = BOX_WALL_MAX_S - 60.0
"""The longest a call waits for its run before it says that the run goes on: under the wall-clock limit Claude Code puts on a command of the box
(`BOX_WALL_MAX_S`), which ends a command there whatever it prints."""
STILL = 75
"""The exit status of a call whose run goes on (``EX_TEMPFAIL``)."""
GOING = ("poolhouse: this run is still going after {waited:.0f}s, longer than a shell command here may take. It goes on outside the box; ask "
         "for its result with:\n    {entry} wait {ident}\n(`{entry} cancel {ident}` ends it). Its output so far ends:\n{tail}\n")
SO_FAR = 4000
"""The characters of a going run's output that are shown."""
PREFIX = "poolhouse-tests-"
INSTALLED = secretpaths.SKIP_DIRS - {".worktrees", "worktrees"}
"""The folders of a stage not looked in for secret files: git's own and those of installed programs and tools' caches, whose certificate
bundles are named as keys are."""
JOB_QUERIES = ("wait", "result", "status", "cancel", "subscribe")
"""The test entry point's commands that ask about a job by its id."""
JOB = re.compile(r"^(\d{8}-\d{6}-[0-9a-f]{4})$", re.MULTILINE)
"""The id a ``submit`` prints on a line of its own."""
MARKER = "POOLHOUSE_TEST_RUN"
LIVE = "live"
"""The suffix of the file, named for a session's runs' token, that says the session is live and holds when its runs began (`sweep`)."""
UNNESTED = "\npoolhouse: a test that applies a sandbox of its own fails in this run: {why}\n"
COPY = ["/bin/cp", "-cRp"] if sys.platform == "darwin" else ["/bin/cp", "-a", "--reflink=auto"]


@dataclass(frozen=True, slots=True)
class Ran:
    """One run as the launcher made it: the command, when it began and ended, its exit status (124 when it was ended at `MOST_SECONDS`), the end
    of what it printed, its whole size, the digest of all of it and where it is kept."""

    argv: tuple[str, ...]
    began: float
    ended: float
    exit: int
    output: str
    size: int
    digest: str
    log: str


@dataclass(slots=True)
class _Going:
    """One command as it runs: what was asked and where its output is written; once ``done``, its exit status or what failed it."""

    words: tuple[str, ...]
    began: float
    log: Path
    done: threading.Event = field(default_factory=threading.Event)
    ended: float = 0.0
    exit: int = 0
    failed: Exception | None = None
    tree: process_tree.Tree | None = None
    told: bool = False
    """Whether its result was handed to the session, and so is kept as a run that was made."""


def command_of(argv: object) -> list[str]:
    """``argv`` as a test command: ``scripts/test`` or ``poolhouse test`` and its words, texts with no NUL, of a bounded size. ValueError names
    what is wrong, never the text."""
    if not isinstance(argv, list) or not argv or not all(isinstance(each, str) for each in argv):
        raise ValueError("a test command is a list of words")
    if len(argv) > MOST_WORDS or sum(len(each) for each in argv) > MOST_CHARS or any("\0" in each for each in argv):
        raise ValueError("that test command is too long")
    if argv[0] != ENTRY and tuple(argv[:2]) != OWN:
        raise ValueError(f"only the project's {ENTRY} or `{' '.join(OWN)}` runs outside the box")
    return list(argv)


def _entry(words: Sequence[str]) -> int:
    """How many of the words of a test command (`command_of`) name the entry point; the rest is what it is asked."""
    return 1 if words[0] == ENTRY else len(OWN)


def _asked(words: Sequence[str]) -> list[str]:
    return list(words[_entry(words):])


def _is_query(asked: Sequence[str]) -> bool:
    return bool(asked) and asked[0] in JOB_QUERIES


def _inside(copy: Path, name: bytes) -> int | None:
    """A descriptor of the folder of ``name`` inside ``copy``, made where missing, every part of it opened without following a link; None when a
    part is a link or no folder."""
    parts = Path(os.fsdecode(name)).parts
    if not parts or any(each in ("..", ".") for each in parts) or Path(os.fsdecode(name)).is_absolute():
        return None
    folder = os.open(copy, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, 0o755, dir_fd=folder)
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = inner
    except OSError:
        os.close(folder)
        return None
    return folder


def _real(path: Path, kind: int) -> bool:
    """Whether ``path`` is, itself and not through a link, of ``kind`` (`stat.S_ISDIR`'s mode bits)."""
    try:
        return stat.S_IFMT(os.lstat(path).st_mode) == kind
    except OSError:
        return False


@contextlib.contextmanager
def _git_of(copy: Path) -> Iterator[dict[str, str] | None]:
    """The environment launcher git reads ``copy``'s index and objects by and nothing else of it: a git folder of the launcher's own, outside
    every run, with no setting but its own, so that no setting the stage holds (a program to start, a remote to fetch from, a link to follow)
    is read. None where the copy's git folder is not one: a link, no objects folder of its own, objects borrowed from elsewhere."""
    dot = copy / ".git"
    if not (_real(dot, stat.S_IFDIR) and _real(dot / "objects", stat.S_IFDIR) and _real(dot / "index", stat.S_IFREG)) or os.path.lexists(
            dot / "objects" / "info" / "alternates"):
        yield None
        return
    with tempfile.TemporaryDirectory(prefix=f"{PREFIX}git-") as made:
        own = Path(made)
        for each in ("objects", "refs"):
            (own / each).mkdir()
        (own / "HEAD").write_text("ref: refs/heads/none\n", encoding="ascii")
        (own / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="ascii")
        yield {"PATH": os.environ.get("PATH", os.defpath), "HOME": made, "GIT_DIR": made, "GIT_INDEX_FILE": str(dot / "index"),
               "GIT_OBJECT_DIRECTORY": str(dot / "objects"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "none"}


def _listed(env: dict[str, str]) -> list[tuple[bytes, bytes, str, bytes]]:
    """Each file the index of ``env`` (`_git_of`) holds: its tag (``S`` where it is skip-worktree), mode, object name and path."""
    listed = runtime_git.run(env["GIT_DIR"], "ls-files", "-z", "-s", "-v", env=env, timeout=120, decode=None).stdout
    rows = (row.partition(b" ") for row in listed.split(b"\0"))
    split = ((tag, rest.partition(b"\t")) for tag, _, rest in rows)
    return [(tag, meta.split(b" ")[0], meta.split(b" ")[1].decode(), name) for tag, (meta, _, name) in split if name]


def _blob(path: Path, width: int) -> str:
    """The object name of ``width`` digits git gives what ``path`` itself holds, a link's target or a file's bytes; empty for anything else."""
    try:
        if path.is_symlink():
            data = os.fsencode(path.readlink())
        elif _real(path, stat.S_IFREG):
            data = path.read_bytes()
        else:
            return ""
    except OSError:
        return ""
    return hashlib.new("sha1" if width == 40 else "sha256", b"blob %d\0%s" % (len(data), data)).hexdigest()


def _secrets(stage: Path) -> frozenset[str]:
    """The files of ``stage``, by their path in it, under a credential's name (`secretpaths.name_hit`) that its index does not hold as they
    stand: a project's `.env`, key or certificate that nobody committed, which no run reads. They are found as the runs begin, before the
    session can write one of its own. No link is followed, and the folders of `INSTALLED` are not looked in."""
    held: dict[str, str] = {}
    with _git_of(stage) as env:
        if env is not None:
            held = {os.fsdecode(name): blob for _, _, blob, name in _listed(env)}
    found = set()
    for folder, folders, names in os.walk(stage):
        folders[:] = [each for each in folders if each not in INSTALLED]
        for name in (*names, *(each for each in folders if Path(folder, each).is_symlink())):
            path = Path(folder, name)
            relative = path.relative_to(stage).as_posix()
            if secretpaths.name_hit(relative) and (relative not in held or _blob(path, len(held[relative])) != held[relative]):
                found.add(relative)
    return frozenset(found)


def _without(copy: Path, names: frozenset[str]) -> None:
    """Remove from ``copy`` each file or link whose path in it is one of ``names``, following no link."""
    for folder, folders, held, descriptor in os.fwalk(copy):
        for name in (*held, *folders):
            if (Path(folder, name).relative_to(copy).as_posix() in names
                    and not stat.S_ISDIR(os.stat(name, dir_fd=descriptor, follow_symlinks=False).st_mode)):
                os.unlink(name, dir_fd=descriptor)


def _given_back(copy: Path) -> None:
    """Write into ``copy`` the committed files a stage is not given (`history.give` marks them skip-worktree: a credential's name, a control
    name), as its own index holds them, so a test that reads one (a contract schema named for credentials) finds it. They are in the stage's
    ``.git``, which the box reads, so nothing the session could not read is added; a file the session deleted is not marked and stays gone. No
    part of a path is followed out of the copy, and git reads no setting of the copy's (`_git_of`)."""
    with _git_of(copy) as env:
        if env is None:
            return
        for tag, mode, blob, name in _listed(env):
            if tag != b"S" or mode not in (b"100644", b"100755"):
                continue
            folder = _inside(copy, name)
            if folder is None:
                continue
            try:
                read = runtime_git.run(env["GIT_DIR"], "cat-file", "blob", blob, env=env, timeout=120, decode=None)
                if read.returncode:
                    continue
                data = read.stdout
                made = os.open(Path(os.fsdecode(name)).name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                               0o755 if mode == b"100755" else 0o644, dir_fd=folder)
                with os.fdopen(made, "wb") as out:
                    out.write(data)
            except FileExistsError:
                pass
            finally:
                os.close(folder)


def _named(copy: Path, origin: str) -> None:
    """Name ``origin`` the copy's remote, writing its git settings file alone, never through a link, with launcher git that reads no other."""
    config = copy / ".git" / "config"
    if not _real(copy / ".git", stat.S_IFDIR):
        return
    if os.path.lexists(config) and not _real(config, stat.S_IFREG):
        config.unlink()
    with _git_of(copy) as env:
        clean = env or {"PATH": os.environ.get("PATH", os.defpath), "HOME": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        runtime_git.git(copy, "config", "--file", str(config), "remote.origin.url", origin, env=clean, timeout=60)


def _forwards(stage: Path) -> bool:
    """Whether the project's test entry point, as the stage holds it now, hands a box's command to the launcher: `poolhouse test` does
    (`poolhouse.test_cli`) for a stage that carries `RUNNER`, and a ``scripts/test`` that names `ENV`."""
    if (stage / RUNNER).is_file() and not (stage / RUNNER).is_symlink():
        return True
    entry = stage / ENTRY
    return entry.is_file() and not entry.is_symlink() and ENV in entry.read_text(encoding="utf-8", errors="replace")


def _marked(token: str, since: float) -> list[psutil.Process]:
    """The running processes that are positively of the runs ``token`` names, which began at ``since``: this account's, begun since then, and
    either under their fence's profile (`test_fence.marked`, whatever it runs) or, where there is no profile, holding the token in their
    environment. Each is signalled only while it is still the process looked at (`psutil.Process.kill`)."""
    found = []
    for each in serve_process.begun_since(since - CLOCK_ROUNDING):
        with contextlib.suppress(*procscan.UNREADABLE, AttributeError):
            if (sys.platform == "darwin" and test_fence.marked(each.pid, token)) or each.environ().get(MARKER) == token:
                found.append(each)
    return found


def _end(processes: Sequence[psutil.Process]) -> None:
    for each in processes:
        with contextlib.suppress(psutil.Error):
            each.kill()
    psutil.wait_procs(list(processes), timeout=STALLED)


def _ours(root: object) -> Path | None:
    """``root`` as a folder of a session's runs: a name the launcher gives one, directly in its temporary folder; None for anything else."""
    folder = Path(root) if isinstance(root, str) else None
    if folder is None or folder.parent != Path(os.path.realpath(tempfile.gettempdir())) or not folder.name.startswith(PREFIX):
        return None
    return folder


def sweep() -> None:
    """End what a launch that is gone left of its runs, and remove what it made: what is ended, removed and untagged is read from the
    launcher's own record of the runs (`_tokens`), which no run writes, never from a name a run could have made."""
    for kept in _tokens().glob(f"*.{LIVE}"):
        if not kept.stem.split("-")[0].isdigit() or psutil.pid_exists(int(kept.stem.split("-")[0])):
            continue
        try:
            held = json.loads(kept.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            held = {}
        held = held if isinstance(held, dict) else {}
        with contextlib.suppress(OSError, TypeError, ValueError):   # no start time to be read: nothing is positively theirs
            _end(_marked(kept.stem, float(held["began"])))
        for tag in held.get("tags", []) if isinstance(held.get("tags"), list) else []:
            with contextlib.suppress(OSError, TypeError, ValueError):
                test_fence.remove_tagged(tag)
        if (root := _ours(held.get("root"))) is not None:
            shutil.rmtree(root, ignore_errors=True)
        kept.unlink(missing_ok=True)


def _tokens() -> Path:
    """Where each live session's runs' token is kept, in the launcher's state, which no run writes: what the sweep of a launch that died reads."""
    return state_home.state("isolation") / "test-runs"


class Runs:
    """The test runs of one session over ``stage``. Each run has a folder of its own (`test_fence.Fence`) in one only the launcher writes,
    made afresh and prepared before the run starts, so no run writes another's copy. They are kept until `stop`, so a job a run submitted still
    has its tree when the session waits for it; ``ran`` is every run as the launcher made it, in order."""

    def __init__(self, stage: str, reads: Sequence[str] = (), python: str = "python3") -> None:
        sweep()
        self.stage = Path(stage)
        self.python = python
        """The Python a copy that carries the package runs it on: by name, the first on the run's ``PATH``, its own environment's."""
        self.reads = tuple(reads)
        """What every run reads beside what it needs (`test_fence.Fence.reads`): what the session's own box was given."""
        self.secrets = _secrets(self.stage)
        """The secret files the stage held as the runs began, which no run's copy keeps (`_secrets`)."""
        self.forwards = _forwards(self.stage)
        """Whether a box's test command is run by this launcher, so that one it never ran did not happen as printed."""
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix=f"{PREFIX}{os.getpid()}-")))
        """The folder of every run's own, which no run writes."""
        self.fences: list[test_fence.Fence] = []
        """The fence of each run, in order."""
        self.marker = f"{os.getpid()}-{secrets.token_hex(8)}"
        self.began = time.time()
        self.logs = _tokens()
        """Where the whole output of every run is kept, named in the activity record (`isolation.test_run`), for the lead to read."""
        self.logs.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._trees: list[process_tree.Tree] = []
        """The processes of each pass, followed from its start."""
        self.origin = f"poolhouse-test-runs:{secrets.token_hex(8)}"
        """The origin every copy of this session names, so that its copies are one project to the test runner."""
        self.ran: list[Ran] = []
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MOST_RUNS)
        self._count = 0
        self._jobs: dict[str, tuple[Path, test_fence.Fence]] = {}
        """The copy each submitted job of kind test runs in, and its run's fence, by its id."""
        self._followed: dict[str, _Going] = {}
        """The runs that went past their call, by the id each was given."""
        self.went: list[str] = []
        """Those ids, in order: what a record notes the files of, for the answer that comes later."""
        self._keep()

    def _keep(self) -> None:
        """Write what the sweep of this launch, should it die, ends and removes: when the runs began, their folder and every run's tag."""
        held = {"began": self.began, "root": str(self.root), "tags": [each.tag for each in self.fences]}
        files.write_json(self.logs / f"{self.marker}.{LIVE}", held, indent=None)

    def since(self, count: int) -> list[Ran]:
        """The runs made after the first ``count``."""
        with self._lock:
            return self.ran[count:]

    def _copy(self) -> tuple[Path, test_fence.Fence]:
        """A fresh run's copy of the stage and its fence: its folder made by this call alone (it fails where the name is taken), the copy made
        and prepared there before any run may write it."""
        with self._lock:
            self._count += 1
            folder = self.root / str(self._count)
        folder.mkdir(mode=0o700)   # never one that is there
        copy = folder / "copy"
        try:
            subprocess.run([*COPY, str(self.stage), str(copy)], check=True, capture_output=True, timeout=600)
            _without(copy, self.secrets)
            _given_back(copy)
            _named(copy, self.origin)
        except (subprocess.SubprocessError, RuntimeError) as why:   # the bridge answers an OSError with its fixed sentence, and the detail goes to its log
            raise OSError(f"the stage could not be copied for a test run: {why}") from why
        fence = test_fence.Fence(folder, programs=self.root, reads=self.reads)
        with self._lock:
            self.fences.append(fence)
            self._keep()
        return copy, fence

    def _where(self, words: list[str]) -> tuple[Path, test_fence.Fence]:
        """The copy ``words`` run in and its fence: for a question about a job a run submitted, the run that submitted it; else a fresh one."""
        asked = _asked(words)
        if len(asked) > 1 and _is_query(asked):
            with self._lock:
                held = self._jobs.get(asked[1])
            if held is not None:
                return held
        return self._copy()

    def __call__(self, argv: Sequence[str]) -> Mapping[str, Any]:
        """Run ``argv`` in its copy of the stage (`_where`): its exit status, the end of what was printed, whether that end is all of it, and
        where it is kept. Where it has not ended within `FOLLOW`, exit status `STILL` and the id to ask by (`_follow`); a question about such
        an id is answered here."""
        words = command_of(list(argv))
        asked = _asked(words)
        if len(asked) > 1 and _is_query(asked):
            with self._lock:
                held = self._followed.get(asked[1])
            if held is not None:
                return self._follow(asked[1], held, words)
        going = _Going(tuple(words), time.time(), self.logs / f"{os.getpid()}-{secrets.token_hex(8)}.log")
        going.log.touch(mode=0o600)
        threading.Thread(target=self._run, args=(going,), daemon=True, name="poolhouse-test-run").start()
        if going.done.wait(FOLLOW):
            return self._result(going)
        ident = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"   # the form of a job's id, so that a record reads it as one
        with self._lock:
            self._followed[ident] = going
            self.went.append(ident)
        return self._still(ident, going)

    def _follow(self, ident: str, going: _Going, words: list[str]) -> Mapping[str, Any]:
        """``wait``, ``result``, ``status`` or ``cancel`` of a run that went past its call."""
        verb = _asked(words)[0]
        if verb == "cancel":
            if going.tree is not None:
                process_tree.end(going.tree, stalled=STALLED)
            going.done.wait(STALLED)
        asked = words[words.index("--timeout") + 1] if "--timeout" in words[:-1] else ""
        seconds = 0.0 if verb == "status" else min(float(asked), FOLLOW) if asked.replace(".", "", 1).isdigit() else FOLLOW
        return self._result(going) if going.done.wait(seconds) else self._still(ident, going)

    def _still(self, ident: str, going: _Going) -> Mapping[str, Any]:
        with going.log.open("rb") as out:
            out.seek(max(out.seek(0, os.SEEK_END) - SO_FAR, 0))
            tail = out.read().decode("utf-8", errors="replace")
        said = GOING.format(waited=time.time() - going.began, ident=ident, tail=tail, entry=" ".join(going.words[:_entry(going.words)]))
        return {"exit": STILL, "output": said, "whole": True, "log": str(going.log), "digest": ""}

    def _result(self, going: _Going) -> Mapping[str, Any]:
        """What the ended run ``going`` printed and how it ended, kept as a run that was made the first time it is told."""
        if going.failed is not None:
            raise going.failed
        with going.log.open("rb") as out:
            size = out.seek(0, os.SEEK_END)
            out.seek(0)
            digest = hashlib.file_digest(out, "sha256").hexdigest()
            out.seek(max(size - OUTPUT * 4, 0))
            text = out.read().decode("utf-8", errors="replace")
        ran = Ran(going.words, going.began, going.ended, going.exit, text[-OUTPUT:], size, digest, str(going.log))
        with self._lock:
            if not going.told:
                going.told = True
                self.ran.append(ran)
        return {"exit": ran.exit, "output": ran.output, "whole": size <= OUTPUT and len(text) <= OUTPUT, "log": ran.log, "digest": digest}

    def _run(self, going: _Going) -> None:
        """Make the run ``going`` asks for, and say in it how it ended."""
        words = list(going.words)
        asked = _asked(words)
        try:
            with contextlib.nullcontext() if _is_query(asked) else self._slots:
                copy, fence = self._where(words)
                with going.log.open("r+b") as out:
                    going.exit = self._once(going, copy, fence, out)
                    if fence.unnested:
                        out.seek(0, os.SEEK_END)
                        out.write(UNNESTED.format(why=fence.unnested).encode())
            if asked[:1] == ["submit"] and going.exit == 0:
                with self._lock:
                    self._jobs.update(dict.fromkeys(JOB.findall(going.log.read_text(encoding="utf-8", errors="replace")), (copy, fence)))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, psutil.Error) as why:
            going.failed = why if isinstance(why, OSError | ValueError | RuntimeError) else OSError(str(why))
        finally:
            going.ended = time.time()
            going.done.set()

    def _once(self, going: _Going, copy: Path, fence: test_fence.Fence, out: Any) -> int:
        """Run ``going``'s command in ``copy`` under ``fence``, written to ``out``: its exit status, 124 when it was ended at `MOST_SECONDS`."""
        env = test_fence.environment(fence, copy, self.marker)
        words = list(going.words)
        if words[0] != ENTRY:
            if not (copy / RUNNER).is_file():
                raise ValueError(f"`{' '.join(OWN)}` runs outside the box only where the project carries {RUNNER}")
            # a copy that holds the package runs it on `python`; any other copy has no such package there, so the launcher's Python and
            # package run it
            words = testentry.command(*_asked(words), python=self.python if testentry.carries(copy) else "")
            env = testentry.environment(copy, env)
        argv = test_fence.wrapped(words, fence, self.marker) if sys.platform == "darwin" else words
        env["DEV_TEST_WRITE_DENY"] = "0"   # the fence denies more already, and the run's own state is what is left to write
        process = platform.start_process(argv, cwd=copy, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        going.tree = process_tree.follow(process.pid)
        with self._lock:
            self._trees.append(going.tree)
        try:
            return process.wait(timeout=MOST_SECONDS)
        except subprocess.TimeoutExpired:
            process_tree.end(going.tree, stalled=STALLED)
            with contextlib.suppress(OSError):
                platform.terminate_process_group(process, force=True)   # not waited for yet, so the group is still this run's own
            process.wait()
            out.seek(0, os.SEEK_END)
            out.write(f"\npoolhouse: the run was ended after {MOST_SECONDS:.0f}s\n".encode())
            return 124

    def stop(self) -> None:
        """End what the runs of this session left running, a submitted job among them, and remove the copies: the launch has ended."""
        with self._lock:
            trees, self._trees = self._trees, []
        for tree in trees:
            process_tree.end(tree, stalled=STALLED)
            process_tree.release(tree)
        _end(_marked(self.marker, self.began))
        with self._lock:
            fences = list(self.fences)
        for fence in fences:
            fence.close()
        shutil.rmtree(self.root, ignore_errors=True)
        (self.logs / f"{self.marker}.{LIVE}").unlink(missing_ok=True)
