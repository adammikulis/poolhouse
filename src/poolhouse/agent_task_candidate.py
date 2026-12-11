"""What an agent's passes changed: the change as a reviewer reads it, found by comparing the folder with the copy taken before the work."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from poolhouse import safelaunch, secretpaths
from poolhouse.activity import source_snapshot
from poolhouse.isolation import publication

__all__ = ["Edit", "Folder", "Reviewed", "diff", "git", "listed", "size", "stage", "stamp"]

SHOWN_BYTES = 512 << 10
"""The largest file whose lines a change shows; a larger one, or one that is not text, is only named."""
FOLDER_BYTES = 512 << 20
"""The most a folder may hold for a copy of it to be taken."""
CUT = "\n[the change is cut here: read the files themselves]"
_ROW = re.compile(r"(?:added|deleted|changed) .*? \((?:\+(\d+) -(\d+)|not shown: [^)]*)\)")
"""The line `diff` begins with for one file."""


@dataclass(frozen=True, slots=True)
class Edit:
    """One changed file: its path and where its bytes were before and are after, None on the side that has none."""

    path: str
    before: Path | None
    after: Path | None


def stamp(root: Path) -> str:
    """One short name for what the files of ``root`` (`listed`) are now: it differs once any of them, or which they are, does."""
    digest = hashlib.sha256()
    for name in listed(root):
        path = root / name
        if path.is_symlink():
            held = b"l" + os.fsencode(path.readlink())
        else:
            with path.open("rb") as stream:
                held = (b"x" if path.stat().st_mode & 0o111 else b"f") + hashlib.file_digest(stream, "sha256").digest()
        digest.update(os.fsencode(name) + b"\0" + held + b"\0")
    return digest.hexdigest()[:16]


def _held(path: Path | None) -> tuple[str, bytes] | None:
    """One side of a change as this process holds it: a link's target or a file's bytes, of a file too large to be shown only its digest."""
    if path is None:
        return None
    if path.is_symlink():
        return "link", os.fsencode(path.readlink())
    if path.stat().st_size > SHOWN_BYTES:
        with path.open("rb") as stream:
            return "file", b"\0" + hashlib.file_digest(stream, "sha256").digest()
    return "file", path.read_bytes()


def _walk(root: Path, aside: set[str] | None = None) -> list[str]:
    """Every name of every file and link that stands under ``root``, as `os` reads it and `.git` is left out; a folder git will not answer for is
    named in full, which is how `listed` reads it when there is no git. Given ``aside``, only the names off it — what a listing of the folder
    answers nothing of, which a pass may have written and made the folder's tools ignore."""   # PLUMBING-CARDED: what a listing need not answer
    return sorted(name for name in (                                # is what a pass may have made be ignored, and no round's
        (Path(folder) / each).relative_to(root).as_posix()         # copy may miss it
        for folder, dirs, names in os.walk(root) if not dirs.__setitem__(slice(None), [d for d in dirs if d != ".git"]) for each in names)
        if aside is None or name not in aside)


def _aside(root: Path, listed: set[str]) -> set[str]:
    """Every name that stands in ``root`` and is none of the folder's own listing ``listed``, as `os` reads them: a pass may have written a name,
    or changed one, and made the folder's tools take it to be ignored — which hides that work from every listing, every change and every reviewer's
    copy after the pass that did it. None of the project's plumbing or the folder's build junk, and none of what a reader cannot open at all, for
    such a name answers nothing in any round's copy either; every instruction or settings name is kept, for a round reads those as the work left
    them and no name may vanish from its copy because a listing answers nothing of it."""   # PLUMBING-CARDED: what a listing need not answer is
    return {name for name in _walk(root, listed)   # what a pass may have made be ignored, and no round's copy may miss it
            if not (secretpaths.name_hit(name) or publication.junk(name))
            and ((root / name).is_file() or (root / name).is_symlink())}


def _written(target: Path, held: tuple[str, bytes] | None) -> Path | None:
    """``held`` written at ``target``, for `diff` to read; None for a side that has no file."""
    if held is None:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    if held[0] == "link":
        target.symlink_to(os.fsdecode(held[1]))
    else:
        target.write_bytes(held[1])
    return target


