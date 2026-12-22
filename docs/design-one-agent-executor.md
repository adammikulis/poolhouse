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
3. **Slot admission is the node's lease table, not the serve broker.** Its `model_slot` is exclusive (one holder per device and model, whatever
   `parallel` says), while the ticket queue runs N agents on a server with N slots. The node needs a counted `model_slot`.
4. **`job_integration` lands without a pull request.** `integrate_completed` fast-forwards an accepted job into the primary checkout's
   development branch. `backlog_land` (pull request, lead review, required checks) is the only landing to keep.
5. **The node's review is weaker than grading.** `job_review` refuses only the worker. `agent_job_grade.self_grade` also refuses every session
   the run started.
6. **Three to five thousand lines cannot go.** `agent_job*.py` is 5,256 lines in 20 files and `workspace/job_*.py` 1,543 in 15. The job stack's
   features move; they are not duplicated. About 950 net source lines go.
7. **Schedules and the backlog already start jobs of kind `agent`.** `schedule/execute` does it through the command and parses what it prints.
8. **A backlog job can run twice** (read from the code, not run). `backlog_run.post_job` posts it with no assignee, and `job_scheduler._ready` takes an unassigned job, so a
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
- Work another device sends, and issue text, run boxed. Issue text is outside content driving an unattended agent.
- The agent's environment carries no key or login, the model key stays with the runner, and records are redacted.
- A branch push is never forced, goes to the run's own branch, and uses the origin read before the run started.
- `backlog.GUARD_CODE` names `src/poolhouse/agent_job`. The same pull request that moves the executor adds `workspace/job_` and
  `workspace/local`, so no backlog job edits the code that runs and judges it. `runtime.ISOLATED_MODULES` follows any moved module.
- A registered worker runs only an allocation made for its exact configuration, and only the job's maker or the worker's parent manages it
  (`job_authority`).

## Pull requests, in order

| # | Change | Net source lines |
|---|---|---|
| 1 | Node: counted `model_slot`; `job_review` refuses the worker's descendants; a job says whether another device posted it | +80 |
| 2 | Every run takes the slot lease; delete the tickets | -80 |
| 3 | The one run function in `job_worker`; board jobs run the passes, boxed by origin; `require_capable` moves to the boxed turn; `UNATTENDED` and `GUARD_CODE`; the backlog post names its assignee. It keeps `_proposal` for 4 | -100 |
| 4 | One landing through `backlog_land`; delete `job_integration`, `integration_staging` and `_proposal` | -400 |
| 5 | Board jobs on `agent_job_tree` branches; delete the three worktree and source modules | -300 |
| 6 | One command set, one app view, the schedule's in-process submit | -150 |

Each passes its affected tests. After 3 and after 6, run live on macOS: a `job start`, a backlog job, a job a schedule starts and a board job, and
on native Windows a `job start`.

## Attack pass
