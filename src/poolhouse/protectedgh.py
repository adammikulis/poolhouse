"""Why a `gh` command may not run from an agent's shell: it changes how the repository is protected, publishes, or merges what no
review covers. A merge is judged by the branch its pull request goes into, however the command is spelled.
Standard library only: the guards load it by file through `protectedwrites`."""

from __future__ import annotations

import re

__all__ = ["changes_a_merge", "merge_target", "refusal"]

MUTATING = frozenset({"PUT", "POST", "PATCH", "DELETE"})
API_VALUES = frozenset({"-X", "--method", "-H", "--header", "-f", "-F", "--field", "--raw-field", "--input", "-q", "--jq",
                        "-t", "--template", "--hostname", "--cache", "-p", "--preview"})
API_BODY = ("-f", "-F", "--field", "--raw-field", "--input")
ADMIN = re.compile(r"rulesets?|protection|secrets|variables|environments|collaborators|hooks|keys|invitations|merges"
                   r"|git/refs|releases|actions|dispatches|workflows|teams|memberships|transfer|rename|branches|rules|pulls/[^/]+/merge")
GRAPHQL = re.compile(r"BranchProtectionRule|Ruleset|mergePullRequest|enablePullRequestAutoMerge|updateRepository"
                     r"|deleteRepository|updateRef|createRef|deleteRef|Secret", re.I)
GH_BLOCKED: dict[str, frozenset[str] | None] = {
    "secret": None, "variable": None, "ruleset": None, "extension": None,
    "repo": frozenset({"edit", "delete", "rename", "archive", "transfer"}),
    "workflow": frozenset({"enable", "disable"}), "release": frozenset({"create", "delete", "edit", "upload"}),
    "auth": frozenset({"login", "logout", "refresh", "setup-git", "token", "switch"}),
    "alias": frozenset({"set", "import"}), "config": frozenset({"set"})}
CHECK_WORKFLOWS = frozenset({"ci.yml", "redteam.yml", "audit.yml", "pool-check.yml", "release-dry-run.yml"})
"""The workflows an agent may start by name: they only check. Any other can publish."""

MERGE_VALUES = frozenset({"-R", "--repo", "-b", "--body", "-F", "--body-file", "-t", "--subject", "-A", "--author-email",
                          "--match-head-commit"})
"""The options of `gh pr merge` that take a value, which is not the pull request."""
KEEPS = frozenset({"cd", "echo", "printf", "true", "false", "sleep", "date", "pwd", "ls", "cat", "head", "tail", "grep", "egrep",
                   "fgrep", "wc", "test", "[", "set", "export", "unset", "for", "done", "fi", "lead-review", "close-work",
                   "poolhouse-workspace", "jq"})
"""Commands that may run ahead of a merge on the same line: none changes which pull request, branch or repository `gh` reads."""
GIT_KEEPS = frozenset({"fetch", "pull", "push", "status", "log", "show", "diff", "rev-parse", "rev-list", "merge-base", "branch",
                       "add", "commit", "describe", "worktree", "tag", "ls-remote", "ls-files"})
GH_KEEPS = frozenset({("pr", "view"), ("pr", "checks"), ("pr", "list"), ("pr", "status"), ("pr", "diff"), ("pr", "merge"),
                      ("pr", "comment"), ("pr", "create"), ("pr", "edit"), ("run", "view"), ("run", "list"), ("run", "watch")})
MOVES_GH = ("GH_HOST", "GH_CONFIG_DIR", "GIT_DIR", "GIT_WORK_TREE")
"""Variables that change which repository a merge reads."""


def _verbs(args: list[str]) -> list[str]:
    """The words of a `gh` command line that are not options or the repository an option names."""
    return [a for i, a in enumerate(args) if not a.startswith("-") and args[i - 1:i] not in (["-R"], ["--repo"])]


def changes_a_merge(verb: str, args: list[str], git_sub: str) -> bool:
    """Whether the command ``verb`` with ``args`` could change what a `gh pr merge` after it on the same line reads."""
    if verb == "git":
        return git_sub not in GIT_KEEPS
    if verb == "gh":
        pair = tuple(_verbs(args)[:2])
        retargets = pair == ("pr", "edit") and any(a == "--base" or a.startswith(("--base=", "-B")) for a in args)
        return retargets or pair not in GH_KEEPS
    return verb not in KEEPS