class Reviewed:
    """The changed files ``found`` as one review was given them, so a later round or the fix pass its rejection goes to can be shown only what has
    changed since. A round reads its own copy ``read`` and nothing else — never the work's folder and never the state before the work, for a copy of
    the folder as the run found it holds none of what the passes left there — and what a later one is told comes from the bytes of that copy alone,
    name by name. A name the copy holds nowhere is one the round read nothing of: no state of it was ever shown to the round, so what stands of it
    now comes as pure added content — none of the state before the work, which no round was shown — or nothing, where none of the change stands any
    more. The bytes are read once, when the round began, and held in this process: a program the work runs can write any folder, and no folder read
    later answers for what this round read."""   # PLUMBING-CARDED

    def __init__(self, found: Sequence[Edit], read: Path) -> None:
        self.read_nothing: set[str] = set()   # each name the round read nothing of: it was shown no state of the name at all, so `since` has
        sides = {}   # none to change from — the folder holding it, or no folder holding it, was never among what the round was given. What
        for each in found:   # stands of it now can therefore only be what a pass wrote since, and comes onward as pure added content
            where = read / each.path   # what stands in the round's copy is what it read, whatever the folder holds since
            if os.path.lexists(where):   # and the bytes are read once now and held here, for a program the work runs can write any folder
                sides[each.path] = (_held(where), _held(where))   # what was shown to it, so no side of the change comes to it unasked
            else:   # a name the copy holds nowhere is one the round read nothing of, and none of the state before the work is its state either
                self.read_nothing.add(each.path)   # which no round was shown; a name read whole in the copy never joins this set
        self.sides = sides   # answered once, when the round read: the bytes its copy held, name by name, and nothing else of what it could see

    def since(self, found: Sequence[Edit]) -> str:
        """What differs between what this round read and the changed files ``found`` now, as `diff` gives it; a file put back is shown as changed
        back. Of a name the round read in its own copy, no state but the bytes it read there is carried onward: what a pass wrote after the round
        read comes as a change from what the round read, and none of the branch the run found does. A name the round read nothing of was shown to
        that round in no state at all, so it has none to change from: what stands of it now comes as pure added content, and where it stands no
        more it comes as nothing — for none of the state before the work, nor of the folder as it stands, was ever shown to a round. Shown the
        state before the work instead, a fix pass writes its own work again and the rounds end for want of progress."""   # PLUMBING-CARDED
        now = {each.path: each for each in found}
        with tempfile.TemporaryDirectory(prefix="poolhouse-reviewed-") as folder:
            made = []
            for path in sorted(self.sides.keys() | now.keys()):
                # what the round read of a name — in its copy, or nowhere in it — is the last word on its state until a pass writes after it read
                if path in self.sides:   # the bytes it read are the state it was shown; what the change holds of the name now answers for it
                    was, current = self.sides[path][0], _held(now[path].after) if path in now else None
                else:   # a name the round read nothing of was shown no state at all, so what stands of it now — what a pass wrote since, or the
                    was = None   # folder as its passes left it — comes as pure added content, and none of the branch the run found, which the
                    current = _held(now[path].after) if path in now else None   # round never saw, comes with it; a name none holds any more is
                if was != current:   # carried no state either, and comes as added if a pass writes it again
                    made.append(Edit(path, _written(Path(folder, "before", path), was), _written(Path(folder, "after", path), current)))
            return diff(made)


def _lines(path: Path | None) -> list[str] | None:
    """The lines of a side of a change; None for a file this does not show."""
    if path is None:
        return []
    try:
        if path.is_symlink():
            return [f"a link to {path.readlink()}\n"]
        if path.stat().st_size > SHOWN_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return None if b"\0" in data else data.decode("utf-8", "replace").splitlines(keepends=True)


def diff(changes: Sequence[Edit], limit: int = 0) -> str:
    """``changes`` as text: one line a file with the lines it gained and lost, then a unified diff of each; cut at ``limit`` characters."""
    if not changes:
        return "no file was changed"
    names, bodies = [], []
    for each in changes:
        mark = "added" if each.before is None else "deleted" if each.after is None else "changed"
        old, new = _lines(each.before), _lines(each.after)
        if old is None or new is None:
            names.append(f"{mark} {each.path} (not shown: too large or not text)")
            continue
        made = list(difflib.unified_diff(old, new, f"a/{each.path}" if each.before else "/dev/null",
                                         f"b/{each.path}" if each.after else "/dev/null"))
        added = sum(line.startswith("+") for line in made[2:])
        removed = sum(line.startswith("-") for line in made[2:])
        names.append(f"{mark} {each.path} (+{added} -{removed})")
        bodies.append("".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in made))
    text = "\n".join(names) + "\n\n" + "".join(bodies)
    return text[:limit] + CUT if limit and len(text) > limit else text


