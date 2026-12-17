# Landing

Work lands on the development branch by GitHub pull request; there is no landing script. The development branch is the
one the primary checkout is on (`POOLHOUSE_DEV_BRANCH` overrides it) and never `main`.

1. **Prepare.** In the branch's own worktree beside the primary checkout: `git fetch origin`, merge `origin/<dev>`, run the
   change's focused tests with explicit `scripts/test` selectors, and commit by named files. Avoid repeated unaffected checks.
2. **Open a pull request.** `git push origin HEAD` (plain, never forced), then `gh pr create --base <dev>`. The
   description holds one `Author-agent: <name>` line for each agent that wrote the change. The author never merges it.
3. **Review.** "Review of a pull request" below. A new commit needs a new review.
4. **Merge.** The reviewer waits for the required checks and runs the printed command.
   A backlog job's accepted work takes steps 2 to 4 in one command, `poolhouse job backlog land ID`, which a lead runs after its grade and the
   backlog runner finishes with no session open (docs/jobs/README.md).
5. **Close.** The author ends with `scripts/close-work`; after the merge the tidy removes the finished worktree and its
   local and remote branches by itself (docs/worktrees.md).

## Review of a pull request

The agent that spawned the author reviews the change by default, and any session other than the authors may instead: a
subagent of the author, a sibling, or another agent of the same model, whatever its model, harness or place in the tree of
who started whom, because a different session is a different context window. The owner is never required. One command records the verdict on the exact commit that was read, and it is the only way an agent posts the
`lead-review` status:

```sh
scripts/lead-review <PR> <SHA> --verdict accept|reject --note "what was read and why"
```

It refuses a pull request that is not open into the development branch, or whose head is no longer `<SHA>`.

**A delta re-review** stands on an earlier accept of the same pull request and covers only what changed since:

```sh
scripts/lead-review <PR> <SHA> --verdict accept --note "what changed since, and why it is safe" --delta-from <EARLIER>
```

`EARLIER` is a commit of the pull request, before its head, with a standing accept; no reject may stand on a commit after it; the head is ahead
of it in a straight line. The paths the pull request itself changes since `EARLIER` (what development brought in by a merge is left out, a rename is
counted under both names) must all be test files (`tests/test_*.py` directly in `tests/`; every helper module, plugin and fixture there is read by `conftest.py` and so never a delta), documentation (`docs/*.md`) or `.github/workflows/ci.yml`, and none of the guard, authority,
red-team, gate, isolation or workflow-pinning tests, the shared kits and support files, any `conftest.py` or `__init__.py`, the rule files,
`docs/agent-policy.md`, `docs/github-protection.md`, `docs/landing.md`, `docs/gates.md` and `docs/glossary.md`; `ci.yml` never together with a test
that pins a workflow; case is ignored. The list is `scripts/review_scope.py`; what it does not name needs a full review. The comment and the status
(`passed by NAME (delta from EARLIER)`) record the base. The author's own session never delta-accepts either: the author check is the same. GitHub's comparison shows a symlink by name only, so the reviewer reads the target of any link in a delta.

**A branch that is behind the development branch** is accepted only when no path changed on both sides since it left (the comparison is
GitHub's `compare`, so a rename counts under both names) and everything it changes is a plain test or plain documentation (`tests/test_*.py` directly in `tests/`,
`docs/*.md`, none of the denied paths in `scripts/review_scope.py`). Anything else, or a comparison that fills GitHub's 300-file list on either
side, needs development merged into the branch, pushed and the result reviewed (a default deny). The development
branch's rule asks for no up-to-date branch, so GitHub never blocks a merge for being behind; the required checks ran on GitHub's merge of the
head with the development branch as of its last push, and a merge conflict is GitHub's own refusal. It accepts
nothing for an author the description names, however that session comes back (the same name, resumed, or ended and
registered again), and nothing from a backlog runner's session; every other session may accept. The node adds the same rule
for the commit, judged when the review is written: a session that ever held the claim on the branch named, or on any local branch of
the board's git project that carries the commit, does not review it, whatever branch name its review gives; a review that was written
stands whatever its reviewer claims afterwards. For `main` and promotions the accept counts only while a local branch carries the commit. A pull request that names no author is accepted
only when a bot opened it. It then records the `land-review` verdict on the board, posts the note as a comment on the pull
request (the repository is public) and sets the `lead-review` commit status on that commit. After an accept it prints:

