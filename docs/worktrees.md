# Worktrees: landed, new or work

Nothing is recorded about a worktree. Git is asked each time, and a tree is one of three things.
The development branch is the branch the primary checkout is on, and the primary checkout is never a row.
Code: `src/poolhouse/trees.py`, `gitstate.py`, `branches.py`, `leftovers.py`, `tidy.py`, `scripts/close-work` and
`scripts/worktrees`.

| state | meaning |
| --- | --- |
| landed | clean, and every commit is in the development branch history; equivalent patches alone do not establish this |
| new | clean, and its branch (HEAD when detached) has no history beyond its creation: a tree nobody has committed in yet |
| work | anything else: a commit development lacks, a changed or untracked file, an ignored file that is not rebuildable, an edit the index hides, a merge or rebase in progress, a tree git cannot read |

Clean means `git status --porcelain --ignored` (submodule edits included, whatever `submodule.*.ignore` says) shows
nothing except the ignored files a build or a test run recreates: `dist/`, `build/`, `packaging/build/`,
`.build-venv/`, `.build-work/`, `node_modules/`, `__pycache__/*.pyc`, `.pytest_cache/`, `.mypy_cache/`,
`.ruff_cache/`, `.testmondata*`, `.coverage*`, `app/target/`, the Android `build/` and `.gradle/` folders, the generated
folders of `app/src-tauri/` and `tests/_generated_*/` (`REBUILDABLE` in `gitstate.py`). **Those ignored files are
deleted by `close-work`, and with the tree by `close` and `sweep`**; nothing keeps them. Any other ignored file, such as a key or a
private note, and any nested repository make the tree work.

Clean also means no index entry hides an edit: a file marked `--assume-unchanged`, `--skip-worktree` or
fsmonitor-valid (`git ls-files -v -f` shows it in lowercase or as `S`) makes the tree work, because `git status`
does not show the file. `gitstate.hidden` is the one place that decides this; the test-result hash
(`poolhouse.activity.gate.tree_hash`) asks it too. In a sparse checkout, a skip-worktree entry whose file is absent is
the commit's own content and does not count.

A work tree is never removed automatically, but for a clean one whose pull request is over ("The tidy").

## Closing work

```
scripts/close-work [PATH]     # the one command an agent runs last (the close-work skill)
```

For a tree with commits development lacks it runs the affected tests and the gate and states what is open: commits not
pushed or not landed, the pull request, uncommitted paths. It then cancels the caller's jobs of kind test and stops the processes
the tests left in the tree (in a tree it does not run in, only when development holds all of it and nothing else works in or
runs from it), deletes its build output, releases its claims and marks a tree with no uncommitted path
*finished*. A finished tree that development holds is removed at once with its branch; a tree the harness locks for the
agent asking is removed when that agent stops; unlanded work stays with its branch and goes by itself after its merge. It
ends with the tidy. Exit 0: nothing is open; 1: a check failed; 3: something is open.

## The tidy

Nobody tidies by hand. `poolhouse.tidy` fetches origin, removes the trees that are due and deletes the branches
whose work has ended. It starts in the background after a Claude subagent's stop, a Codex stop, the end of a local agent job,
a `gh pr merge` command of a Claude session and a `git merge` or `git pull` (the `post-merge` hook): only on the person's
machine and in a repository whose hooks are installed (log: `<git-common-dir>/poolhouse-tidy.log`).
`scripts/worktrees sweep` runs the same tidy in the foreground, and `close-work` installs the hooks in a checkout that
has none. The daily check `branches-tidied` starts it once a day, so a pull request merged on the web or on another device
is tidied with no hook or pull having run here.

A tidy that failed (an error, origin or `gh` unreachable) or was started and never finished is said by `close-work`, by
`poolhouse doctor` and by that daily check, until one succeeds or, for a run that never finished, for a day.

| tree | removed |
| --- | --- |
| finished and landed | at once |
| finished and new | ten minutes after it was finished |
| landed, not finished | after ten minutes with no change to its directory, HEAD, index or HEAD log |
| new, or held by a live agent or claim | after a day untouched, whatever `--min-age` says |

No tree is removed while a process works in it or runs a program from it. A tree is finished by `close-work` or its subagent's stop, until it gets
another commit or the subagent starts again. The harness's lock (`claude agent agent-ID (pid N ...)`) is lifted only from
the finished tree it names; any other lock of a live process keeps its tree. A process a test left in a tree that is about to
be removed is stopped first when it is shown to be an orphan (pytest's variables or folders, no test run owning it, and what
started it gone). No other process is, and nothing is signalled in a tree that holds work or that anything else works in or
runs from.