def size(text: str) -> str:
    """How big the change that `diff` gave as ``text`` is: its files and the lines they gained and lost; empty for a text that lists no file."""
    rows = [found for line in text.split("\n\n", 1)[0].splitlines() if (found := _ROW.fullmatch(line))]
    added, removed = (sum(int(each.group(side) or 0) for each in rows) for side in (1, 2))
    return f"{len(rows)} file(s), +{added} -{removed} lines" if rows else ""


def _run_git(folder: str | Path, command: str, args: Sequence[str], env: Mapping[str, str] | None = None) -> bytes:
    """Run one named Git operation in a closed environment."""
    program = safelaunch.which("git")
    if not program:
        raise ValueError("git is not installed")
    options = {"status": ("--ignore-submodules=dirty",),
               "diff": ("--ignore-submodules=dirty", "--submodule=short", "--no-ext-diff", "--no-textconv")}
    args = list(args)
    boundary = args.index("--") if "--" in args else len(args)
    args[boundary:boundary] = options.get(command, ())
    argv = [program, "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "commit.gpgSign=false",
            "--literal-pathspecs", "--no-optional-locks", "-C", str(folder), command, *args]
    try:
        done = subprocess.run(argv, env={**source_snapshot.git_environment(), **(env or {})}, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=120, check=False)
    except subprocess.TimeoutExpired as why:
        raise ValueError(f"git did not end within {why.timeout:.0f}s") from why
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ValueError(f"git failed with status {done.returncode}" + (f": {said[-1][:200]}" if said else ""))
    return done.stdout


def git(folder: str | Path, command: str, *args: str, env: Mapping[str, str] | None = None) -> bytes:
    """Read or operate on Git metadata. Snapshot staging is provided separately by `stage`."""
    if command.startswith("-") or command == "add":
        raise ValueError("expected a Git operation; use stage for snapshot files")
    return _run_git(folder, command, args, env)


def stage(folder: str | Path, path: str, index: Path) -> None:
    """Stage one literal snapshot path in the caller-owned temporary index, never the checkout's index."""
    env = {"GIT_INDEX_FILE": str(index)}
    top = Path(os.fsdecode(git(folder, "rev-parse", "--show-toplevel", env=env).removesuffix(b"\n")))
    marked = []
    for row in git(top, "ls-files", "-s", "-v", "-z", env=env).split(b"\0"):
        fields, _, name = row.partition(b"\t")
        if not fields.startswith(b"H 160000 "):
            continue
        nested = top / os.fsdecode(name)
        if not os.path.lexists(nested / ".git"):
            continue
        try:
            head = _run_git(nested, "rev-parse", ("--verify", "HEAD"), {"GIT_DIR": str(nested / ".git")}).strip()
        except ValueError:
            continue
        if os.path.normpath(str(top / path)) == os.path.normpath(str(nested)) and head != fields.split()[2]:
            git(top, "update-index", "--add", "--cacheinfo", f"160000,{head.decode()},{os.fsdecode(name)}", env=env)
        marked.append(os.fsdecode(name))
    if marked:
        git(top, "update-index", "--assume-unchanged", "--", *marked, env=env)
    try:
        _run_git(folder, "add", ("--force", "--", path), env)
    finally:
        if marked:
            git(top, "update-index", "--no-assume-unchanged", "--", *marked, env=env)


