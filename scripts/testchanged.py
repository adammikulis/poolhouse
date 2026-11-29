"""The tests one change reaches, chosen for you: `scripts/test changed [flags]`.

    scripts/test changed            the files your change reaches, run as the `all` tier
    scripts/test changed --brief    the same choice, as file names, and stop
    scripts/test changed --why      the choice, one file a line, with the rule that named each
    scripts/test changed --base DEV the side of the work to diff against (default: the branch's
                                    merge-base with `development`, else your uncommitted changes)

This is the runner's own copy of the choice the push check (`scripts/hooks/affected_push.py`) makes
after every push: the same `affected.select` rules, the same fall-back when a change no rule can
place. A worker needs no file names of its own: its diff says which files its change can break, and
the run is those files, never the whole suite. The selection takes a second or two, and its result
is what names the job, so a run of it reuses an unchanged file's pass as any named run does.

A change no rule can place is said plainly: a person's terminal takes the whole tier, an agent is
refused and told to name files, as `scripts/test all` refuses it too. A tree with nothing changed runs nothing for an
agent, and takes the tier in a person's terminal, who may always run it.
Nothing here weakens, skips or deletes a test: it chooses which tests to run.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import affected
import srcpath  # noqa: F401
import testscope
from testchanged_choice import chose, explain

TIER = "all"
"""The tier a chosen run uses: it holds every test file, so nothing but the selection narrows it."""
GUARD_TESTS = tuple(f"tests/{name}" for name in affected.GUARDS)
"""The structural guards a new, deleted or renamed module is for (`affected_push.selected`)."""
LIMIT = 300
"""The most test files a chosen run takes: past it the selection is the whole suite, which `scripts/testscope.py` refuses an agent to name."""
FAR = 1000
"""The most changed files the rules are asked to place: past it the tree itself moved (a merge, a long-diverged branch), and the run takes the whole tier."""


def changes(root: Path, base: str = "") -> tuple[list[str], frozenset[str], str]:
    """(the paths the work changed, those that no longer exist, and who they are diffed against).

    ``base`` names the side when given, and the work is then what lies against it, the working copy
    included: a checkout whose HEAD stands where ``base`` stands still shows the changes on top of
    it, which is what `quick --base` diffs too, and answers that nothing is against it only when the
    trees match it exactly. Without a base the default is what a push is diffed against:
    `development` (or `main` where there is no `development`) when the branch has commits of its
    own, else the working copy, where an uncommitted change still shows. A checkout that stands
    where the side stands has nothing of its own, and the working copy is asked next. The side kept
    from the last look is told with the answer, for a run that says the reason after the choice.
    """
    named = False
    for side in ((base,) if base else ("development" if _live_ref(root, "development") else "main",)):
        try:
            start = affected.lines(root, "merge-base", side, "HEAD")[0]
            if not base and start == affected.lines(root, "rev-parse", "HEAD")[0]:
                # Without a base the answer is about the checkout's own work: a checkout that stands
                # where the side stands has none, and the working copy is asked next.
                continue
            names = _root_paths(root, "diff", "--name-only", "--no-renames", start) | _root_paths(
                root, "ls-files", "--others", "--exclude-standard")
            names |= _root_paths(root, "diff", "--name-only", "--no-renames", start, "HEAD")    # committed work: the index no longer shows it
        except (RuntimeError, OSError, IndexError):
            continue
        if names:
            LAST_SIDE[0] = side
            return sorted(names), _gone(root, names), side
        if base:
            named = True    # the side is answered for: an empty diff is its answer
    if base and named:
        LAST_SIDE[0] = base    # the named side stands where the checkout stands: there is nothing against it
        return [], frozenset(), LAST_SIDE[0]
    LAST_SIDE[0] = "its own changes"
    found, gone = affected.changed_since(root, "HEAD")
    return found, gone, LAST_SIDE[0]


def _root_paths(root: Path, *words: str) -> set[str]:
    """`git` ``words`` run in ``root``, with the paths spelled from it.

    A checkout that is a subtree of another repository answers an unscoped query in the outer
    tree's paths, and a checkout holding another's index answers a path-limited one with nothing:
    both spellings are asked, and a path kept only where ``root`` holds it or holds the tree it
    falls in - a deleted path is still under ``root``'s own directories.
    """
    found = set()
    for scoped in (True, False):
        try:
            lines = affected.lines(root, *words, *(("--", ".") if scoped else ()))
        except RuntimeError:
            continue
        held = {entry.name for entry in root.iterdir()}
        for line in lines:
            top, _, rest = line.partition("/")
            if top in held and (not rest or (root / top).is_dir()):
                found.add(line)
    return found


def _gone(root: Path, names: set[str]) -> frozenset[str]:
    """The paths of ``names`` the tree no longer holds: `affected` places a deleted module by the tests
    that named it, and a deletion no test named with the whole tier."""
    return frozenset(name for name in names
                     if not (root / name).exists() and not any(line == name for line in affected.lines(root, "ls-files", "--", name)))


LAST_SIDE = ["its own changes"]
"""Who the last `changes` diffed against, whatever side it settled on."""


def _live_ref(root: Path, name: str) -> bool:
    return subprocess.run(("git", "rev-parse", "--verify", "-q", name), cwd=root,
                          capture_output=True, check=False).returncode == 0


def selected(root: Path, *, base: str = "", tell=None) -> tuple[list[str], str]:
    """(the test files to run, the reason) for the change in ``root``; an empty choice means the run takes the whole tier."""
    files, reason, _ = choice(root, base=base, tell=tell)
    return files, reason


def choice(root: Path, *, base: str = "", tell=None) -> tuple[list[str], str, dict]:
    """(the test files to run, the reason, why each was chosen) for the change in ``root``; an empty choice means the run takes the whole tier.

    The choice is the one `affected_push.selected` makes for a push, made in the working copy
    instead of the pushed commits: the same `affected.select`, the same guards for a module that
    moved, the same fall-back when a path no rule can place. ``tell`` hears each line as it is said,
    and the reasons come back with the choice, so a run that shows its work asks the rules once.
    """
    tell = tell or (lambda line: None)
    names, gone, side = changes(root, base)
    side = LAST_SIDE[0]
    if not names:
        tell(f"changed: nothing changed against {side}")
        return [], "nothing changed", {}
    tell(f"changed: {len(names)} file{'' if len(names) == 1 else 's'} changed against {side}")
    if len(names) > FAR:    # a change of most of the tree - a merge, a long-diverged branch - is the whole tier's case
        tell(f"changed: the change touches {len(names)} files, more than the suite has to place")
        return [], "the change is wider than the suite", {}
    picked = affected.select(root, names, gone)
    if picked.unmapped and not picked.firm:
        # `affected` keeps the paths no rule places in `unmapped` and still selects what it can place beside
        # them; a path that places nothing at all is the whole tier's case, as `quick` reads it too.
        for path in picked.unmapped:
            tell(f"changed: {path}: {picked.reasons.get(path, 'no rule places it')}")
        return [], "a changed file no rule can place", {}    # `run` says what the tier is then, per caller
    for path in picked.unmapped:
        tell(f"changed: {path}: {picked.reasons.get(path, 'no rule places it')}: its users are selected")
    files = set(picked.files) - picked.loose
    if any(path.endswith((".py", ".rs")) for path in names if path not in gone) or gone:
        files.update(path for path in GUARD_TESTS if (root / path).is_file())
    if picked.loose:
        tell(f"changed: {len(picked.loose)} file{'' if len(picked.loose) == 1 else 's'} are reached only by a bare word "
             "in a string or a directory listing; they wait for CI")
    return sorted(files), "the rules placed every change", {test: picked.why[test][0] for test in files if picked.why.get(test)}


def why_each(files: list[str], why: dict) -> str:
    """The chosen ``files``, one a line with the rule that named it."""
    return "\n".join(f"{file}  # {why[file]}" if file in why else file for file in files)


def arguments(argv: list[str], files: list[str]) -> list[str]:
    """``argv`` with the selection in place of the word ``changed``, the ``--base``/``--brief``/``--why`` of the choice dropped."""
    words = [word for word in argv if word != "changed" and word not in ("--brief", "--why")]
    if "--base" in words:
        at = words.index("--base")
        del words[at:at + 2]
    return words + files


def run(argv: list[str], root: Path, *, follow=None) -> int:
    """`scripts/test changed`: choose the files the change reaches and run them as the tier.

    ``follow`` starts the run and is the runner's own follower: it keeps the job's record, its reuse
    and its phases identical to a named run's, with the chosen files as the run's arguments.
    """
    tell = lambda line: print(line, file=sys.stderr, flush=True)  # noqa: E731
    files, reason, why = choice(root, base=_flag(argv, "--base"), tell=tell)
    if files and len(files) > LIMIT:
        tell(f"changed: the change reaches {len(files)} test files, more than {LIMIT}")
        files, reason = [], f"the change reaches more than {LIMIT} test files"
    if reason == "nothing changed":
        # Nothing to answer for is one answer per hand: a person's terminal may still want the tier,
        # an agent has nothing to run and is told the tree is clean rather than left to guess at a 0.
        if testscope.agent_marked():
            print(f"changed: nothing changed against {LAST_SIDE[0]}: nothing ran", file=sys.stderr)
            return 0
        tell(f"changed: nothing changed against {LAST_SIDE[0]}: the run takes the whole tier")
        argv = [word for word in argv if word != "changed"]
        return follow(arguments(argv, [])) or 0
    if "--why" in argv:
        print(why_each(files, why) if files else reason)
        return 0
    if "--brief" in argv:
        print(chose(files, reason))
        return 0
    if not files:
        if not testscope.agent_marked():    # a person's terminal may take the whole tier
            tell(f"changed: {reason}: the run takes the whole tier")
            argv = [word for word in argv if word != "changed"]
            return follow(arguments(argv, [])) or 0
        # an agent's own rule: a run that cannot name a file may not widen to the suite it is refused
        print(f"changed: {reason}: {testscope.tier_refusal(TIER, [], root)}", file=sys.stderr)
        return 4
    if refusal := testscope.tier_refusal(TIER, files, root):
        print(f"changed: {refusal}", file=sys.stderr)
        return 4
    tell(f"changed: running {len(files)} test file{'' if len(files) == 1 else 's'}: "
         f"{' '.join(files[:6])}{' ...' if len(files) > 6 else ''}")
    started = time.monotonic()
    code = follow(arguments(argv, files)) or 0
    print(explain(code, time.monotonic() - started, chosen=len(files)), flush=True)
    return code


def _flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else ""


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:], Path(__file__).resolve().parent.parent))