A branch is deleted when development holds all of it: every commit of it is in development's history (a patch
development holds only as another commit does not count, as for a tree). That covers local branches and branches of `origin`. These stay: `main`, `master`, the
development branch, `backup/`, `promote/`, `release/` and version branches, a branch checked out in a tree or claimed, a
local branch made less than a day ago with no history, a remote branch with an open pull request (and every remote
branch when `gh` cannot list them), and anything with work development lacks, but for one case.

A branch development lacks commits of goes too when its pull request is merged (a squash or a rebase merge) or was closed
a day ago, at exactly the commit the branch is at, and no open pull request comes from or merges into it. Its commits are
first written to a verified bundle and a patch in `poolhouse-bundles/` in the git directory; a branch that cannot be saved
stays. A clean tree on such a branch is bundled and removed the same way, after a day untouched or once finished. A tree
with anything uncommitted, a branch that moved past its pull request and work with no pull request all stay.

A remote branch is deleted only by that
code: its push carries `POOLHOUSE_DELETE_BRANCH`, and `scripts/hooks/pre-push` proves the same again before it lets an
agent's deletion through. A deletion typed by hand is refused to an agent.

`sweep` ends with `scripts/primary_sync.py`, which fast-forwards the primary checkout to `origin/<dev>` (docs/landing.md,
"The primary checkout follows origin"). A tree git cannot read (a corrupt `.git` file, a git command that stalls) is
listed as unreadable work, flagged by the report, and never breaks the listing.

```
scripts/worktrees                                   # one line per tree: branch, ahead and behind, age, landed or work
scripts/worktrees sweep [--min-age SECONDS]         # the tidy, then primary_sync
scripts/worktrees close TREE --landed               # a landed tree, now
scripts/worktrees close TREE --bundle               # unlanded commits go to a verified git bundle first
scripts/worktrees close TREE --abandon "reason"     # saves the uncommitted changes, removes the tree, keeps the branch
```

The report prints, for every tree, the branch, commits ahead of and behind development, the age of its newest
commit, the path, and `[landed|work unlanded=N dirty=N]`, with a note under a long or stale branch. It exits 1 for a tree
it cannot read.

`close` runs from outside the tree and never on the primary checkout. `--landed` refuses a tree that is work.
`--bundle` refuses dirty files and a tree with nothing to bundle, writes the commits to
`poolhouse-bundles/` in the git directory, verifies that the bundle holds the tip, then removes the tree and sets
the branch description to `bundled: PATH`. `--abandon` needs a reason and is the explicit discard: a dirty tree is accepted, after
`git diff HEAD` (`NAME-HEAD.dirty.diff`) and a tar of every changed, untracked, hidden and non-rebuildable ignored file
(`NAME-HEAD.dirty.tar`) are written next to the bundles and the removal refuses if they cannot be written; it then sets the
description to `abandoned: REASON`. Removal forces only `--abandon` of a dirty tree, after the files are saved.

A tree removed some other way (`git worktree remove`, `rm -rf` then `git worktree prune`) leaves nothing to
reconcile.

## Recovery workflow

Coding sessions use their authenticated agent identity. Connect and device-session setup may run automatically for the
agent's own session through supported tooling. Agents never initialize a human workspace, read an owner credential file,
or mint a person's credentials. Explicit invalid credentials remain errors; a board selected on another device never
falls back to a board on this device.

1. Acquire authenticated branch, worktree and file-area claims before mutation. Record the task, owner, process
   identity, source commit and expiry. Use task-scoped handoffs for an existing reservation and verify expired or
   dead-worker recovery.
2. Create isolated worktrees beside the primary checkout. A failed checkout releases its reservation. Keep independent
   workers on separate branches and paths.
3. Preserve uncommitted changes and unique commits before integrating. Review independently and run affected tests and
   structural/security gates. Integrate through a gated fast-forward to the development branch; synchronize only the
   development branch with its upstream.
4. Before cleanup, inspect unmerged commits, tracked/untracked changes, ignored state and live worker ownership.
   Preserve unique data and never remove a tree used by an active worker.
5. Remove a landed, clean worktree from outside that tree; delete its merged local branch and prune registrations.
   Verify `git worktree list` no longer contains the path before completion.
6. When Windows or Cloud Files refuses cleanup, record the exact path and retryable state. Recovery verifies absolute
   administrative paths remain within the selected repository and avoids following reparse-point targets. Keep
   completion pending while registration remains.

Affected Windows checks use the maintained test broker. Linux testing runs on the WSL device through
`scripts/test-on-linux`. Full suites run in the background after reviewed batches; workers run affected checks and
report exact commands, commits, results and platform gaps.

## A subagent's stop

The Claude `SubagentStop` hook (`scripts/hooks/claude-subagent-stop`, `tree_events.py`) never blocks a stop and cancels
no job. It marks the subagent's own worktree (`agent-ID`) finished and starts the tidy; `SubagentStart` takes the mark
away again.
