# One agent executor

Two stacks run a local coding agent:

- **Job stack**: `poolhouse job start`, the backlog runner and schedules. `agent_jobs` stores a job of kind `agent`, `agent_job_run` runs it,
  `agent_job_passes` drives OpenCode in the folder with no sandbox, and `harnesshook --agent-job` applies the blocks.
- **Board stack**: jobs posted to a board. `localcoding` runs `job_worker`, `job_runtime` claims and reports, and `job_coding` runs one turn of
  Pi or Claude Code through `coding.launch_coding_agent(sandbox=True)`.

The design: `job_worker` is the one runner process, and it has one function that runs a job of kind `agent` (the body of `agent_job_run.run`).
A job a lead, the backlog runner or a schedule starts gets a worker for that job. A registered worker of a board runs each job
`job_scheduler` allocates to it through the same function, inside `job_runtime.execute` (claim, heartbeat, finish, block). `job_coding` holds the
passes. Of the job stack's three starters only the backlog runner posts to a board, so a `job start` run claims nothing. The record stays in
the local job store: `agent_job_record` is in the `core` layer because the fleet routes and `backlog_ledger` read it, and `workspace` is above them.

## Where the collapse plan differs from the code

1. **`launch_coding_agent` cannot be the launch path.** No Poolhouse hook judges a run in place ([harnesses.md](harnesses.md)), so agents
   lose their blocks. A sandboxed run contradicts [agent-policy.md](agent-policy.md), section 3 ("No sandbox around a local-model agent or job"),
   and is refused on native Windows. The launch path is the job stack's pass runner; `launch_coding_agent` serves chat turns and boxed jobs.
2. **Harnesses differ.** The board stack runs `pi` or `claude` (`localstart` also accepts `codex`, which `job_worker` then refuses). The job
   stack runs OpenCode only.
3. **Slot admission is the node's lease table, not the serve broker.** The node's `model_slot` is counted against the served
   server ([node.md](node.md), "Model slots"); the ticket queue beside it goes.
4. **`job_integration` is a second landing.** `integrate_completed` opens a pull request for an accepted job and finishes once it is
   merged. `backlog_land` (pull request, lead review, required checks) is the only landing to keep.
5. **Three to five thousand lines cannot go.** `agent_job*.py` is 5,256 lines in 20 files and `workspace/job_*.py` 1,543 in 15. The job stack's
   features move; they are not duplicated. About 950 net source lines go.
6. **Schedules and the backlog already start jobs of kind `agent`.** `schedule/execute` does it through the command and parses what it prints.
7. **A backlog job can run twice** (read from the code, not run). `backlog_run.post_job` posts it with no assignee, and `job_scheduler._ready` takes an unassigned job, so a
   registered worker of that board matches the job the runner is running. The post names the runner's session as assignee.

## Features and their new homes

| Feature | Today | New home |
|---|---|---|
| Tiers | `--permissions`, `default_tier`, hook `--tier` | a field of the job; a board job is `guarded` when its role acts, else `read-only` |
| Self-check review | `agent_job_review`, `_candidate`, `_refusals` | passes of `job_coding`; `partial`, `unapplied` and `rejected` stay run reasons |
| Resume a broken-off pass | `agent_job_resume` | same passes |
| Continue an ended run | `--continue`; board `job_ready` | both continue the branch; recovering an expired lease spends a retry (default 3) |
| Steering, questions, handover | `agent_job_steer`, `lead_bridge`, `lead_mcp`, `agent_job_lead` | every run; a board job's lead is the session that made it |
| Grading | `agent_job_grade`, `job grade` | unchanged record; a board job also needs `job review`, which names each acceptance criterion |
| Work on branches | `agent_job_tree`, `keeping` | every editing run; `job_scope` records that branch so landing completes the job |
| Backlog | `backlog_run`, `backlog_ledger`, `backlog_land` | starts runs through the one submit function; `backlog_land` takes any job, not only a job file |
| Schedule | `schedule/execute.agent_job` | the submit function in process; `who.agent_job_gates` unchanged |
| Queue tickets | `agent_job_queue` | a `model_slot` lease with `wait=True`: its place is the queue position, and it ends with its process |
| Model-slot admission | `localslot`, registered workers only | every run; `backlog_run` reads `lease_list` |
| Memory, notices, record, `follow`, `summary`, `warm` | `agent_job_memory`, `_notices`, `_recorder`, `_timeline` | unchanged |
| App | `/ui/agent-jobs` and `/ui/jobs` | one route and view |
| Commands | 15 job verbs of `poolhouse-workspace` | `poolhouse job <verb>` |

