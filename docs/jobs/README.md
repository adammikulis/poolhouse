# Session cards

A card is one session of one row of [HANDOFF.md](../../HANDOFF.md), written for the local model (Qwen4-35B-A3B, served as UD-Q6_K_XL with its whole 1,048,576-token window, multi-token head two ahead and q8_0 KV
cache, by `poolhouse.cards_keep.JOB_SERVE`; run by `poolhouse job`). A card is also called a job. Its `check` machine-checks every explicit rule of its
`prompt` (rule tests in tests/test_rules_of_jobs.py that pass on the tree as it is, and the tests the model writes first for the outcome): a model's
own tests passing is not enough.
HANDOFF.md stays the only backlog: a card has no priority and no state of its own. Its place is its row's (tier, row, `step`), and the change that
lands it deletes it. Where each run stands is kept under Poolhouse's state, and the app shows it under Agent jobs. How one queue feeds every member
of the pool, with one claim for each card: [design-pool-jobs.md](../design-pool-jobs.md).

## A card file, `docs/jobs/ID.toml`

A card file is a job file, in the one format every job written in a repository shares (`poolhouse.jobfile`): `kind`, `title` and `check`
come first, and the kind says the rest. A card is a job of kind `agent`.

| Field | Holds |
|---|---|
| `kind` | `agent`, the only kind this runner works |
| `title`, `prompt` | What is to be done |
| `row` | The first words of its HANDOFF.md row |
| `read` | Files to read, or `path:first-last` lines of one |
| `write` | Files it may change. Work that changes anything else, beside the edits that land the card, is sent back |
| `check` | The acceptance check: `scripts/test all SELECTORS` or `test [!] -e PATH`, joined by `&&`. The agent runs it in its worktree and the runner again on the commit, with no sandbox |
| `creates` | Files and test selectors the work itself makes |
| `step`, `after` | Order within the row, and cards that must land first |
| `closes` | Landing it finishes the row |
| `memory` | Whether its agent has the project's memory (default true); set false to compare runs |

## Size

