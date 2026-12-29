"""Which paths and shell commands belong to the primary checkout, shared by the Claude Code
hooks, the harness hook and the git hooks. Standard library only: the hook scripts load it by file."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

__all__ = ["AGENT_MARKERS", "bash_refusal", "checkouts", "commit_refusal", "edit_refusal", "hard_bash_refusal",
           "hard_edit_refusal", "in_poolhouse", "patch_paths", "project_rules", "protected", "switched_off"]

if __package__:  # imported from the package, which may be a wheel holding no file to load
    from poolhouse import pathlook
else:  # a hook loaded this file by path, where the package may not be importable
    _spec = importlib.util.spec_from_file_location("_poolhouse_pathlook", Path(__file__).with_name("pathlook.py"))
    pathlook = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(pathlook)

AGENT_MARKERS = ("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE")
CHANGES_THE_TREE = frozenset({"add", "commit", "checkout", "switch", "reset", "restore", "stash",
                              "rebase", "cherry-pick", "am", "apply", "merge", "mv", "rm", "clean"})

RUN = r"^[\s({!]*((\w+=\S*|exec|then|do|time|sudo)\s+)*"
GIT = RUN + r"git\s+((-C\s+\S+|-c\s+\S+|--no-pager)\s+)*(?P<verb>[a-z-]+)"

USE_A_WORKTREE = ('Work in your own worktree: git worktree add -b <branch> ../poolhouse-<branch> '
                  '"$(git -C {primary} branch --show-current)", then edit and commit there.')


def switched_off() -> bool:
    """True when POOLHOUSE_GUARD=off."""
    return os.environ.get("POOLHOUSE_GUARD") == "off"


def _git_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    selectors = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_NAMESPACE",
                 "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}
    return {name: value for name, value in (os.environ if source is None else source).items() if name not in selectors}


def checkout_metadata(directory: str | Path) -> dict[str, str]:
    """Read bounded checkout branch and HEAD metadata without starting Git."""
    def read(path: Path, limit: int = 4096) -> str:
        if path.is_symlink():
            raise ValueError("Git metadata must be a plain file")
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            value = stream.read(limit + 1)
        if len(value) > limit:
            raise ValueError("Git metadata exceeds its bound")
        return value.decode("utf-8").strip()
    here = Path(directory).absolute()
    try:
        root = next((item for item in (here, *here.parents) if (item / ".git").exists()), None)
        if root is None:
            return {"cwd": str(here), "branch": "", "head": ""}
        git = root / ".git"
        if git.is_symlink():
            raise ValueError("Git metadata directory must be plain")
        if git.is_file():
            pointer = read(git)
            if not pointer.startswith("gitdir: "):
                raise ValueError("invalid checkout Git directory")
            git = (root / pointer.removeprefix("gitdir: ")).resolve()
            if git.parent.name != "worktrees" or git.parent.parent.name != ".git":
                raise ValueError("Git worktree metadata directory is invalid")
        common = (git / read(git / "commondir")).resolve() if (git / "commondir").exists() else git
        head = read(git / "HEAD")
        branch = ""
        if head.startswith("ref: refs/heads/"):
            ref = head.removeprefix("ref: ")
            if any(part in ("", ".", "..") for part in ref.split("/")) or "\\" in ref:
                raise ValueError("invalid checkout Git reference")
            branch = ref.removeprefix("refs/heads/")
            if (common / ref).exists():
                head = read(common / ref)
            else:
                rows = read(common / "packed-refs", 65536).splitlines()
                head = next((line.split(" ")[0] for line in rows if line.endswith(" " + ref)), "")
        if not re.fullmatch("[0-9a-f]{40}", head):
            head = ""
        return {"cwd": str(here), "root": str(root), "branch": branch, "head": head}
    except (OSError, ValueError, StopIteration):
        return {"cwd": str(here), "branch": "", "head": "", "metadata": "unavailable"}


def checkouts(directory: str | Path) -> tuple[Path, Path] | None:
    """(top of the checkout holding `directory`, the primary checkout), None outside a repository."""
    here = Path(directory)
    while not pathlook.exists(here) and here != here.parent:
        here = here.parent
    done = subprocess.run(
        ["git", "-C", str(here), "rev-parse", "--path-format=absolute", "--show-toplevel",
         "--git-common-dir"], capture_output=True, text=True, timeout=5, check=False, env=_git_environment())
    lines = done.stdout.split("\n")
    if done.returncode != 0 or len(lines) < 2:
        return None
    top, common = Path(lines[0]).resolve(), Path(lines[1]).resolve()
    return top, common.parent if common.name == ".git" else common


def cutover_lock(directory: Path) -> Path:
    """The runtime cutover lock of a source repository."""
    found = checkouts(directory)
    if found is None:
        raise ValueError(f"{directory} is not a source repository")
    return found[1] / ".git" / "runtime-cutover.lock"


def in_primary(directory: str | Path) -> Path | None:
    """The primary checkout when `directory` is inside it and not inside a linked worktree."""
    found = checkouts(directory)
    return found[1] if found and found[0] == found[1] and _enforced(found[1]) else None


def _enforced(primary: Path) -> bool:
    return pathlook.exists(primary / "scripts" / "hooks" / "primary-only")


def in_poolhouse(path: str | Path) -> bool:
    """Whether `path` lies in an enforced Poolhouse checkout or worktree, read without starting Git (a path under `.git`
    belongs to its checkout)."""
    here = Path(pathlook.real(path))
    return any(_enforced(folder) for folder in (here, *here.parents))


def project_rules(cwd: str) -> Callable[[str], bool] | None:
    """How far the Poolhouse repository's protected-write rules reach for a harness session in `cwd`: None (everywhere)
    in an enforced checkout; in a user's project, only into one."""
    return None if in_poolhouse(cwd or Path.cwd()) else in_poolhouse


