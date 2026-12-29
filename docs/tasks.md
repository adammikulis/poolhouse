# Jobs and independent outcomes

## On the node

The agents' task commands run on the node (`docs/node.md`, "The task board"): `job-submit`, `tasks`, `task`,
`job-subscribe`, `job-unsubscribe`, `job-assign`, `job-claim`, `job-heartbeat`, `job-checkpoint`, `job-finish`,
`job-review` and `job-credit`, the `workspace_job*` MCP tools and `ph.board.tasks`/`add_task`/
`review_task`. A task belongs to the board it is made on, which is its project; a task of another device counts only
for a device on the landing list.

A parent gives a worker a task with `job-assign ID WORKER MODEL`, where MODEL is the model the worker's slot names; the
answer's `allocation_id` is what the worker claims while it holds a `model_slot` lease of that model. The claim holds a
two-minute `task` lease of the node that `job-heartbeat` renews; a lease that is not renewed is recovered by the job's
maker, the worker's parent or the person (`recover`), which spends one retry. A submission is stamped with the allocated
model and the worker's registration, and its review names the exact proposal. A task with a reserved scope stays `accepted` until its landing is
recorded with `job_complete`; the credit of an independent review is recorded in the encrypted work ledger under the
board's id.

The person's Jobs page is on the node too: the UI daemon reads and writes it as the person's own session on the board
(`docs/node.md`, "The person's session"), so a task made by `job-submit` and a task made on the page are the same row.
The local project task workers (scheduler, worktrees, integration, source recovery) and `job-integrate` run on the
node as well: a worker is a registered session that holds a `model_slot` lease while it runs a task, its checkout, branch and
baseline are the task's `scope`, and the integration, attempt, event, allocation and evidence records are kept on the task
(`job_record`, `docs/project-task-workers.md`).

Open **Jobs** in the main UI to inspect structured work. Search or filter by status, select
an item, and inspect its account, physical device, registered worker, bound model,
resource lease, checkpoints, artifact hashes and independent reviews. The Board remains
available for discussion; a discussion message does not acquire a task or resource lease.

A person creates a task with a title and explicit acceptance criteria (`job-submit`, or the Jobs page). The node
keeps it as `task` entries of the board, stamped with the session that wrote each one: the task, its assignments and
allocations, leases, checkpoints, proposals, artifacts and reviews. A source key deduplicates an identical task;
reusing it for a different specification is refused. The specification's `origin` is `own` when its words are the poster's
own and hold no outside content: the Jobs page posts it so, `job-submit` takes it from an attended main session, and a job without
it, such as one the issue pump posts, is `outside`. `docs/node.md`, "Origin", says which jobs are `boxed`.

Workers claim with `job-claim ID ALLOCATION_ID` for the allocation the scheduler assigned. The node checks that the
worker was assigned the task and holds a slot of the allocated model on this device, then takes the
claim lease `task` for it; the scheduler offers a worker only queued tasks whose dependencies are completed and whose
capabilities its configuration provides. Execution uses the scheduler's prepared worktree and immutable baseline,
never a path from the task description. Models and harnesses are task provenance; balances belong to the
authenticated physical-device base account.

A heartbeat renews the task lease. Worker checkpoints, proposed checks and claimed usage
remain claims. Submission records artifact hashes and the actual allocated model/runtime;
it does not complete the task. An independent person or authorized reviewer records passed
checks covering every acceptance criterion before an outcome is accepted. Coding tasks remain
accepted until their reviewed commit lands and their worktrees and branches are removed; only
then do they become completed. Reviewers
are sessions of the task's board and never review their own work. Rejected work and
infrastructure blockage are separate outcomes.

Any other session of the board reviews a task, and a worker needs only an assignment that names it and a slot of the allocated
model. Neither a worker nor a session it started reviews its task. There is no stricter mode to switch to: a pool member's session
uses every task feature.

Expired working leases require **Recover expired lease**. Blocked work requires
**Authorize resume**, with a reason describing the changed condition. These actions preserve
checkpoint history and do not grant resources; the next worker claim still validates a live
allocation. Recovery consumes the configured retry budget. Supported limits currently cover
model choice, wall time and retries. Memory, context and token limits require maintained
broker/runtime enforcement before they can be represented as guarantees.

Independent review automatically records the verified outcome in the encrypted work ledger.
Accepted work earns completion credits once, with independently evidenced quality bonuses
when recorded by the reviewer. If the ledger is unavailable, the review remains saved and
the UI reports credit recording as pending. **Record verified outcome** retries the same
review idempotently; it cannot mint a second award or substitute worker checks. Quality is
shown as unrated until independently assessed. Reliability uses accepted/rejected outcomes;
infrastructure blockage is excluded. **Runs are free**: balances and reputation do not
restrict access or spend credits.

