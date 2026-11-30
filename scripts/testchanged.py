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

Without `--base`, every branch is asked against - from its *fork* with HEAD, the last commit the two
histories share - nearest first, a main line first among them; see `_sides`. A side's own commits
lie below its fork, out of the answer, so no side's drift is traded for the checkout's work.

A change no rule can place is said plainly: a person's terminal takes the whole tier, an agent is
refused and told to name files, as `scripts/test all` refuses it too. A tree with nothing changed runs nothing for an
agent, and takes the tier in a person's terminal, who may always run it.
Nothing here weakens, skips or deletes a test: it chooses which tests to run.
"""

from __future__ import annotations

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


WORKING = "its own changes"
"""The ground a tree's own diff against HEAD stands on, where no side stands below it."""


def changes(root: Path, base: str = "") -> tuple[list[str], frozenset[str], str]:
    """(the paths the work changed, those that no longer exist, and who they are diffed against).

    ``base`` names the side when given, and the work is then what lies against it, the working copy
    included: a checkout whose HEAD stands where ``base`` stands still shows the changes on top of
    it, which is what `quick --base` diffs too, and answers that nothing is against it only when the
    trees match it exactly. Without a base the sides are `_sides`, nearest first - `development`
    first of all where one exists - and a side answers from its fork with HEAD with the paths the
    checkout changed above it: its commits, its merges and its working copy, never the side's own
    commits, which the fork leaves below the answer. When no side answers - none exists, or each
    stands where the checkout stands, or holds them all above its own commits - the work is the
    tree's own diff against HEAD, and the nearest side below HEAD is named with it as the ground
    the tree's work stands on, the working copy where no side stands below.
    """
    if base:
        try:
            start = affected.lines(root, "merge-base", base, "HEAD")[0]
            names = _work_against(root, start)
        except (RuntimeError, OSError, IndexError):
            names = set()
        LAST_SIDE[0] = base
        if names:
            return sorted(names), _gone(root, names), base
        found, gone = affected.changed_since(root, "HEAD")
        return found, gone, base    # the side stands where the checkout stands: the tree's own diff answers
    sides = _sides(root)
    for fork, name in sides:
        try:
            names = _work_against(root, fork)
        except (RuntimeError, OSError, IndexError):
            continue
        if names:
            LAST_SIDE[0] = name
            return sorted(names), _gone(root, names), name
    # Every side answered empty: the checkout stands where each side stands, or holds them all
    # above its own commits. The work is then the tree's own diff against HEAD, and the side to
    # name with it is the nearest one below HEAD - the ground the tree stands on, whose commits
    # the diff against HEAD leaves out of the answer. Where no side stands below, none names a
    # ground, and the working copy is the answer's ground.
    LAST_SIDE[0] = WORKING
    for fork, name in sides:
        try:
            if not _is_sha(fork):
                continue    # a side with no fork to measure from names no ground
            count = affected.lines(root, "rev-list", "--count", f"{fork}..HEAD")
            if count and count[0].isdigit() and int(count[0]) != 0:
                LAST_SIDE[0] = name    # the ground the tree stands on: a side with commits below HEAD
                break
        except (RuntimeError, OSError):
            continue    # unsure asks the next side, which is the safe answer for a side it cannot read
    found, gone = affected.changed_since(root, "HEAD")
    return found, gone, LAST_SIDE[0]


def _work_against(root: Path, start: str) -> set[str]:
    """The paths the checkout changed against commit ``start``: its tree, its index and its untracked files."""
    names = _root_paths(root, "diff", "--name-only", "--no-renames", start) | _root_paths(
        root, "ls-files", "--others", "--exclude-standard")
    return names | _root_paths(root, "diff", "--name-only", "--no-renames", start, "HEAD")    # committed work: the index no longer shows it