def listed(root: Path) -> list[str]:
    """The files of ``root``: those git lists (held and new ones it does not ignore), else every file; never a credential name or build junk."""
    if os.path.lexists(root / ".git"):
        found = [os.fsdecode(each) for each in git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0") if each]
    else:
        found = [(Path(folder) / name).relative_to(root).as_posix()
                 for folder, dirs, names in os.walk(root) if not dirs.__setitem__(slice(None), [d for d in dirs if d != ".git"])
                 for name in names]
    return sorted({name for name in found if not secretpaths.name_hit(name) and not publication.junk(name)
                   and ((root / name).is_file() or (root / name).is_symlink())})


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        target.symlink_to(source.readlink())
    else:
        shutil.copyfile(source, target)


class Folder:
    """The folder ``root`` as it was when this was made, copied into ``held``: what a run is compared with. ValueError for a folder larger than
    `FOLDER_BYTES`."""

    def __init__(self, root: Path, held: Path) -> None:
        self.root, self.held = root, held
        self.names = listed(root)
        size = sum((root / name).lstat().st_size for name in self.names)
        if size > FOLDER_BYTES:
            raise ValueError(f"the folder holds {size} bytes, more than the {FOLDER_BYTES} a copy of it may take")
        for name in self.names:
            _copy(root / name, held / name)

    def _seen(self) -> tuple[set[str], set[str]]:
        """The names as the folder stands now, both ways it is read: the ones its own listing answers (`listed`, which takes no note of a name the
        folder's tools ignore) and the ones that stand there and no listing answers. A pass may have written a name, or changed one, and made the
        folder ignore it, and every round's copy must carry it all the same — above all a name the run *already had there*, listed when it began and
        made to be ignored after, for that is the very file the work changed and no later round may read it as absent. The second set is therefore
        every name that stands and no listing answers now, none of them build junk or a secret; it overlaps `listed` for nothing, since a name in the
        listing is not one the listing hides."""   # PLUMBING-CARDED
        now = set(listed(self.root))
        return now, _aside(self.root, now)   # every name that stands and no listing answers now — the hidden names among them, whichever state the
        # run found them in: a name listed at the run's start that a pass made be ignored is the file the work changed, and comes to every round

    def edits(self) -> list[Edit]:
        """What differs from the copy now, of every name that stands: the ones a listing answers and the ones the folder's tools hide from it.
        Every name, instruction or settings names among them, is compared with what stood when the run began: what the work leaves there is part of
        what changed, whatever a reviewer is shown to read."""
        now, hidden = self._seen()
        found = []
        for name in sorted(now | hidden | set(self.names)):
            old = self.held / name if name in self.names else None   # nothing stood there when the run began, so there is no side before the work
            new = self.root / name if name in now | hidden else None   # and none stands now where the run found one, so there is no side after
            if old is None or new is None or old.is_symlink() != new.is_symlink() or _lines_differ(old, new):
                found.append(Edit(name, old, new))
        return found

    def copy(self, into: Path) -> None:
        """The folder as it stands now, copied into ``into`` for a reviewer to read — every name as its passes left it, the ones the folder hides
        from its own listing and the instruction and settings names alike. A round shown the folder as the run found it — none of what its passes
        wrote, or the very file it changed — says its lines are absent whatever the fix pass wrote, which is how a continued run's rounds came to
        say a file still holds the old lines while the branch's final commit holds the new. What a work writes under an instruction name is of the
        change and comes to every round; a reviewer's own brief and tools answer for what it reads, and no file of the folder sets a reviewer what
        to accept. A copy made in a folder one round has read before is remade whole: what stands nowhere in the folder now, a name its passes
        removed or came to hide from its listing, stands nowhere in the copy either, for a round reads its copy and nothing else."""   # PLUMBING-CARDED
        # a name taken from the held copy, dropped for standing off the folder's listing or left standing from an earlier round's copy answers
        # nothing of what this round's passes left in the folder; every round reads the folder as it stands when the round begins
        now, hidden = self._seen()
        seen = set(_walk(into))   # what an earlier round's copy left standing here; a copy is made only for a round to read
        for name in sorted(now | hidden):   # every name the folder answers for, off its listing or not, stands as its passes left it: a held copy
            _copy(self.root / name, into / name)   # taken before a pass wrote it holds nothing of that change, and neither does the folder's
            # listing answer for one a pass made the folder hide, which is why `copy` reads what stands rather than what is listed
        for name in sorted(seen - (now | hidden)):   # every name of the last copy that stands nowhere in the folder now goes, with the folders
            (into / name).unlink(missing_ok=True)   # that no name of this one holds any more, so a round finds nothing where no pass left anything
        for folder, _dirs, _names in os.walk(into, topdown=False):   # the folders no name of this copy holds anything in go too
            with contextlib.suppress(OSError):   # one another copy of this pass filled, or one it cannot take away, stays
                Path(folder).rmdir()


def _lines_differ(old: Path, new: Path) -> bool:
    if old.is_symlink():
        return old.readlink() != new.readlink()
    return old.read_bytes() != new.read_bytes()