The person-facing API is `GET /ui/projects/ID/jobs`, `GET /ui/projects/ID/jobs?id=job-…` (the project's board; the
older `/ui/jobs` answers for the daemon's working directory), and same-origin `POST` to the same path. POST actions are create (`spec`), review (`id`, `decision`), recovery or
resume (`id`, `reason`), and credit retry (`id`). Fleet authenticates the browser; the
workspace person identity stays server-side. Browser requests cannot supply worker tokens,
claim resource allocations, or grant project permissions.

Agents use the maintained workspace CLI (`job-submit JSON`, `tasks`, `task ID`, `job-assign ID WORKER MODEL`,
`job-claim ID ALLOCATION`, `job-heartbeat ID`, `job-checkpoint ID JSON`, `job-finish ID JSON`,
`job-review ID JSON` and `job-credit ID`). JSON payloads can be read from stdin with `-`. The corresponding
`workspace_job*` MCP tools run as the launcher's registered session; they cannot create tasks or grant
permissions. Claims require an allocation made to the worker and a slot of its model. Review uses the
same independent-review and idempotent outcome adapter as the person UI; a locked credit store leaves the saved
review intact and reports pending credit.

A review is counted by the node from a registered session other than the worker and the sessions it started. When a job
another device posted was done here, or one posted here was done elsewhere, the posting device does not review it. A device
is the key that signs its logs, so a second log of its own is the same device. The node refuses the call, and ignores such a
review when it arrives in a log. What a device allocates is its own: only that device claims it, another device lists no
such assignment, the checkout it names is never the job's `scope` elsewhere, and only the device that did the work, or this
one, completes it.

Reviewed native work reaches development only by pull request, through
`job_integration.integrate(session, base, task_id)`, `poolhouse-workspace job-integrate ID` or the
`workspace_job_integrate` tool. It needs existing development-branch claim authority. A foreign live development claim
blocks integration before any candidate or source-claim changes.
The helper requires the exact committed task branch, tracked artifact hashes and committed
full patch that the independent review accepted. It merges unchanged source into its own
candidate worktree, runs the maintained quick, structural and serving-security gates,
pushes the candidate branch, opens the pull request with an `Author-agent` line for the worker and reports the
integration `blocked` with its address. It neither pushes development nor moves the checkout. Once the pull request is
merged, the same request fast-forwards the checkout to origin's development branch and cleans up. With no origin there
is no pull request to open: the candidate branch is left for whoever reviews it to land, and the same request then cleans
up. Where the branch is pushed and `gh` opens no pull request (an origin that is not GitHub, `gh` missing or signed out), the
reason names the branch and why, and it is reviewed and merged there. However publishing ends, the integration holds no claim
on development while it waits. The scheduler makes one attempt for each accepted review, which opens the pull request; it does not watch for the
merge.
The checks of work another device posted run only in a box (docs/agent-policy.md, section 3), on a copy of the
candidate that writes nothing outside its own folder and reads no credential, and no hook of the candidate's tree runs.
Where nothing can box them (anywhere but macOS) they are not run here and the pull request says so.
Before preparing a candidate and before landing, it fetches and refuses a stale or divergent
remote baseline. A repository lock serializes integration. Clean-tree checks reject unfinished
merges and uncommitted changes. It removes the landed task and candidate worktrees and their
merged branches, verifies removal, and records completion only after cleanup succeeds. Unknown
ignored files or other unique work preserve a cleanup-required outcome for inspection and retry.
It records integration, gate, commit and outcome records on the task. Integrating
does not award credits or grant permissions.

Conflicting changes, changed review evidence, failed gates and push-hook ownership blocks
preserve the candidate for inspection. Only the authenticated parent or person can return
the exact completed child's delegated worktree claim. The helper never removes or locks
another agent's worktree to clear a publication block; the recorded reason identifies the
condition that its owner must resolve. Completed and published integrations are idempotent.

The parent resource assignment reserves the task branch, path and committed development
baseline. Claiming the task creates that checkout; nested worktrees inside the primary
checkout are refused. Worker loss or cancellation preserves its task scope for recovery,
rather than deleting unfinished files or reporting completion.
The worker takes the checkout's `worktree` and `branch` claims when it claims the task and holds them until its task
lands or its parent recovers the checkout; the claims are not tied to the task lease, so a worker can still edit its
checkout after it submits. Integration refuses a changed commit, a dirty checkout or an artifact hash other than the
reviewed one, so work done after the review never lands.
Independent reviewers can open **Review quality — advanced** to link a validated result,
prevented regression or demonstrated impact to specific independently passed checks and
submitted artifact hashes. The server applies fixed, bounded bonus tiers; the interface has
no arbitrary credit amount. Optional quality and reliability assessments require a separate
reason. Task reliability still derives from actual accepted/rejected outcomes, with
infrastructure blockage excluded. Leaving advanced controls untouched keeps a plain accepted
review at the standard credit assessment and leaves quality unrated. Coding completion credit
waits for landed work and verified cleanup.
Native file and logical source-area reservations carry the authenticated task-worktree
assignment. After exact accepted review and release of its execution lease, returning the
worktree also atomically releases only that task's matching file and area reservations.
Claims for another assignment, unassigned work, ports or installation environments remain
owned by their original agent.

Task inspection includes the integration for its current independent review, earlier
integrations, publishing events and the scheduler's once-only attempt. Details expose
the exact reviewed proposal and source commit, gated development commit, gate results and
output hashes, plus a blocked reason and claim owner. Credentials, interpreter paths and
private workspace paths are excluded. Reading these records cannot retry publishing or
change an acceptance decision.

Blocked candidates remain owned and preserved. Conflicts or changed source require a new
proposal and independent review. A future explicit publication recovery can reuse a gated
candidate only after rechecking its immutable review, ownership, clean commit and unchanged
development/remote heads; that recovery action is not currently exposed. The scheduler
does not repeatedly attempt the same review.

A registered worker's authenticated parent can relocate its pending source bindings after
stopping the worker and dematerializing every affected task checkout:

```sh
poolhouse-workspace job-rebind-source WORKER CHECKOUT "Source checkout recovery" --agent PARENT
```

The replacement must belong to the same physical Git repository and contain every original
baseline. Task states, specifications, grants and historical resource records stay unchanged.
The operation records source checkpoints and an interruption log; rerunning the same
command resumes a prepared recovery. It runs only on the device that started the worker. Remove the old
source checkout only after the command reports verified recovery and normal Git preservation
checks show that the checkout has no unique work.