def _unquote(word: str) -> str:
    return protected().native(re.sub(r"^~(?=/|$)", lambda _: os.environ.get("HOME", "~"), word.strip("'\"")))


def _branch(directory: Path) -> str:
    return subprocess.run(["git", "-C", str(directory), "branch", "--show-current"],
                          capture_output=True, text=True, check=False,
                          env=_git_environment()).stdout.strip()


def _by_file(name: str, path: Path):
    """The module at ``path``, loaded once under ``name`` without importing the package."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def protected():
    """The `protectedwrites` module beside this file, loaded by file as the hook scripts load this one."""
    return _by_file("_poolhouse_protectedwrites", Path(__file__).with_name("protectedwrites.py"))


RELEASE_CHECK = (
    "import sys; from poolhouse.workspace import release_check; "
    "why = release_check.refusal('.', {'CLAUDECODE': '1'}, sys.argv[1]); sys.stdout.write(why); sys.exit(1 if why else 0)")
"""What a child Python runs to ask `poolhouse.workspace.release_check` about a commit of the checkout it starts in, as an agent."""
GH_TIMEOUT_S = 30
_WORD = r"""(?:'[^'\n]*'|"[^"\n$`]*"|[^\s;&|<>()$`'"]+)"""
REVIEWED_MERGE = re.compile(
    rf"[ \t]*(?:cd[ \t]+{_WORD}[ \t]*&&[ \t]*)?gh pr merge ([0-9]{{1,9}})"
    r"((?: (?:--merge|--delete-branch|--match-head-commit [0-9a-f]{40}))+)"
    rf"(?:[ \t]+(?:[0-9]?>&[0-9]|(?:&|[0-9])?>>?[ \t]*{_WORD}))*[ \t]*\n?")
"""A whole command line that merges one pull request by number at one named head commit, the only form that can be a merge into
the development branch. A leading `cd PATH &&` (the check reads from there) and output redirects may stand around it; nothing else
can, so no other repository or variable changes what the check reads."""


def reviewed_merge(command: str) -> tuple[str, ...]:
    """The pull request number and head commit of a command line that is one `gh pr merge N --merge --match-head-commit SHA`
    (`--delete-branch`, a leading `cd PATH &&` and output redirects may stand beside them), else nothing."""
    found = REVIEWED_MERGE.fullmatch(command)
    flags = found.group(2).split() if found else []
    shas = [flags[i + 1] for i, flag in enumerate(flags[:-1]) if flag == "--match-head-commit"]
    return (found.group(1), shas[0]) if found and "--merge" in flags and len(shas) == 1 else ()


