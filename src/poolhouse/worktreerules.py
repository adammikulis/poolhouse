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

__all__ = ["AGENT_MARKERS", "bash_refusal", "checkouts", "commit_refusal", "expand", "hard_bash_refusal", "hard_edit_refusal",
           "here_is", "in_package", "in_poolhouse", "owner_word", "patch_paths", "plain_merge", "project_rules", "protected",
           "switched_off"]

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


def expand(word: str) -> str:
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
PLAIN_MERGE = re.compile(
    rf"[ \t]*(?:cd[ \t]+{_WORD}[ \t]*&&[ \t]*)?gh pr merge(?:[ \t]+{_WORD})*"
    rf"(?:[ \t]+(?:[0-9]?>&[0-9]|(?:&|[0-9])?>>?[ \t]*{_WORD}))*[ \t]*\n?")
"""A command line that is one `gh pr merge` and nothing else, but for a leading `cd PATH &&` and output redirects."""


ON_GITHUB = r"(?:(?:https?|ssh|git)://(?:[^/@\s]+@)?github\.com(?::\d+)?/|(?:[^/@\s]+@)?github\.com:)"
"""How a remote's address on GitHub begins: a URL of that host, or git's `host:path`. Anything else is another host or a folder."""


def plain_merge(command: str) -> bool:
    """Whether ``command`` is one `gh pr merge` alone (`PLAIN_MERGE`): it names and runs as no workspace session."""
    return bool(PLAIN_MERGE.fullmatch(command))


def _slug(address: str, begins: str) -> str:
    """``owner/name``, case folded, of a repository or pull request address that begins as ``begins`` says; empty otherwise."""
    found = re.match(rf"{begins}([\w.-]+/[\w.-]+?)(?:\.git)?(?:/pull/\d+.*|/)?$", address)
    return found[1].casefold() if found else ""


def here_is(cwd: str, named: str) -> bool:
    """Whether ``named`` is the repository `origin` of the checkout at ``cwd`` points at."""
    done = subprocess.run(["git", "-C", cwd or ".", "remote", "get-url", "origin"], capture_output=True, text=True, timeout=5,
                          check=False, env=_git_environment())
    wanted = _slug(named, rf"(?:{ON_GITHUB}|github\.com/)?")
    return bool(wanted) and wanted == _slug(done.stdout.strip(), ON_GITHUB)


def _into_development(cwd: str, selector: str, repo: str) -> bool:
    """Whether the pull request ``selector`` (empty: the current branch's) of ``repo`` (empty: the repository at ``cwd``) goes into
    the development branch of this project, as `gh` says; OSError, SubprocessError, ValueError, KeyError or TypeError when it
    cannot say, ValueError for another repository."""
    named = repo or (selector if "://" in selector else "")
    if named and not here_is(cwd, named):
        raise ValueError(f"{named} is not this checkout's repository: run the merge from a checkout of it")
    asked = ["gh", "pr", "view", *([selector] if selector else []), *(["--repo", repo] if repo else []), "--json", "baseRefName"]
    done = subprocess.run(asked, cwd=cwd or None, capture_output=True, text=True, timeout=GH_TIMEOUT_S, check=False)
    if done.returncode:
        raise OSError((done.stderr.strip().splitlines() or [f"gh ended with status {done.returncode}"])[0])
    base = json.loads(done.stdout)["baseRefName"]
    devbranch = _by_file("_poolhouse_devbranch", Path(__file__).with_name("devbranch.py"))
    development = devbranch.development_branch(cwd or None)
    return development not in devbranch.PROTECTED and base == development


def in_package(code: str, args: list[str], cwd: str, given: str = "") -> subprocess.CompletedProcess[str]:
    """``code`` run by a child Python that has the package's dependencies: in a source checkout `scripts/hooks/find_python.py`
    names it, since a hook may run under any Python; an installed package runs its own. OSError when there is none."""
    source = Path(__file__).resolve().parents[1]
    launcher = source.parent / "scripts" / "hooks" / "find_python.py"
    python, environment = sys.executable, dict(os.environ)
    if launcher.is_file():
        hooks = _by_file("_poolhouse_find_python", launcher)
        if lacking := hooks.missing():
            found = hooks.capable()
            if found is None:
                raise OSError(hooks.unavailable(lacking))
            python, environment = str(found), hooks.environment()
    return subprocess.run([python, "-c", code, *args], cwd=cwd or None, input=given, capture_output=True, text=True, timeout=45,
                          check=False, env={**environment, "PYTHONPATH": str(source)})


def owner_word():
    """`ownerword`: whether the person at this session asked for what a guard is about to refuse."""
    return _by_file("_poolhouse_ownerword", Path(__file__).with_name("ownerword.py"))


def _release_check(cwd: str, commit: str) -> str:
    """What `poolhouse.workspace.release_check` says."""
    try:
        done = in_package(RELEASE_CHECK, [commit], cwd)
    except (OSError, subprocess.SubprocessError) as error:
        return f"the release check could not run: {error}"
    if not done.returncode:
        return ""
    lines = done.stderr.strip().splitlines()
    return done.stdout.strip() or (f"the release check could not run under {done.args[0]} "
                                   f"({lines[-1] if lines else f'status {done.returncode}, no error output'})")


def release_refusal(cwd: str, merge: tuple[str, str] | None = None, commit: str = "") -> str:
    """Why an agent may not merge into a protected branch from `cwd`, empty when it may. ``merge`` (the pull request a `gh pr merge`
    names and its repository) may when it goes into the development branch: GitHub requires its review and checks, and only `gh` is
    asked here. Anything else needs a standing independent land-review accept of ``commit`` (default HEAD) and a clean checkout
    (`poolhouse.workspace.release_check`). Asked at once, never waited on."""
    unread = ""
    if merge is not None:
        try:
            if _into_development(cwd, *merge):
                return ""
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
            unread = f"`gh` could not say which branch this pull request goes into ({type(error).__name__}: {error}); "
    why = _release_check(cwd, commit)
    return unread + why if why else ""