```sh
gh pr merge <PR> --merge --match-head-commit <SHA>
```

The guard (`poolhouse.worktreerules.release_refusal`) allows an agent that command, alone on its line but for a leading
`cd PATH &&` and output redirects, when the pull request targets the development branch. It asks `gh` for that branch and nothing else, with the standard library, so
it works under whatever Python runs the hook. The review and the checks are GitHub's to require: the development branch's
rule asks for a pull request and the `gates`, `gate-node` (once `scripts/dev-branch-rule --apply` has added it, an owner step), `privacy`, `licenses` and `lead-review` checks (`scripts/dev-branch-rule`
applies it, to the branch it names), and `--match-head-commit` makes GitHub refuse a head that moved. No agent skips a
required check: `gh pr merge --admin` and a write to the merge API are refused. Any other
`gh pr merge`, a pull request into another branch and one `gh` cannot read keep the rule for `main`: a standing
`land-review` accept of the checkout's commit by a session other than its authors, and a clean checkout; where `gh` could not read the pull
request, the refusal gives its error. The command names no `--delete-branch` (`gh` fails on a branch a worktree holds): the tidy it starts removes
the finished tree and both branches.

**What the status is not.** Every agent uses the owner's GitHub sign-in, so GitHub cannot take a formal approval and
nothing there stops an agent from setting a status by hand, which the process forbids; the authors are the names the
description gives. The same sign-in administers the repository, and the rule lets an administrator bypass it while
merging a pull request; the guard refuses `--admin`, the flag `gh` asks for to do that. `lead-review` records the
process. It is not a security boundary. The attack pass (docs/agent-policy.md, "Attack first") stays advice, and an author
still runs its own checks.

## The guards' Python

A hook starts under whatever `python3` its `PATH` finds. What needs the package's dependencies (the release check, and
the push hook's search for a harness above it) runs under that interpreter when it has them, else under the installed
runtime's (`scripts/hooks/hook_python.py`). With neither, a push of `main` or a merge that needs the release check is
refused, and the refusal names the interpreter, the modules it lacks and where a runtime was looked for.

## The push hook

`scripts/hooks/pre-push` is a fast ref guard. An agent can push a branch forward, and a branch development holds is
deleted through `scripts/close-work` and the tidy alone (docs/worktrees.md, "The tidy"). A push to `main` passes only with a
standing review (docs/agent-policy.md, "The owner's `main`"); tags, other refs, every other deletion, unknown commit
objects and non-fast-forward updates refuse. Every input record is checked, including a forbidden ref accompanying an otherwise valid
push. That the development branch takes work only by pull request is for a rule GitHub holds on that branch to enforce,
not for the hook.

The hook does not run tests, builds, Python/data scans, board review queries, worktree scans or CI watchers. Run focused
tests for the change separately; CI runs the quick checks on pull requests into development and broader suites on pull
requests into main, main and nightly schedules.

`python scripts/hooks/affected_push.py` remains an explicit affected-test check when useful. It is not invoked by
Git's push hook; the CI job `affected` runs it on a pull request into development. Existing pre-commit checks and the
plan's native proof requirements remain separate.

## Reviews

`land-review` is the `poolhouse-workspace` command for the board's `landing` entries (docs/node.md, "Landing reviews");
`device-trust` names the devices whose `task` and `grant` entries this device counts. A merge into `main` asks for a
standing accept on the board; for a merge into development GitHub asks for the pull request's `lead-review` status. The
runtime deployment of a commit that is not yet on the development branch (`runtime_unmerged.py`) asks for a standing accept of
that exact commit from a reviewer other than the lead that deploys it.

## The primary checkout follows origin

After publishing, agents fetch and fast-forward clean development checkouts to stay in sync. The optional explicit
validation helper `scripts/hooks/pushed` starts
`scripts/primary_sync.py --dev BRANCH --sha SHA` detached after an agent's push, on the person's machine only, and
`scripts/worktrees sweep` runs it last. The script waits up to 60 seconds for `git ls-remote origin BRANCH` to show the pushed
commit, fetches, and runs `git merge --ff-only origin/BRANCH` in the primary checkout, only when:

- the primary checkout is on the development branch (`$POOLHOUSE_DEV_BRANCH`, else its own branch; never `main` or `master`);
- `git status --porcelain --untracked-files=all` is empty and no merge, rebase, cherry-pick, revert or bisect is under way;
- the primary is behind `origin/BRANCH` in a straight line.