def _into_development(cwd: str, number: str) -> bool:
    """Whether pull request ``number`` of the repository at ``cwd`` targets the development branch, as `gh` says; OSError,
    SubprocessError, ValueError, KeyError or TypeError when it cannot say."""
    done = subprocess.run(["gh", "pr", "view", number, "--json", "baseRefName"], cwd=cwd or None, capture_output=True, text=True,
                          timeout=GH_TIMEOUT_S, check=False)
    if done.returncode:
        raise OSError(done.stderr.strip() or f"gh ended with status {done.returncode}")
    base = json.loads(done.stdout)["baseRefName"]
    devbranch = _by_file("_poolhouse_devbranch", Path(__file__).with_name("devbranch.py"))
    development = devbranch.development_branch(cwd or None)
    return development not in devbranch.PROTECTED and base == development


def _release_check(cwd: str, commit: str) -> str:
    """What `poolhouse.workspace.release_check` says, asked in a child Python that has the package's dependencies: in a source
    checkout `scripts/hooks/find_python.py` names it, since a hook may run under any Python; an installed package runs its own."""
    source = Path(__file__).resolve().parents[1]
    launcher = source.parent / "scripts" / "hooks" / "find_python.py"
    python, environment = sys.executable, dict(os.environ)
    try:
        if launcher.is_file():
            hooks = _by_file("_poolhouse_find_python", launcher)
            if lacking := hooks.missing():
                found = hooks.capable()
                if found is None:
                    return f"the release check could not run: {hooks.unavailable(lacking)}"
                python, environment = str(found), hooks.environment()
        done = subprocess.run([python, "-c", RELEASE_CHECK, commit], cwd=cwd or None, capture_output=True, text=True,
                              timeout=45, check=False, env={**environment, "PYTHONPATH": str(source)})
    except (OSError, subprocess.SubprocessError) as error:
        return f"the release check could not run under {python} ({type(error).__name__}: {error})"
    if not done.returncode:
        return ""
    lines = done.stderr.strip().splitlines()
    return done.stdout.strip() or (f"the release check could not run under {python} "
                                   f"({lines[-1] if lines else f'status {done.returncode}, no error output'})")


def release_refusal(cwd: str, merge: tuple[str, ...] = (), commit: str = "") -> str:
    """Why an agent may not merge into a protected branch from `cwd`, empty when it may. ``merge`` (`reviewed_merge`) of a pull
    request into the development branch may: GitHub requires its review and checks, and only `gh` is asked here. Anything else
    needs a standing independent land-review accept of ``commit`` (default HEAD) and a clean checkout
    (`poolhouse.workspace.release_check`). Asked at once, never waited on."""
    unread = ""
    if merge:
        try:
            if _into_development(cwd, merge[0]):
                return ""
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
            unread = f"`gh` could not say which branch pull request {merge[0]} targets ({type(error).__name__}: {error}); "
    why = _release_check(cwd, commit)
    return unread + why if why else ""


def hard_edit_refusal(paths: Iterable[str], cwd: str, owns: Callable[[str], bool] | None = None) -> str:
    """Why a write to any of `paths` is refused whatever POOLHOUSE_GUARD says: a guard, a hook setting, the hooks and
    settings of the version control, the person folder or the authority registry. `owns` limits the repository's rules
    (`project_rules`)."""
    base = Path(cwd or Path.cwd())
    rules = protected()
    for raw in filter(None, paths):
        target = base / _unquote(raw)
        place = os.path.normpath(str(target))
        if rules.guarded(place, owns=owns) or rules.guarded(pathlook.real(place), owns=owns) or rules.secret(place):
            return (f"{target} is one of the guards, hook settings, the person folder, the authority registry or a stored scheduled "
                    "job: refused to an agent, since they decide what runs; leave it as it is and say in the report what should change.")
    return ""


def edit_refusal(paths: Iterable[str], cwd: str, owns: Callable[[str], bool] | None = None) -> str:
    """Why a write to any of `paths` is refused, empty for permitted development changes."""
    if switched_off():
        return ""
    paths = list(paths)
    if why := hard_edit_refusal(paths, cwd, owns):
        return why
    base = Path(cwd or Path.cwd())
    for raw in filter(None, paths):
        target = base / _unquote(raw)
        # A link is written where it leads: the path as named and the path it resolves to are both judged.
        for place in dict.fromkeys((target, Path(pathlook.real(target)))):
            found = checkouts(place.parent)
            if found and _enforced(found[1]) and _branch(found[0]) == "main":
                return f"{place} is on main; development changes require a development branch."
    return ""


def patch_paths(patch: str) -> list[str]:
    """The files an `apply_patch` body names."""
    return re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", patch, re.M)