## Deleted

`agent_job_queue`, `agent_job_run` (its body moves to `job_worker`), `job_caps` (only `runtime.ISOLATED_MODULES` names it in `src`),
`job_integration`, `integration_staging`, `job_worktrees`, `job_worktree_recovery`, `job_source_recovery`, `workspace/job_cli` (its verbs move
to `poolhouse job`), the verbs and tool of the other deleted modules, and their tests (about 1,500 lines). `job_coding`'s `TaskManager` turn
serves boxed jobs only.

## Behaviour that changes

- A board job this device posted runs the OpenCode passes with no sandbox under the blocks, so it runs on native Windows. It gains the
  self-check, resume, steering, `follow`, grading and a pushed branch. A worker's `--harness` does not choose what the passes run.
- A job another device posted, and a job pulled from a GitHub issue, stays one boxed turn. Native Windows blocks it with the reason. The
  sandboxed OpenCode launcher runs `opencode run MESSAGE` only and `coding_events` reads no OpenCode events, so pull request 3 either adds that
  reader or keeps the `pi` turn for boxed jobs alone. A boxed job has no self-check and no pass resume.
- An accepted board job becomes a pull request; nothing fast-forwards the primary checkout. With no GitHub origin the reviewed branch is left
  for the lead, and with no `scripts/lead-review` the pull request opens with no recorded review.
- A board job's branch holds no `.job.patch` or `.job-report.md`: the proposal hashes the report kept in the run's folder.
- A dirty primary checkout does not refuse a board job: the worktree starts from the commit.
- The rounds, tool-call and model-call caps do not apply to the passes: a run ends for want of progress. A stated `max_wall_s` stays. The issue
  pump sets no `max_wall_s` or `max_retries` (`issuepump` posts 1200 seconds and 0).

## Security properties that must survive

- Starting a run passes the `workspace.agents` gate. An unattended agent starts, queues and grades nothing (`require_attended`), and the
  runner's module stays in `isolation.ancestry.UNATTENDED`.
- No run grades or reviews itself, nor does a session it started. The node enforces it for `job_review`, not only Python.
- A backlog or memory grade comes from the lead's own live session, the backlog runner's session grades nothing, and only the accepting lead
  lands, on the exact graded commit, with required checks and never `--admin`.
- A steering message is headed by who sent it. Only the app's signed-in page on this computer gives the owner's label.
- `read-only` denies the shell and editing, the blocks apply in every tier, and a run whose hook does not load ends.
- Work another device sends, and issue text, run boxed. Issue text is outside content driving an unattended agent. The node answers
  `boxed` for every job ([node.md](node.md), "Origin"), and the run function boxes by it.
- The agent's environment carries no key or login, the model key stays with the runner, and records are redacted.
- A branch push is never forced, goes to the run's own branch, and uses the origin read before the run started.
- `backlog.GUARD_CODE` names `src/poolhouse/agent_job`. The same pull request that moves the executor adds `workspace/job_` and
  `workspace/local`, so no backlog job edits the code that runs and judges it. `runtime.ISOLATED_MODULES` follows any moved module.
- A registered worker runs only an allocation made for its exact configuration, and only the job's maker or the worker's parent manages it
  (`job_authority`).

## Pull requests, in order

| # | Change | Net source lines |
|---|---|---|
| 1 | Node: counted `model_slot`, held only while a job runs; the review rules in the fold; `origin` and `boxed`; a job's keepers alone resume it and choose its checkout | +180 |
| 2 | Every run takes the slot lease, queued in start order and ending with its process; delete the tickets | -80 |
| 3 | The one run function in `job_worker`; board jobs run the passes, boxed by origin; `require_capable` moves to the boxed turn; `UNATTENDED` and `GUARD_CODE`; the backlog post names its assignee. It keeps `_proposal` for 4 | -100 |
| 4 | One landing through `backlog_land`; delete `job_integration`, `integration_staging` and `_proposal` | -400 |
| 5 | Board jobs on `agent_job_tree` branches; delete the three worktree and source modules | -300 |
| 6 | One command set, one app view, the schedule's in-process submit | -150 |