The budget is worked out from the tree each time: 30,000 tokens for the harness and its tools, what the card reads (3.5 characters a token, times
1.5 for rereads; a changed file not listed under `read` counts whole), 2,000 a changed file, 20,000 for the check's output and 20,000 for the model's
own work. The most follows the window the job model is served in (the live server's slot, else the 1,048,576 tokens the runner asks for): half of
the point where the harness compacts it, which is all but 15 % of the window (445,644 tokens of 1,048,576). No size of a finished run sends it
back: a context that reached the window was compacted by the harness and the run went on, so the check decides. The ledger keeps the run's `peak`
and the `window` it was given.

## What is not a card

Security work (attack passes, access and trust rules, keys, guard code, confinement, runtime verification), checks and rules, the test runner and
its configuration, the code that judges a card, pull request work (review, accept, merge, branches other than the agent's own), anything that needs
a phone or a Windows computer, work that lives on an unmerged branch, and rows that still need a decision. Those are the lead's. `cards check`
refuses a card that changes one of those files (`poolhouse.cards.GUARD_CODE`, any `conftest.py`); the rest is the lead's judgement. A check may
name any test: a card's runs are under no sandbox (the owner: "ugh omg get rid of the effing sandbox").

## Working them

```
poolhouse job cards check                      # every card against the tree
poolhouse job cards list                       # state, budget, what waits for a lead
poolhouse job cards release --why TEXT         # records the cards as they stand and lets the runner work them
poolhouse job cards release --why TEXT --tier 5    # also work a paused tier
poolhouse job cards run --detach               # one card at a time; needs no session once started
poolhouse job result NAME                      # the report, and every fact it proposed with their digest
poolhouse job grade NAME correct --critique TEXT --check "RUN => SAW" [--facts DIGEST|drop] --land
poolhouse job cards land ID [--once]           # after an accepting grade: push, pull request, your review, checks, merge
poolhouse job cards answer ID --why TEXT       # answer a running agent's question
poolhouse job cards wait                       # optional: returns when a card needs a lead
poolhouse job cards split ID | retry ID | hold --why TEXT
```

The runner is held until a lead releases it, and again when `docs/jobs/hold.txt` states a new reason. A release records each job as it stands. A
job added or changed since runs once its file, as it stands, is on the development branch on origin: it got there by a pull request a lead reviewed.
Any other change is `unreleased` and waits for the next release. The runner works on any computer, and nothing of a job's run or its check is sandboxed or fenced.

Nothing in it waits for a session to stay open. The runner registers a main session of its own on the board (harness `cards-runner`) and starts each
agent as that session's subagent, so a run goes on after the lead that released it has ended. An agent's question waits in that session's inbox;
any lead answers it with `cards answer`, and unanswered, the agent goes on or reports when its wait is over. The runner tells each live main session
once, as a `task` message, what waits for a lead (work to judge, a question, a landing that failed) and when two jobs or fewer are left to run; a
lead that comes later is told what still waits. The device's Poolhouse host (`poolhouse`, `poolhouse-traind`) starts a runner again within a minute
when a release wants one and none runs: after an update of the host, a runner that ended, and after a reboot where the host starts at login (the
`pool-daemon` autostart role).

It starts a job only when the model is already served with room for it and nothing else holds, claims, asks or waits for it or the device: at once,
with no wait after its own jobs. After someone else was seen with the model it leaves it to them until it has been unused for a minute
(`cards run --idle-minutes N`), whether the runner, `cards wait` or a grade saw them, and after the runner is started again. When no server at all is
up and nobody else was seen, it asks the broker at once for the job model, in the owner's shape (`cards_keep.JOB_SERVE`, or one plain sentence saying the job model is not installed), under a lease of its own: one compute job
through the broker, which admits it against the device's memory. It gives that lease back as soon as any other ask is queued (the job model in
another shape too), anyone claims or waits for the device, or no job is ready; an ask of its own still queued is withdrawn. Nobody shares its hold: a
`poolhouse-serve up` of the same shape takes a hold of its own on that server, on its own terms, which stays up when the runner gives its lease back.
A job's agent takes a server already up and never starts one, and
the runner stops it when someone else comes for the model: a process outside the agent's own that holds a server, claims the device, waits for
either or asks the job's server through Poolhouse, which the stopped run's result names. Poolhouse's own canary check counts as nobody's use. The
server's count of waiting requests names nobody, so it stops no agent; a program that asks the server directly, with no lease, is served between
the agent's requests. Where no model broker answers, as after one was replaced, the runner starts one. Between jobs, when the code it would run
has changed (`poolhouse runtime ensure` selected another runtime, or its source checkout moved), it runs again on the new code under the same process
id; a running job is never broken off for that.

The runner starts each agent from the project's own folder and names none, which is the default reach: it asks for no widening, so `--detach`
works from an agent's session, although the node places the detached process in no session. What admits the start is what admits an attached one: the
release.

When a run ends, whoever looks first (the runner, `cards wait` or the grade) settles it: the commit has to change only the files the job writes or
creates and the edits that land it, and the runner runs the job's check again, itself, on a checkout of that commit, as the agent's shell
runs a command, ending what the check left running and no other process. Nothing the
agent's record says of a check counts. Anything else is sent back, and no grade accepts it. Finished work waits on the agent's own branch for a
lead: the releasing one or any live main session, grading from its own session. A run that was stopped, failed or killed keeps what it changed
on its branch too. The runner's own session grades, reviews and lands nothing. A lead's
grade below `correct` rejects the work, accepted work too, and the next run is given the reasons. An accept stays the lead's that gave it, which is the
one that lands it; once that session has ended, another lead's checked `correct` takes it over.

`cards land ID`, or `--land` on the accepting lead's checked `correct` grade, does everything after the judgement (`poolhouse.cards_land`): it checks
that the agent's branch is still at the commit graded, pushes it, opens its pull request into the development branch with `Author-agent:
<agent>`, and records the lead's accept of that exact commit with `scripts/lead-review`, whose note is the grade's critique and checks. It then
waits up to 45 minutes; whenever it stops, the runner carries on: once every required check passes it runs `gh pr merge N --merge
--match-head-commit SHA`, brings the primary checkout up to the merge with `scripts/primary_sync.py`, and when the project is the one the runtime is
built from, starts `poolhouse runtime ensure --background`; the runner then runs again on the new code. A failed check, a head that moved, a base
that is no longer the development branch or a closed pull request lands nothing and waits on the job for a lead, who is told.

A landing is withdrawn by a lead's lower grade or `cards retry`: nothing here merges that pull request then, and the command says to close it.

A job's run is never started over from the base once it has changed something. Whatever ended it (a failed check, a stop, a grade, a retry, the
runner giving the model up to someone else, a restart of the computer), what it changed is committed on its branch `agent/NAME` and pushed to origin,
and its worktree is kept until the work has landed. The job's next run (a retry, a lower grade, the runner's re-pick) is started with
`start --continue NAME`: on that branch and in that worktree, told what the run before changed, what its last test run said and why it ended.
`cards hold`, or a new reason in `docs/jobs/hold.txt`, stops every landing until the next release. A grade given once the pull request has merged is
recorded and withdraws nothing.

## What still needs a lead

| Step | Why it is a lead's |
|---|---|
| Writing and splitting cards, `cards check` | Choosing the work and its bounds is judgement of the backlog; the runner only tells a lead the queue is low |
| The first `cards release`, `--tier`, `hold` | Authority over what may run and land: a release records the cards; later ones run when they land by a reviewed pull request |
| Reading the branch and grading it (`grade`) | The judgement of the work; a model never grades its own, and no unattended process grades |
| The review of the exact commit (`cards land` runs `scripts/lead-review` as the lead) | An accept must come from an agent independent of the author |
| Answering an agent's question (`cards answer`) | Only a lead knows; unanswered, the agent goes on or reports when its wait is over |
| A landing that failed (a red check, a moved head) | Correcting it is new work, or `cards retry` |

Everything else runs with every session closed: the runner and its agents, the rechecks, the model server through the broker, the merge of
judged work once its checks pass, the primary checkout, the runtime build, the runner's own update and its start after a reboot, and the notices.

An agent's first message carries the job, how to reach its lead and the project's rules, quoted from `AGENTS.md` and `docs/agent-policy.md`.
With memory it also carries what the project remembers about the files. Facts it proposes are saved only when the lead's checked grade accepts the
work and names the digest of the facts it was shown (`--facts DIGEST`; `--facts drop` saves none).