QUOTED_OR_REDIRECT = re.compile(
    r"""('[^']*'|"[^"]*")|(?:(?<=\s)|^)(?:\d*|&)(?:>>|>\||>|<<<|<<-?|<)&?\s*[^\s;&|]*""")


def _without_redirects(segment: str) -> str:
    return QUOTED_OR_REDIRECT.sub(lambda found: found.group(1) or "", segment).strip()


def _segments(command: str) -> list[str]:
    parts = (_without_redirects(part) for part in re.split(r"&&|\|\||[;|\n]", command))
    return [part for part in parts if part]


def _cd(segment: str, here: Path) -> Path | None:
    found = re.match(RUN + r"cd\s+(\S+)", segment)
    return here / _unquote(found.group(found.lastindex)) if found else None


def _landing(segment: str) -> bool:
    try:
        words = shlex.split(segment)
    except ValueError:
        words = segment.split()
    after = words[words.index("merge") + 1:] if "merge" in words else []
    names = [one for one in after if not one.startswith("-")]
    if len(names) != 1 or ":" in names[0] or ".." in names[0] or "--no-ff" in after:
        return False
    return "--ff-only" in after or names[0].startswith("origin/")


def _reads_only(segment: str) -> bool:
    """Whether a git command in CHANGES_THE_TREE only looks: `git stash list` and `git stash show`, and `git apply` asked only to check a
    patch or count it."""
    words = segment.split()
    if "apply" in words and set(words) & {"--check", "--stat", "--numstat", "--summary"} and "--apply" not in words:
        git = re.match(GIT, segment)
        return git is not None and git["verb"] == "apply"
    return re.match(GIT + r"\s+(list|show)\b", segment) is not None and "stash" in words


def _switches_to_a_branch(segment: str) -> bool:
    """Whether a git command is `git switch <branch>`: one plain branch name, not main, and no option
    that creates, detaches or discards."""
    try:
        words = shlex.split(segment, posix=os.name != "nt")
    except ValueError:
        return False
    if "switch" not in words:
        return False
    rest = words[words.index("switch") + 1:]
    return len(rest) == 1 and not rest[0].startswith("-") and rest[0] not in {"main", "master"}


RESTORE_FLAGS = frozenset({"--staged", "-S", "--worktree", "-W", "--quiet", "-q"})
CLEAN_FLAGS = frozenset({"-f", "--force", "-q", "--quiet"})
GLOB_OR_MAGIC = re.compile(r"[*?\[\]\\]|^:")