Each passes its affected tests. After 3 and after 6, run live on macOS: a `job start`, a backlog job, a job a schedule starts and a board job, and
on native Windows a `job start`.

## Attack pass

Advice, by a session other than the author's (agent-abe5b9), from reading the code at 0.3dev `d1201dddd`; nothing was run.

### The claims checked

- **`integrate_completed` lands with no pull request: true.** `job_scheduler.integrate_completed` calls `job_integration.integrate` without
  `publish`, so `publish` runs `git merge --ff-only` in the primary checkout, then `finish` removes the source worktree and branch and completes
  the job. The pull-request branch needs `publish_requested`, which no caller in `src` passes. It pushes nothing, so it is not a direct push,
  but it violates "work lands on development by pull request": development takes unpushed commits with no pull request, `lead-review` or
  required check, and they ride in the next pull request cut from that checkout. Its triggers are `issuepump.step` and `job_scheduler.watch`.
- **A backlog job can run twice: true, and worse.** `post_job` names no assignee and no capability, and `_ready` takes such a job for any
  profile, including a read-only one. The runner never claims or completes the board job, so it stays `queued` after the backlog job has
  landed. Naming the runner's session as assignee stops another parent's worker (`_ready` and the node's `eligible`). `submit` refuses a
  changed specification under an old `source_key`, so jobs already posted need that handled.
- **Lead and self-grade: true.** The node's `review` refuses only `t.worker`; `self_grade` walks the graders' parents.
- **Boxing work from another device is policy**, not only this note's choice ([agent-policy.md](agent-policy.md), section 3: "Work another
  device sends stays boxed"). For issue text, [AGENTS.md](../AGENTS.md) keeps protections on unattended agents reading outside content; the box
  is how this note meets that.

### Findings, most severe first

1. **High, today: another device can get code into the primary checkout.** `_ready` takes an unassigned job whoever made it, and
   `authorize(parent_may=True)` needs only the worker's parent. The fold (`jobs/fold.rs`) applies a trusted device's `review` entry with no
   check of the sender's hand in the job (the `hand` and worker checks are in `calls.rs`, on the writing node only). So a compromised member can
   post a job, let a local worker do it, write its own accept with its own passing checks, and `integrate_completed` fast-forwards it, after
   running the candidate's tests unboxed (`integration_git.gates`). Do not wait for pull request 4: stop the fast-forward first. The fold also
   applies a foreign `assign`, `scope`, `ready` and `complete`; pull request 1's review rule must be in the fold, and `scope` must not be
   accepted from another device.
2. **High: submitting a board job becomes starting an unsandboxed agent.** `Jobs.submit` needs membership only: no `require_attended`, no
   `workspace.agents`. An unattended or injected agent on this computer posts an unassigned job and a registered worker runs it under the
   blocks, against "an unattended agent starts, queues and grades nothing". The allocation runs in the attended parent, so gating there does not
   judge the poster. Refuse submit, `ready` and `scope` from an unattended session in the node, or run unboxed only a job whose maker is the
   worker's parent or a session that passed the start gate.
3. **High: "another device posted it" cannot box issue text.** `issuepump` submits with the local parent's own session, so an issue job is local
   in origin. Its only mark is a `source_key` the poster chooses. Pull request 1 needs a node-held mark set by what the submitter is allowed to
   claim, and it must default to boxed: box unless the node can tell the job is this device's own and not outside content. The same holds for
   a local job quoting a foreign job, message or page.
4. **High: one record, branch and folder per worker, many jobs.** `agent_job_tree.made`, the grade record, `result.json`, the steering outbox
   and `follow` are keyed by the run's name. A worker runs many jobs: its second job continues `agent/<worker>` with the first job's unreviewed
   (perhaps boxed) commits, and `backlog_land.note` can use the first job's `correct` grade to land the second. Key all of them by job and
   allocation, never by worker.
5. **High: landing a board job is not defined enough to be safe.** `backlog_land` needs a ledger entry with `accepted_by`, a job file and a
   graded record. A board job has no `write` list or `check`, so `backlog_check` (one commit, only the job's paths, `GUARD_CODE`) never runs on
   it. State which local record lets it land (the lead's own grade of the exact commit, never a replicated board review or `job_scope`, which
   the worker itself may rewrite), apply `GUARD_CODE` to it, and make `advance` refuse to merge when no review was recorded ("opens with no
   recorded review" must never be followed by a merge).
6. **High: "the lead is the session that made it" gives the poster the orders.** The lead is the one session the brief says the agent takes
   orders from, and `_leads` lets it grade and land. For a job from another device or an issue, the lead must be the allocating parent; the
   poster's words stay data. (A foreign steering message is safe today: its sender is `name@dN`, so it cannot match the lead's name.)
7. **High, the slot replacement: an idle worker would starve every run.** `job_worker.run` takes the `model_slot` when it starts and holds it
   while waiting for work, and `job_assign` requires a held slot lease. With one slot and every run taking the lease, one idle registered
   worker blocks every `job start`, backlog job and schedule for as long as it lives. Take the slot after allocation (which changes the node's
   `assign` and `grant_live`), or have the run function hold it only while it runs.
8. **Medium, the slot count.** `parallel` is what the caller asks, not a capacity: the node must read the slot count from the served server, or a
   caller raises it at will. The lease key is the exact model string while the tickets use `model_matches`, so two spellings of one model
   get two pools and over-admit. A queued lease is ordered by estimate and age (`sort_key`), not by start time, and lapses when not polled.
9. **Medium: a field of the job must not set the tier.** The table says the tier is "a field of the job". `limits` takes only `model`,
   `max_wall_s` and `max_retries` today; keep it so. The tier comes from the worker's role and the job's origin, never from the poster, who
   could otherwise ask for `yolo`.
10. **Medium: boxed work pushed automatically.** Pull request 5 puts board jobs on `agent_job_tree` branches, which are pushed to origin however
    the run ends, with the account's credentials. Say that a boxed job's branch is not pushed until a lead has graded it.
11. **Medium: `GUARD_CODE` misses what the design relies on.** `src/poolhouse/agent_job` and the two added `workspace/` prefixes do not cover
    `harnesshook.py` (the blocks), `opencode.py` (the plugin that asks the hook), `lead_bridge.py` (the owner label), `job_cli.py` (the start
    gate) or `app/poolhouse-node/` (review, claim and lease rules).
12. **Low.** `agent_jobs.steer` has no `require_attended`, so an unattended agent can send a running agent text (labelled as data). The node lets
    more than "the job's maker or the worker's parent" change a job: the worker, assignees, reviewers and the verifier too (`hand`), so a worker
    can resume, rescope or complete its own job.

### What the node meets

- **1.** The fold holds every `review` entry to the reviewer and verdict rules, applies no `scope` of another device and lists no
  `assign` of one. `job_integration` moves no branch before a pull request is merged.
- **2**, in the second form the finding allows. A run is unboxed only for a job the person or a main session posted as its own words,
  run by a worker that poster started; `ready` and the choice of a checkout are the keepers'. The command refuses `own` to an unattended
  process (`require_attended`). The node does not read whether its caller runs below an unattended runner, so a process that holds a
  main session's token and calls the node itself posts `own`, and an unattended agent queues jobs that run boxed.
- **3.** `origin` is the node's and is `outside` unless claimed; the issue pump and the backlog runner post `outside`. Foreign text a
  main session quotes into a job it posts as `own` is not detected: the node reads no words.
- **7.** An allocation names a model, and the worker holds its slot only while it runs a job.
- **8.** The slot count is read from the broker's record of the served server, and every spelling of a model shares it. The queue
  order and the lapse of an unpolled lease matter once every run queues on the lease, so they are part of pull request 2.
- **12.** A worker resumes no job and chooses no checkout: `ready` and the scope's paths, branch and baseline are the keepers'. It
  completes an accepted job, which `job_integration` needs of a worker that integrates its own work, so completion moves to the
  lead's landing in pull request 4. `agent_jobs.steer` takes `require_attended` in pull request 3.

Pull request 3 is the first to read `boxed`. 4, 5, 6, 9, 10 and 11 are conditions of pull requests 3 to 5.

### Order

2 to 6 are conditions of pull request 3, and 7 and 8 of pull requests 1 and 2.