def _sides(root: Path) -> list[tuple[str, str]]:
    """The sides a work is asked against, nearest first, as (base, side): named branches and the
    commit each answers from, a main line (`development`, else `main`) first wherever it stands
    among them.

    A side answers from its *fork* with HEAD - the last commit the two histories share. What lies
    above the fork - this checkout's commits, its merges and its working copy - is what a diff
    from the fork answers for. A side whose tip stands at the fork is the base this work grew
    from, and its tip is its fork. A side that drifted past its fork grew beside this work (a
    sibling branch, a remote moved on), and a checkout above its fork holds none of the side's
    commits: a diff from the fork answers with the checkout's work - or nothing - and holds none
    of the side's own commits, which lie below the fork. The answer from the fork therefore holds
    the checkout's work alone, and no side's drift belongs in it.

    Distance is HEAD's commit count above the base - the width of the work that base answers for -
    and the nearest fork is asked first, so a worktree two commits past the main line answers for
    those two commits, not the drift since. A count of a side's *own* history (what a first cut
    ranked sides by) is no such width: a branch that diverged long ago and kept moving scores the
    larger count yet is the farther side, and ranking by it picked a far, wrong side and answered a
    whole tree for a two-file branch (the mis-selection this rule replaces).

    A side standing exactly where the checkout stands has its fork at HEAD's own commit and
    answers nothing, and the next side answers; when no side answers, `changes` falls back to the
    tree's own diff against HEAD. A side keeps its own fork whatever the measuring git answers:
    a side the batch left unread is asked its own `merge-base`, and one with no base at all is
    measured from its tip. An unreadable distance then ranks the side last - a side is
    never dropped for a git that did not answer it, for only a fork of HEAD's own commit answers
    nothing.

    What the pass reads is what it can tell apart: `rev-list --left-right --cherry-pick
    --topo-order --count ...<tip> HEAD` counts one history, not one side a line, so a batch whose
    sides stand apart answers a line a side and a batch that folds - every branch of one main line
    answering a single line, which is most of a real repository - answers none of them. Those sides
    are asked one `merge-base` each, which is the per-branch git a first cut made 560 calls of on
    this checkout's 280 branches - 2.7 s - and the fold is why a branch of its own, where the work
    answers the rules in 0.05 s, pays nothing for the rest. A wide checkout is the case that needs
    no sides: its diff answers against the main line, and `changes` stops at the first side that
    holds files, before the rest are asked. A remote-tracking ref (`origin/development`) is a side
    like any other and answers from its fork with HEAD too: a worker's fresh clone sees its main
    line nowhere else, and a side's *tip* is never the answer - what lies above the fork is the
    checkout's work, and the side's own commits lie below the fork, out of it.
    """
    try:
        head = affected.lines(root, "rev-parse", "HEAD")[0]
        rows = affected.lines(root, "for-each-ref", "--format=%(objectname) %(refname)",
                              "refs/heads", "refs/remotes/origin")
    except (RuntimeError, OSError, IndexError):
        return []
    measured = _distances(root, head, rows)
    found = []
    for line in rows:
        tip, _, name = line.partition(" ")
        name = _short(name)
        if not tip or tip == head:
            continue    # the side stands where the checkout stands: nothing lies against it
        fork, distance = measured.get(tip, ("", FAR))
        if not fork:
            fork = _fork(root, tip, head) or tip    # an unmeasured side keeps its own fork: its tip when no git names a base
            distance = FAR
        if fork == head:
            continue    # the checkout stands at this side's tip, or holds it whole: nothing lies against it
        found.append((distance, fork, name))
    found.sort()
    ordered = [(fork, name) for _, fork, name in found]

    def is_main(name: str) -> bool:
        """Whether ``name`` spells a main line: `development` or `main`, a bare branch or a remote-tracking ref of one."""
        return name.rpartition("/")[2] in ("development", "main")
    return [row for row in ordered if is_main(row[1])] + [row for row in ordered if not is_main(row[1])]