def _ask(primary: Path, *args: str) -> str | None:
    """What git in ``primary`` says to ``args``; None when it fails or does not answer, which the rules below never read as a yes."""
    try:
        done = subprocess.run(["git", "-C", str(primary), "--literal-pathspecs", *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=20, check=False, env=_git_environment())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _blob(primary: Path, spec: str) -> str:
    return _ask(primary, "rev-parse", "--verify", "-q", spec) or ""


def _saved(primary: Path, relative: str, blob: str) -> bool:
    """Whether ``blob`` is what HEAD, origin/<development> or a commit of a local branch holds at ``relative``."""
    if blob in (_blob(primary, f"{rev}:{relative}") for rev in ("HEAD", f"origin/{_branch(primary)}")):
        return True
    rows = _ask(primary, "log", "--branches", "--full-history", "-m", "--no-renames", "--root", "--format=", "--raw", "--no-abbrev",
                "--", relative) or ""
    return any(row.split()[3] == blob for row in rows.splitlines() if row.startswith(":"))


def _index(primary: Path) -> dict[str, set[str]] | None:
    """The names in the index and the blobs each holds, one a stage; None when git cannot list it."""
    rows = _ask(primary, "ls-files", "-s", "-z")
    if rows is None:
        return None
    found: dict[str, set[str]] = {}
    for row in rows.split("\0"):
        fields, tab, name = row.partition("\t")
        if tab:
            found.setdefault(name, set()).add(fields.split()[1])
    return found


def _content(primary: Path, relative: str) -> str:
    """The blob git would store for the working file ``relative``, of its bytes as they are where a clean filter or `ident` would leave
    some out; empty when git cannot say."""
    attributes = _ask(primary, "check-attr", "-z", "filter", "ident", "--", relative)
    if attributes is None:
        return ""
    as_is = set(attributes.split("\0")[2::3]) - {"unspecified", "unset", ""}
    return _ask(primary, "hash-object", *(["--no-filters"] if as_is else []), "--", relative) or ""


def _leads_to(path: Path, place: Path) -> bool:
    return os.path.normcase(pathlook.real(path)) == os.path.normcase(str(place))


def _named(primary: Path, where: Path, one: str) -> tuple[str, Path] | None:
    """``one``, given from ``where``, as git names it in ``primary``, and the file it is; None outside, under `.git`, or where a folder of
    the name is now a file or a link (a junction too), which putting the file back would replace with a folder."""
    root = Path(pathlook.real(primary))
    named = Path(os.path.normpath(Path(pathlook.real(where)) / one))
    top = next((each for each in reversed(named.parents) if _leads_to(each, root)), None)
    parts = named.relative_to(top).parts if top else ()
    if not parts or any(part.casefold() == ".git" for part in parts):
        return None
    here = root
    for part in parts[:-1]:
        here /= part
        if os.path.lexists(here) and not (pathlook.is_dir(here) and _leads_to(here, here)):
            return None
    return "/".join(parts), root.joinpath(*parts)


def _discards_nothing(primary: Path, relative: str, file: Path, staged: set[str]) -> bool:
    """Whether the working copy of ``relative`` and each ``staged`` copy of it are saved (`_saved`) or not there to lose. A missing file
    must be one git holds, in the index or at HEAD."""
    if not all(_saved(primary, relative, blob) for blob in staged):
        return False
    if not pathlook.exists(file):
        return bool(staged) or _ask(primary, "cat-file", "-t", f"HEAD:{relative}") == "blob"
    if not pathlook.is_file(file):
        return False
    held = _content(primary, relative)
    return bool(held) and _saved(primary, relative, held)


def _returns_to_clean(rest: str, verb: str, where: Path, primary: Path) -> bool:
    """Whether `git restore [--source=HEAD|<development>] [--staged] [--worktree] -- <paths>`, `git checkout -- <paths>` or
    `git clean -f -- <untracked paths>` names only plain files and discards nothing that no commit holds (`_discards_nothing`)."""
    try:
        words = shlex.split(rest, posix=os.name != "nt")
    except ValueError:
        return False
    if "--" not in words:
        return False
    options, paths = words[:words.index("--")], [_unquote(one) for one in words[words.index("--") + 1:]]
    flags = {"restore": RESTORE_FLAGS, "checkout": {"-q", "--quiet"}, "clean": CLEAN_FLAGS}[verb]
    sources, at = [], 0
    while at < len(options):
        if verb == "restore" and options[at] in {"--source", "-s"}:
            at += 1
            sources.append("".join(options[at:at + 1]))
        elif verb == "restore" and options[at].startswith("--source="):
            sources.append(options[at].partition("=")[2])
        elif options[at] not in flags:
            return False
        at += 1
    base = _branch(primary)
    if not paths or {one.strip("'\"") for one in sources} - {"HEAD", base, f"origin/{base}"}:
        return False
    index = _index(primary)
    if index is None:
        return False
    for one in paths:
        found = None if GLOB_OR_MAGIC.search(one) or one in {".", ".."} else _named(primary, where, one)
        if found is None or pathlook.is_link(found[1]):
            return False
        relative, file = found
        if verb == "clean":
            if relative in index or not pathlook.is_file(file):
                return False
        elif any(name.startswith(f"{relative}/") or relative.startswith(f"{name}/") for name in index):
            return False   # the index has a file where the name has a folder, or files below the name: they would be dropped
        if not _discards_nothing(primary, relative, file, index.get(relative, set())):
            return False
    return True


def _worktree_target(segment: str) -> str | None:
    try:
        words = [_unquote(word) for word in shlex.split(segment, posix=os.name != "nt")]
    except ValueError:
        return None
    if "worktree" not in words:
        return None
    index = words.index("worktree") + 1
    if words[index:index + 1] != ["add"]:
        return None
    index += 1
    while index < len(words):
        word = words[index]
        if word in {"-b", "-B", "--reason"}:
            index += 2
        elif word == "--":
            return words[index + 1] if index + 1 < len(words) else None
        elif word.startswith("-"):
            index += 1
        else:
            return word
    return None

def hard_bash_refusal(command: str, cwd: str, owns: Callable[[str], bool] | None = None) -> str:
    """Why `command` may not run whatever POOLHOUSE_GUARD says: it writes a guard or the authority registry, touches the
    person folder or the session tokens, or changes what protects the repository."""
    return protected().refusal(command, cwd or str(Path.cwd()), lambda here: release_refusal(here, reviewed_merge(command)), owns=owns)


def bash_refusal(command: str, cwd: str, owns: Callable[[str], bool] | None = None) -> str:
    """Why `command` may not run from `cwd`, empty when it may."""
    if switched_off():
        return ""
    here = Path(cwd or Path.cwd())
    if why := hard_bash_refusal(command, str(here), owns):
        return why
    for segment in _segments(protected().without_heredocs(command)):
        moved = _cd(segment, here)
        if moved is not None:
            here = moved
            continue
        git = re.match(GIT, segment)
        if git and git["verb"] == "worktree" and (target := _worktree_target(segment)):
            given = re.search(r"\s-C\s+(\S+)", segment)
            where = here / _unquote(given.group(1)) if given else here
            found = checkouts(where)
            if found and _enforced(found[1]) and (why := worktree_refusal(where / target, where)):
                return why
        if git and git["verb"] in CHANGES_THE_TREE and not _reads_only(segment):
            given = re.search(r"\s-C\s+(\S+)", segment)
            where = here / _unquote(given.group(1)) if given else here
            primary = in_primary(where)
            found = checkouts(where)
            if found and _enforced(found[1]) and git["verb"] in {"add", "commit"}:
                if _branch(found[0]) == "main":
                    return "An agent may not stage or commit on main."
                continue
            if primary and git["verb"] == "switch" and _switches_to_a_branch(segment):
                continue
            if primary and git["verb"] in {"restore", "checkout", "clean"}:
                if _returns_to_clean(segment[git.end():], git["verb"], where, primary):
                    continue
                return (f"`git {git['verb']}` changes the primary checkout. Named files may be put back "
                        f"(`git restore -- <file>`, `git checkout -- <file>`, or `git clean -f -- <file>` for an untracked "
                        f"one; no glob, directory or `.`) when a commit already holds exactly what each holds: HEAD, "
                        f"origin/{_branch(primary)} or a local branch (`--source` names HEAD or {_branch(primary)} only; no file or link "
                        f"may stand where a folder of the name was). To keep other content, commit a copy of it on a branch "
                        f"of a worktree beside the checkout, then run this again. " + USE_A_WORKTREE.format(primary=primary))
            if primary and not (git["verb"] == "merge" and _landing(segment)):
                what = ("`git merge` in the primary checkout lands one branch: "
                        "`git merge --ff-only <branch>`" if git["verb"] == "merge"
                        else f"`git {git['verb']}` changes the primary checkout")
                return f"{what}. " + USE_A_WORKTREE.format(primary=primary)
    return ""


def _acting_as_agent(environ: dict[str, str]) -> bool:
    return any(environ.get(name) for name in AGENT_MARKERS) or not (
        sys.stdin.isatty() and sys.stdout.isatty())


def commit_refusal(cwd: str, environ: dict[str, str] | None = None) -> str:
    """Why an agent may not commit from `cwd`, empty for a process with no agent marker and a terminal."""
    env = dict(os.environ if environ is None else environ)
    if switched_off() or not _acting_as_agent(env):
        return ""
    found = checkouts(cwd)
    if not found:
        return ""
    top, primary = found
    if not _enforced(primary):
        return ""
    here = _branch(top)
    if here == "main":
        return "a commit on main; use a development branch."
    if top == primary:
        return ""
    dev = _branch(primary)
    if dev and here == dev:
        return (f"a commit on {dev}, the development branch. Commit on your own branch; it "
                f"lands with `git merge --ff-only` from the primary checkout.")
    return ""


def worktree_refusal(target: str | Path, source: str | Path, *, registered: bool = False) -> str:
    """Why a worktree path is nested inside an existing repository checkout."""
    found = checkouts(source)
    if not found:
        return "The source must belong to a Git checkout"
    primary = found[1]
    listed = subprocess.run(["git", "-C", str(primary), "worktree", "list", "--porcelain"],
                            capture_output=True, text=True, timeout=5, check=False, env=_git_environment())
    if listed.returncode:
        return f"Git could not verify existing checkout paths: {listed.stderr.strip() or f'git ended with status {listed.returncode}'}"
    path = Path(pathlook.real(target))
    for line in listed.stdout.splitlines():
        if line.startswith("worktree "):
            checkout = Path(pathlook.real(line.removeprefix("worktree ")))
            if (path == checkout and not registered) or checkout in path.parents:
                return f"{path} is inside checkout {checkout}; create the task worktree beside the checkout"
    return ""