def merge_target(args: list[str]) -> tuple[str, str]:
    """The pull request a `gh pr merge` names (number, URL or branch; empty for the current branch's) and the repository it names."""
    words: list[str] = []
    repo, i = "", 0
    while i < len(args):
        word = args[i]
        i += 1
        if not word.startswith("-"):
            words.append(word)
            continue
        name, equals, value = word.partition("=")
        if not word.startswith("--"):
            # of short options written together, the first that takes a value takes the rest of the word, or the next word
            at = next((n for n, letter in enumerate(word[1:], 1) if f"-{letter}" in MERGE_VALUES), 0)
            if not at:
                continue
            name, value = f"-{word[at]}", word[at + 1:].removeprefix("=")
            equals = value
        if name in MERGE_VALUES:
            if not equals:
                value = "".join(args[i:i + 1])
                i += 1
            if name in ("-R", "--repo"):
                repo = value
    return (words[2] if len(words) > 2 else ""), repo


def _merge(args: list[str], shell) -> str:
    if any(a.startswith("--admin") for a in args):
        return ("`gh pr merge --admin` merges past the required checks: refused to an agent; wait for them with "
                "`gh pr checks N --watch` and merge without it.")
    if shell.before:
        return (f"`{shell.before}` runs ahead of this merge in the same command and could change what `gh` reads: refused to an "
                "agent; run `gh pr merge` in a call of its own.")
    given = {**shell.variables, **shell.assigned}
    if moved := next((name for name in MOVES_GH if name in given), ""):
        return f"{moved} changes which repository this merge reads: refused to an agent; drop it and name the repository with `--repo`."
    selector, repo = merge_target(args)
    selector, repo = shell.home(selector), shell.home(repo or given.get("GH_REPO", ""))
    if any("$" in word or "SUB" in word for word in (selector, repo)):
        return ("the guard cannot read which pull request this merge names: refused to an agent; write its number "
                "(`gh pr merge 12 --merge`).")
    if why := shell.released(str(shell.here), (selector, repo)):
        return ("this pull request does not go into the development branch, or `gh` could not say which: refused to an agent until "
                "a session other than its authors records a `poolhouse-workspace land-review` accept of this checkout's commit and "
                f"the checkout is clean; {why}. A pull request into the development branch merges as `gh pr merge N --merge`.")
    return ""


def refusal(args: list[str], shell) -> str:
    """Why ``gh ARGS`` may not run in ``shell`` (`protectedwrites.Shell`); an empty string when it may."""
    verbs = _verbs(args)
    head, rest = (verbs[0] if verbs else ""), verbs[1:2]
    if head == "pr" and rest == ["merge"]:
        return _merge(args, shell)
    if head == "workflow" and rest == ["run"] and not (verbs[2:] and verbs[2] in CHECK_WORKFLOWS):
        return ("`gh workflow run` of anything but a workflow that checks can publish: refused to an agent; start one that checks, "
                f"named before any flag ({', '.join(sorted(CHECK_WORKFLOWS))}).")
    blocked = GH_BLOCKED.get(head, frozenset({"-"}))
    if blocked is None or (rest and rest[0] in blocked):
        named = " ".join(["gh", head, *rest])
        return (f"`{named}` changes how the repository is protected, what it publishes or who may act on it: refused to an agent; "
                "read with `gh ... list`, `view` or `gh api` (GET), and put a change to the settings in a pull request of "
                "`scripts/github-protection`.")
    return _api(args) if head == "api" else ""


def _endpoint(args: list[str]) -> str:
    skip = False
    for a in args[1:]:
        if skip:
            skip = False
        elif a in API_VALUES:
            skip = True
        elif not a.startswith("-"):
            return a
    return ""


def _api(args: list[str]) -> str:
    method = next((args[i + 1].upper() for i, a in enumerate(args[:-1]) if a in ("-X", "--method")), "")
    body = any(a in API_BODY or a.startswith(("--field=", "--raw-field=")) for a in args)
    endpoint = _endpoint(args)
    if endpoint == "graphql":
        return ("a GraphQL change to protection, refs or a merge is refused to an agent; a query that only reads runs."
                ) if GRAPHQL.search(" ".join(args)) else ""
    writes = method in MUTATING or (body and not method)
    if writes and (ADMIN.search(endpoint) or re.fullmatch(r"repos/[^/]+/[^/]+/?", endpoint)):
        return (f"`gh api` writing to {endpoint} (protection, secrets, releases, refs, settings or a merge) is refused to an agent; "
                "a GET of it runs, and `scripts/close-work` removes a branch development holds.")
    return ""