def hard_edit_refusal(paths: Iterable[str], cwd: str, owns: Callable[[str], bool] | None = None) -> str:
    """Why a write to any of `paths` is refused whatever POOLHOUSE_GUARD says: a guard, a hook setting, the hooks and
    settings of the version control, the person folder or the authority registry. `owns` limits the repository's rules
    (`project_rules`)."""
    base = Path(cwd or Path.cwd())
    rules = protected()
    for raw in filter(None, paths):
        target = base / expand(raw)
        place = os.path.normpath(str(target))
        if rules.guarded(place, owns=owns) or rules.guarded(pathlook.real(place), owns=owns) or rules.secret(place):
            if rules.secret(place):
                return f"{target} holds keys, tokens or sign-in secrets: refused to an agent; write a file of the project instead."
            return (f"{target} decides what runs (git's hooks and config, the authority registry, a schedule): refused to an "
                    "agent; change the source in a branch and open a pull request, `python scripts/install-hooks.py` installs the "
                    "repository's hooks and `poolhouse schedule` makes a job.")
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
    return here / expand(found.group(found.lastindex)) if found else None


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
GLOB_OR_MAGIC = re.compile(r"[*?\[\]\\]|^:")


def _blob(primary: Path, spec: str) -> str:
    done = subprocess.run(["git", "-C", str(primary), "rev-parse", "--verify", "-q", spec],
                          capture_output=True, text=True, timeout=5, check=False, env=_git_environment())
    return done.stdout.strip() if done.returncode == 0 else ""


def _holds_only_published(primary: Path, relative: str, file: Path) -> bool:
    """Whether `file` and its staged copy are byte-identical to the blob at origin/<development> or at HEAD."""
    published = {_blob(primary, f"{rev}:{relative}") for rev in (f"origin/{_branch(primary)}", "HEAD")} - {""}
    done = subprocess.run(["git", "-C", str(primary), "hash-object", "--", str(file)],
                          capture_output=True, text=True, timeout=5, check=False, env=_git_environment())
    staged = _blob(primary, f":{relative}")
    return done.returncode == 0 and done.stdout.strip() in published and staged in published


def _restores_published_files(rest: str, verb: str, where: Path, primary: Path) -> bool:
    """Whether `git restore [--source=REV] [--staged] [--worktree] -- <paths>` or `git checkout -- <paths>` names
    only plain files whose content is already published at origin/<development> or HEAD."""
    try:
        words = shlex.split(rest, posix=os.name != "nt")
    except ValueError:
        return False
    if "--" not in words:
        return False
    options, paths = words[:words.index("--")], [expand(one) for one in words[words.index("--") + 1:]]
    flags = RESTORE_FLAGS if verb == "restore" else {"-q", "--quiet"}
    index = 0
    while index < len(options):
        if options[index] in {"--source", "-s"} and verb == "restore":
            index += 1
        elif not (options[index] in flags or (options[index].startswith("--source=") and verb == "restore")):
            return False
        index += 1
    if index != len(options) or not paths:
        return False
    root = Path(pathlook.real(primary))
    for one in paths:
        file = Path(pathlook.real(where / one))
        if GLOB_OR_MAGIC.search(one) or one in {".", ".."} or not pathlook.is_file(file) or pathlook.is_link(where / one):
            return False
        if root not in file.parents or ".git" in file.relative_to(root).parts:
            return False
        if not _holds_only_published(primary, file.relative_to(root).as_posix(), file):
            return False
    return True


def _worktree_target(segment: str) -> str | None:
    try:
        words = [expand(word) for word in shlex.split(segment, posix=os.name != "nt")]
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
    return protected().refusal(command, cwd or str(Path.cwd()), release_refusal, owns=owns)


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
            where = here / expand(given.group(1)) if given else here
            found = checkouts(where)
            if found and _enforced(found[1]) and (why := worktree_refusal(where / target, where)):
                return why
        if git and git["verb"] in CHANGES_THE_TREE and not _reads_only(segment):
            given = re.search(r"\s-C\s+(\S+)", segment)
            where = here / expand(given.group(1)) if given else here
            primary = in_primary(where)
            found = checkouts(where)
            if found and _enforced(found[1]) and git["verb"] in {"add", "commit"}:
                if _branch(found[0]) == "main":
                    return "An agent may not stage or commit on main."
                continue
            if primary and git["verb"] == "switch" and _switches_to_a_branch(segment):
                continue
            if primary and git["verb"] in {"restore", "checkout"}:
                if _restores_published_files(segment[git.end():], git["verb"], where, primary):
                    continue
                return (f"`git {git['verb']}` changes the primary checkout. A restore of plain files "
                        f"(`git restore -- <file>` or `git checkout -- <file>`, no glob, directory or `.`) is "
                        f"allowed when each file already holds exactly what origin/{_branch(primary)} or HEAD "
                        f"holds. " + USE_A_WORKTREE.format(primary=primary))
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
            inside = checkout in path.parents and path.parent != checkout / ".claude" / "worktrees"
            if (path == checkout and not registered) or inside:
                return (f"{path} is inside checkout {checkout}: make the worktree beside it (`git worktree add -b BRANCH ../NAME`) "
                        f"or as {checkout}/.claude/worktrees/NAME")
    return ""