Otherwise it prints one line saying why and changes nothing: it never stashes, checks out, resets or touches a changed tree.
It is idempotent. It holds `<git-common-dir>/primary-sync.lock` without waiting; a run that finds the lock held leaves
`primary-sync.again` and the holder goes round again (at most five rounds). Output of the detached run is
`<git-common-dir>/primary-sync.log`. It is the only code that moves the primary checkout for an agent, and the one thing
it runs besides that fast-forward is the runtime refresh (`scripts/hooks/runtime-refresh`, docs/install.md, "Triggers"), started
after each sync that waited for a pushed commit (`--sha`) to reach `origin`.

## The CI run

The whole suite runs on GitHub, in the `ci` workflow, for pull requests into `main`, pushes of `main`, the nightly
schedule and manual runs. It is not a condition of development:

| Event | Jobs |
| --- | --- |
| Pull request into development | `gates`, `gate-node`, `privacy`, `licenses` (required by the branch's rule, with `lead-review`; `gate-node` once the rule is applied again), `windows` and `affected` (informational); `shards` and `test` report as skipped |
| Push of development (a merged pull request) | `gates`, `gate-node`, `privacy`, `licenses`; a change of only `**.md` and `docs/**` starts none |
| Pull request into `main`, push of `main` | the whole suite |

The `redteam`, `pool-check` and `release-dry-run` workflows run on pull requests into `main` and their schedules.
`affected` runs the tests the pull request's changes reach on macOS (`scripts/hooks/affected_push.py`). No rule requires
it. An agent never runs the whole suite locally; a person's terminal may.

When explicitly run, `scripts/hooks/pushed` starts `scripts/ci_watch.py SHA` detached for the proposed development commit, on the
person's machine only (`lan.on_the_persons_machine`), when `gh` is installed. The watcher asks `gh run list --commit SHA
--workflow ci` for the push's run (up to three minutes), waits for it with `gh run watch` (at most 130 minutes, longer than the
longest job timeout in `ci.yml`) and reads the result:

- Green posts nothing.
- Red posts one `task` message to the session that pushed (`$POOLHOUSE_WORKSPACE_AGENT` of the pushing process) naming the
  commit, the failing job and the first three failing test names from the end of `gh run view --log-failed`. The failure is work
  for that session or the lead in the same turn. A red run that follows two other red pushes of the branch is also announced as
  `blocked`, once; a green run ends the streak and a cancelled or skipped run counts for nothing.
- A run still going 25 minutes after it was created posts one `task` message to the pusher naming each job not finished with its
  state and age; at 35 minutes it posts another and announces `blocked`. Each is posted once per commit and mark. A shard of
  `ci.yml` ends itself after 30 minutes, so a hung shard cannot hold the branch's run queue longer.
- `scripts/status` prints `ok` or `STUCK: ...` first, then the local test broker, the running jobs of kind test and the development
  branch's GitHub runs with per-job states. It flags a GitHub run past 25 minutes, a local run past its estimate by 5 minutes (a
  run with no estimate or one under 15 minutes: past 20 minutes in total) and a queued run older than 5 minutes with nothing
  running. GitHub CI is a signal, never a gate: while githubstatus.com lists an open Actions incident, `scripts/status` reports
  `ok (github degraded: ...)` and `ci_watch` posts no `blocked` announcement. The lead's attention hook adds the line when it is not `ok` (cached 5 minutes, ended after 3 seconds).
- A missing `gh`, no login, Actions off, a push that starts no run (documentation only) or a run still going after the limit
  is one plain line in `<git-common-dir>/ci-watch/SHA.log` and exit 0; the push is never refused. A missing `gh` is also said
  once at the push. If the board does not take a red message the watcher exits 1 and the next call for that commit posts it.
- A second call for the same commit waits for the first, then prints its recorded result (`<git-common-dir>/ci-watch/SHA.json`)
  and posts nothing.

## Validation scope

The ref guard does not certify commit contents or test results. Authors validate the behavior they change with
focused checks, inspect CI, and complete the actual native proofs required by the implementation plan. An optional
affected-test selection may miss computed subprocess paths or runtime-only inputs; broader CI supplements it.
Development publication does not wait for a designated App holder or another device.