def _distances(root: Path, head: str, rows: list[str]) -> dict[str, tuple[str, int]]:
    """The (fork, HEAD's commits above it) of every branch tip in ``rows``, from two calls to git.

    `rev-list --left-right --cherry-pick --topo-order --count ...<tip> HEAD` answers every side at
    once, one line a side in the order the tips were asked: its own commits left of the fork, HEAD's
    commits above it on the right. The right field is the distance; the left is a side's own history,
    which is no distance.

    The (fork, distance) of every side a batch answers apart: the pass is cheap because git folds a
    batch into one answer when the sides share their history, so a batch's two calls -
    `rev-list --left-right --cherry-pick --topo-order --count ...<tip> HEAD` and
    `merge-base --octopus` - carry only the sides they proved apart. The rev-list answers a line a
    side, left of its own commits and right of HEAD's above the fork, only when no side's history
    stands inside another's: a line that counts a whole batch answers no side apart, and a batch
    that folds - every branch of one main line, which is most of a real repository - leaves its
    sides to the one `merge-base` `_sides` asks them. So does a batch whose merge-bases are more
    than one commit, since `--octopus` names the base of them all and that is no side's own fork.
    What the batch reads is a side's own history on the left and no distance: only the right field,
    HEAD's commits above the fork, is read.

    A git that answers the fold in fields that are not two whole numbers must not end the
    selection. One crashed it - reading a number off the two-field line (`2`, from `2\t1`) raised
    `ValueError: invalid literal for int() with base 10: '2\\t1'` - so such a line gives no entry,
    and a side measured by no line at all is asked last, where its answer widens the run rather than
    losing its tests. A side the batch itself refused waits the same way, and keeps its own fork:
    an unmeasured side falls back to one `merge-base` in `_sides`, never to HEAD's own commit, which
    is the one git fact that could drop a side out of the ask for good.
    """
    tips = [line.partition(" ")[0] for line in rows if line.partition(" ")[0]]
    found: dict[str, tuple[str, int]] = {}
    for place in range(0, len(tips), BATCH):
        batch = tips[place:place + BATCH]
        try:
            answers = affected.lines(root, "rev-list", "--left-right", "--cherry-pick", "--topo-order",
                                     "--count", *(f"...{tip}" for tip in batch), head)
        except (RuntimeError, OSError):
            answers = []    # a git that will not answer the batch: its sides go unmeasured, and unmeasured asks last
        if len(answers) != len(batch):
            continue    # the batch folded its sides into one history, or refused it: the fold names no side apart
        try:
            forks = affected.lines(root, "merge-base", "--octopus", head, *batch)
        except (RuntimeError, OSError):
            continue    # no fork named for the batch: its sides go unmeasured, and unmeasured asks last
        if len(forks) != 1:
            continue    # more than one merge-base group in the batch: the fold names no single fork
        unreadable = []
        for tip, line in zip(batch, answers, strict=True):
            counts = _two_counts(line)
            if counts is None:
                unreadable.append(line)    # a distance this git does not answer: the side waits its turn
                continue
            found[tip] = (forks[0], counts[1])
        if unreadable and not found:
            print(f"testchanged: git answered {len(unreadable)} side(s)' distance as {unreadable[0]!r}, "
                  "not two counts; asking those sides last", file=sys.stderr, flush=True)
    return found


def _fork(root: Path, tip: str, head: str) -> str:
    """The commit where ``tip`` forks from ``head``, asked one side at a time.

    `changes` and `_sides` call it only for a side the batch left unmeasured - once a side, not a
    branch a time - so a repository of unreadable batches costs calls, not seconds. A git that
    answers no base leaves the side measured from its own tip, which asks the next side: a side
    with no base answers nothing a diff can add.
    """
    try:
        found = next(iter(affected.lines(root, "merge-base", head, tip) or ()), "")
    except (RuntimeError, OSError):
        found = ""
    return found if _is_sha(found) else ""    # a side with no base named is measured from its own tip by `_sides`


def _two_counts(line: str) -> tuple[int, int] | None:
    """The two whole numbers of a `--left-right --count` line, or nothing when it holds others."""
    words = line.split()
    try:
        left, right = (int(word) for word in words)
    except (ValueError, TypeError):
        return None
    return (left, right) if len(words) == 2 else None


def _is_sha(word: str) -> bool:
    """Whether ``word`` is what a git command answers a commit with."""
    return len(word) == 40 and all(character in "0123456789abcdef" for character in word)


def _short(name: str) -> str:
    """A branch's own name from the ref a listing answers it with."""
    return name.removeprefix("refs/heads/")


BATCH = 200
"""The branches one `rev-list` call is asked about, so a repository of thousands of branches stays a handful of calls."""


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
