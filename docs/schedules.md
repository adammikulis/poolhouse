# Jobs with a schedule

A job with a schedule is one or more of Poolhouse's own commands run later on this computer, once it is free: once, or again and
again (`--every`). It has a start time and a latest start, it outlives the terminal and the agent session that made it, and what
it came to is kept and told to whoever scheduled it.

```
poolhouse schedule add FILE --at "2026-11-28 23:07" --window 2h [--every 24h] [--name N] [--code DIR] [--python PATH] [--max-hours N] [--dry-run]
poolhouse schedule list
poolhouse schedule show ID [--json]
poolhouse schedule cancel ID
```

`--at` takes `2026-11-28 23:07`, `23:07` (the next one), `+30m` or `now`, in local time. `--window` (default `1h`) is how long
after `--at` the job may still start. `--dry-run` checks every step, prints what would run and schedules nothing. The app shows
the same jobs under Work, Scheduled, with a button that cancels one, to a window signed in with a credential (the app, or
`poolhouse open`), in a pool nobody founded too.

`add` returns only once the job's own process holds it, and prints that process. When no process takes the job within 90
seconds, `add` fails with the process's last words and the job ends `failed`, so nothing starts it later. `add` is refused
while the selected runtime has no jobs with a schedule (`poolhouse runtime ensure` deploys one that has). For a job that waits for the device,
`add` and `--dry-run` name what holds it at that moment, such as a held server, as `blocking now:` lines; the job is still scheduled, and
runs only if that is gone by its latest start. `show ID --json` says `"held": true` and the `holder` (pid and interpreter)
while a process holds the job.

## A job that repeats

`--every 15m` or `--every 24h` (at least `1m`) makes the job due at `--at` and each such span after it, until it is cancelled.

- A run may start until `--window` after its time; the window is the whole span unless given, and no longer than it.
- Each run ends `done` or `failed` and is kept in the job's `runs` (the last 20 are shown); the job is then `waiting` again. A
  failed run does not stop the next. `cancel` ends the job.
- One run at a time. Times that pass during a long run, or while the computer sleeps or is off, are not made up one by one: the
  sleep or the shutdown is one `failed` run whose reason begins `missed:`, and the newest time still inside its window runs at once.
- A run cut off by a restart is `failed` and is not run again; the next time runs.
- Whoever scheduled it is told when the outcome changes (the first run that fails, the first that passes again) and when it is
  cancelled, not at every run.
- Its name and the folder it was added from are its identity: adding a job with `--every` cancels the older repeating jobs of
  that name from that folder once the new one is held (a run in progress is stopped), and `--dry-run` names them. Adding it
  again is how it is changed; `list --json` shows what is there.
- A new code copy and interpreter are taken only when it is added again (below). The span is a length of time, so a `24h` job
  moves by an hour against the clock when daylight saving changes.
- While it waits it keeps nothing awake. Its log keeps the newer half once past 8 MiB.

## The job file

A job file of kind `sequence`, in the one format of every job written down (`poolhouse.jobfile`): TOML with `kind`, `title` and
`steps`, one command each, run one after another. `smoke:` before a step makes its failure skip the `then:` steps under it, and
`#` starts a comment.

```toml
kind = "sequence"
title = "Night"
steps = [
  "smoke: quants build-tool",
  "then: quants fidelity --set qwen3.8-27b",
]
```

| step | runs |
|---|---|
| `[bench] SUBCOMMAND ...` | `python -m poolhouse.bench`: `run`, `sweep`, `concurrent`, `drafts`, `retrieval`, `speed`, `quants`, `show`, `report`, `compare`, written as a line of a bench queue file |
| `agent-job --model M --model N (--task TEXT \| --task-file F) [--project DIR] [--edit] [--kind K] [--hours N]` | the same task to an agent job on each model, one after the other, so the two never compute at once. Each is a `poolhouse job` run: `poolhouse job record NAME` shows it, and the step's result names both with their state, time, turns and tokens |
| `check NAME` | one of the daily checks of the core flows, below. The repository's own job files use it; it names no program |
| `remove-model hf:owner/repo/file.gguf` | `poolhouse models remove`: every shard of that build, only after usable results (below). A build a running process names stays |

There is no shell step. A bench step may not name a program or module to run (`--binary`, `--tool`, `--tool-arg`, `--client`,
`--ask`) or leave the job (`--detach`).

A model is removed only when every step before it passed and the steps before it came to something. A measuring step (`run`,
`sweep`, `concurrent`, `drafts`, `retrieval`, `speed`, and `quants speed`, `fidelity` or `tasks`) must have kept at least one
run, and each thing it kept must hold a row that was measured with the machine to itself and without an error; an exit of 0 is
not enough. At least one step before the removal must be such a measurement or an agent job that finished: a report alone is
not. A step that kept nothing usable says so, and the removal is `skipped` with why. A job whose only steps are removals runs
them.

[The 27B comparison](examples/qwen3.8-27b-quants.toml) is a file in use.

## The daily checks of the core flows

HANDOFF.md, section 0, asks every core flow for a check that runs by itself each day. The definitions are data the repository ships:
`src/poolhouse/schedule/daily/core.toml`, `card.toml` and `compute.toml` (steps of `check NAME`, and nothing else is accepted there), and
`poolhouse.daily_checks.DEFINITIONS` (each check's name, flow and job). The daemon installs each file as a job that repeats every 24
hours, from now, with a start window of 23 hours, as the device itself: nobody is asked and no session is needed. It looks at every
start and every 30 seconds, so a job whose shipped file changed with an update comes back with the new checks. Nothing is installed
from a sandboxed process.

**The owner decides.** The feature `daily-checks` (`poolhouse features disable daily-checks`, or the app's Settings) is on until it is
turned off. While it is on, **a daily job that a person cancels (`poolhouse schedule cancel ID`, or Cancel on the Scheduled page) stays
cancelled**; turning the feature off ends the jobs, removes their records, and installs nothing; turning it on again installs them
afresh. A job that no process could take (the runtime's processes do not start) is not made again for 5 minutes, then 10, doubling to
6 hours, so a broken start leaves one failed record a try and not one every pass. The record of ended jobs is kept to the newest 30
(`record.prune`, run with the same loop); an ended job whose notice is still being tried, for up to 7 days, stays, and so does the newest
record of each job that repeats, since it is what remembers a person's cancel. The keeper takes as its own only the jobs it made (by who made them, as
the report does): a job planted under a daily job's name changes nothing. **One daily job of each name waits.** Each runtime ships the
job files in a folder of its own, so after an update the keeper keeps the newest and cancels the older one that still waits.

| check | flow | answers |
|---|---|---|
| `free-card` | the graphics card is freed (needs the card empty: see "A check on a device that serves a model" below) | `poolhouse serve down` is run **marked as an agent's** (the job is not a person), so it leaves a live holder that is not the job's and says who holds the card, and the check fails naming the holder; it passes when the broker shows no server and no claim but this job's own reservation, and `down` exits 0, or exits 1 only because it left a request waiting behind the reservation (named in the answer, not signalled) |
| `agent-round-trip` | a local agent job takes a task and answers | a one-line task is answered through the broker's lease, by the model served now when a server is up, else by the smallest installed model, which the lease loads. **Skipped, with why,** when no model is installed, no server up can carry it, or it had no turn within an hour |
| `host-runtime` | the installed host follows the selected runtime | the commit the host answers with on its port is the selected runtime's within 90 seconds (a cancel ends the wait); skipped with no installed runtime or no host |
| `app-answers` | the app answers and its log is clean | the port answers and the daemon log holding that host's own start line (by `launcher_control`) has no traceback after it; skipped when no log holds the line |
| `kill-helper` | the helper that ends a run's processes leaves the others alone | from shipped code alone (no checkout, so it passes on an installed runtime): three processes of the check's own, each in a session of its own, stand beside a run of its own (not a test run) that starts a child and ends its tree with Poolhouse's own helper (`kill_process_tree`); every one must be alive and not stopped after, and no process that ran before may be stopped; it is skipped while a benchmark measures. **It does not prove that an ordinary test run signals nothing outside itself**: that stays a live proof (HANDOFF.md, section 0). A process the owner stops or ends by hand in those seconds reads as signalled and fails it |
| `local-compute-used` | the owner's local compute works on the repository's code (docs/agent-policy.md, section 6) | read from the backlog runner's ledger (`poolhouse.backlog_ledger`: the latest run that ended with an outcome, the hold and the jobs), never its log. **ok** when a job ended in the last 24 hours or no job was ready (running, waiting for a lead, waiting on another job); **failed** when jobs are ready and no job ended in 24 hours (saying whether the runner runs), when the runner has been held more than 24 hours (a lead's `backlog hold`, `docs/jobs/hold.txt`, or no lead has released it: dated from when it was written or first seen), or when no job has been written for more than 24 hours ("no jobs written: stock the queue"); **skipped** when no project with a job queue is known here or the job model is not installed. The projects known are those with a ledger, the source checkout the command runs from and the one the installed runtime was built from. A failure is also sent as a `task` message to each live lead of the project's board (the runner's own channel, `backlog_keep.Teller`) |
| `no-stale-processes` | every process Poolhouse or a test starts has an owner and ends with it, and none runs from an older runtime (docs/agent-policy.md, section 4) | read from the process list (`poolhouse.strays`). **ok** when none is stray; **failed**, naming each pid, why and how to end it (`kill PID`, or `poolhouse runtime restart-host` / `ensure` for a service), when a node or supervisor on a state folder in the operating system's temporary area has outlived its owner (`--parent-pid`), its supervisor or its state folder, or has run there for an hour, or when a process runs from a runtime other than the selected one an hour after the selected one was verified (a day for one that is working, with a live parent or live children, so it ends with its work; a job's or a lease's own process, `schedule hold` or `serve hold`, ends with what it holds and never fails it); **skipped** where the computer lists no processes. It also names each leftover of "Leftover processes" below, and says what the device stopped by itself in the last day. `poolhouse runtime ensure` retires what is older when it selects a runtime (`poolhouse.runtime_retire`) and stops the leftovers that are safe to stop, never one for its age alone; an older runtime's node supervisor is replaced by every `ensure` |

A check answers `ok`, `failed` or `skipped` with why; a skipped check fails nothing, so a job of them ends `done`. A stored step of a
kind, or a check, this Poolhouse does not have fails that step and nothing else. The Scheduled page lists each check's last answer
(`pass`, `fail`, `skipped` or `pending`) with why and when, from `/ui/schedule` (`checks`); it matches a daily job by who made it and
the checks it holds, not by its name. A run that never started (the device was never free in its window) is each of its checks
skipped, with the run's reason. A daily job tells nobody else when its outcome changes (it has no board to write to; the page is where a failing
check is read); a person's job with no board is still tried again for seven days. `poolhouse schedule list` shows the jobs
`daily-core-checks` and `daily-card-checks`.

### A check on a device that serves a model

A job of checks starts at its time, whatever the device is doing. A model that stays served is the normal state, so:

- `agent-round-trip` takes the server that is up as it stands (`poolhouse job start --served`): a shared chat server with 32,768
  tokens a slot or more, the widest first. It starts, stops and reloads none. With servers up and none of them such a one it is
  skipped, naming them.
- Both card checks wait their turn for `STEP_WAIT_S` (docs/limits.md) at most: behind a measurement, a claim on the card or a model that is loading, and
  the round trip also while every slot of the served model is working. A turn that never comes is `skipped`, naming what held it.
- `free-card` needs an empty device, since `poolhouse serve down` is what it runs. It reserves the device at its own step and stops
  nothing for it: with any server up it is skipped at once, naming the port, the model and who holds it, and the other checks of
  the job run as usual.

## Leftover processes

The device's host stops leftover processes by itself (`poolhouse.strays.reap`): five minutes after it starts and every hour after.
It needs no session, no job and no graphics device, and a test's host or one on temporary state never does it. The Scheduled page
lists what it stopped (pid, program and why), and `authority-audit.jsonl` records each as `process.reap`.

A process is stopped only when it is this account's, **orphaned** (what started it has ended; a supervisor's `--parent-pid` owner
counts as its starter), **old**, and tied to one of these:

| evidence | how old |
|---|---|
| a job's process whose job has no record (`job.json` or `schedule.json` gone), with nothing running under it | 1 h |
| a test's node or supervisor whose owner, supervisor or state folder is gone, or any Poolhouse process whose temporary home or test folder is gone | 1 h |
| its output goes to a task file of a coding session that has ended | 1 h |
| it works in a `.claude/worktrees/` checkout that was removed | 1 h |
| a Poolhouse process on temporary state that no other process uses, in no running session's folder | 24 h |
| a test started it (pytest's variables or folders) | 24 h |

**Whatever ties it, it is named and not stopped, with everything it started, when one of these holds for it or for a process it
started:**

- it is on the device's own state (its node, host, broker, leases and jobs), but for a job's process whose job has no record;
- a coding session that runs may own it: the harness records it as a session, or its environment names a running session's process
  (`CLAUDE_PID`) or a session not shown to have ended (for a test's leftover the record alone counts);
- it serves somebody: a client is connected to it, or it listens on a TCP port or a named local socket, or it is not Poolhouse's and
  holds a connection it made or a local socket of any kind (macOS shows nothing else of the connecting end);
- it wrote to a file it holds open in the last 6 hours (what a Poolhouse service or a supervisor's node writes is its log);
- it holds a file of its own open, where the evidence is a session, a removed worktree or temporary state: only the harness's task
  files, the removed checkout or that state are explained by it, and a log in a scratchpad is somebody's own redirection;
- its session folder does not say which session made it (`claude-<uid>/s/<digits>/`).

Two servers listen as a matter of course, and for them a port alone keeps nothing (a connected client still does): a test's, and
the broker of temporary state nothing else uses. A test's means pytest's variables in its environment, or a Poolhouse program on a
test's folder; another program's argument that names such a folder says nothing of who started it.

Also named: a job's process with no record that still runs something, temporary state another process names, and an orphan with a
process below it, at any depth, whose command line cannot be read (root's `login` under `screen`), since no rule can be read for it
or for what it started. So a detached benchmark stays: its watcher runs it, and it writes its own log. Age or load alone decides
nothing. The session records read are those of the account's own harness folder, whatever `HOME` the looking process was given.

Not covered: a harness other than Claude Code has no session folders known here, and a session that keeps no record and whose
running commands carry neither `CLAUDE_CODE_SESSION_ID` nor `CLAUDE_PID` counts as ended. A leftover server that no test started,
other than such a broker, is only named, whatever else ties it, and so is a broker that still runs a model server. A server of UDP
alone does not count as listening. "Written in the last 6 hours" is wall-clock time, so a long sleep of the computer counts, and
what a program writes by opening, appending and closing is not seen. Windows gives no descriptor numbers, so the session rule does
not apply there; a process adopted by a Linux subreaper is not seen as orphaned; macOS shows no environment of its own programs, so
a test's `/bin` program is judged by its command line alone; an experiment on temporary state that nothing else names, serving
nobody and silent for hours, is stopped after a day.

## What is fixed when a job is scheduled

A job runs later, so what it runs and reads as settings is copied when it is scheduled:

- The steps are checked and kept in the job's record. The file may be edited or deleted afterwards.
- Bench steps run a copy of the source checkout's `src/poolhouse`, `docs`, `contracts` and `patches`, taken then (`--code DIR`,
  default the checkout the command runs from), with the interpreter that scheduled them (`--python`). The record names the
  commit and whether there were uncommitted changes, and every result the copy keeps is stamped with that commit. A release
  build ships no benchmark, so from one `--code` is required.
- An input file a bench step names is copied into the job. One over 64 MiB (a model) is recorded by size and time, and the
  step fails if it has changed.
- An agent job's task is read then.
- The environment: the search path, the model cache variables and where Poolhouse keeps its state, so a process started again
  by the daemon runs with them and not with the daemon's.

Not copied: the interpreter and its installed libraries, the programs on the search path, the model files, and the llama.cpp
builds. A runtime deploy keeps every installed runtime that a job which has not ended names; an interpreter outside the
installed runtimes (a checkout's virtual environment) is not kept for the job. **Whoever can write such an interpreter, its
libraries or a folder of the stored search path changes what the job runs, a sandboxed process that may write the checkout
included**, for every run of a job that repeats.

## When it runs

Each job has a process of its own, which ends by itself when the job's record is gone. A job whose steps are all checks (the three
daily jobs) reserves nothing and runs at its time, whatever uses the device; a check that needs the card empty asks for it at its
own step (above). Any other job asks the model broker at its start time to reserve the device (`gpu-job`, shown by `poolhouse serve status`). The broker grants it only while no server is held or loading, nothing else claims the GPU and the
node's GPU lease is free; load alone decides nothing. A job with bench steps measures the device alone: the broker is asked
to stop each server nobody holds (it refuses one in use, and a server put up with `poolhouse serve up` holds itself), and the
job waits while any model stays resident. While the reservation is held, only the job's own steps may start or lease a model
or claim the GPU; others wait and are told who holds it. Nothing in use is ever stopped. An agent job step and a model removal
hold no reservation: an agent job leases its model like any other.

`show` and the app say why a job is waiting. A job that has not started by its latest start ends `failed` with a reason that
begins `missed:` and says why: the device was not free, or nothing checked it (the computer was asleep or off, or no process
of the job was running).

A schedule is a property of the job (`poolhouse.jobs`): each time it is due is one run of it, and each step of the file is a step
of that run. States: `waiting`, `running`, then the outcome of its last run, `done`, `failed` or `stopped` (cancelled); a job
that repeats goes from `running` back to `waiting` and ends only `stopped`. Every step records `ok`, `failed` or `skipped` with
why. Output is in the job's `log`.

## What it survives

- Closing the terminal, ending the agent session or closing the app, and restarting the daemon: the job's process belongs to
  none of them.
- An update: a process that waits starts its successor on the newly selected runtime, when that has jobs with a schedule and the
  start is more than 5 minutes away (for a job that repeats, more than half its span, if that is less), and keeps the job if
  the successor does not take it; a running job is left running.
- A full disk: a change to the record that cannot be written is held and written with the next. A job is not started until its
  start is recorded, a running step is not stopped for it, and an end that cannot be written is told at once and written when
  there is room.
- A restart of the computer: the daemon starts a process again for every job that has not ended, as does any
  `poolhouse schedule` command. A job that was running when its process ended is `failed` (of a job that repeats, that run);
  nothing is run twice. With
  autostart enabled the daemon starts at login. **With autostart not enabled, a job waiting across a restart or a log out is
  picked up only once Poolhouse is open again or a `poolhouse schedule` command runs, and one whose latest start has passed
  by then is reported missed** (a job that repeats goes on from its next time). `add` says which of the two applies.
- Sleep: while a step runs the computer is kept from idle sleep; while a job due within 12 hours waits, it is kept awake on
  mains power. A computer that sleeps anyway (a closed lid on battery, or idle sleep more than 12 hours before the start)
  misses the time, and the job says so. Nothing wakes a sleeping computer, and no system setting is changed.

## Notices

When a job ends, the session that scheduled it (or `--notify AGENT`) gets a workspace message; a job a person scheduled, or one
whose session is gone, is announced on the project's board. A notice that cannot be sent is tried again for seven days.

## Security

A stored job is a command that runs later with the account's reach.

- `add` and `cancel` are decided at once (`poolhouse.schedule.who`): refused to a process under a sandbox the system reports
  (macOS: any; Windows: an AppContainer), to an agent job or
  a board's local agent and whatever they start, to a process marked as an agent's that the node places in no session, and when
  the node cannot say who asks. An agent session in no sandbox, lead or helper, and a person's terminal pass.
- An agent job step's gates are decided when the job is made and again before every run, as for the session that scheduled it:
  a gate held back from agents later fails the next run of an agent's job, and an agent's job takes no agent job model from a
  publisher an agent may not take one from.
- The bench steps of an agent's job run marked as an agent's (`POOLHOUSE_NONINTERACTIVE`), so a model is fetched with an
  agent's trust and nothing prompts.
- A cancel, the job's time limit, a replacement or the end of the job's process stops the agent job a step waits for.
- No page and no network request creates or changes a job. The app's routes list, show and cancel, on this computer alone,
  and only for a window signed in with a credential.
- Only the kinds above run, as argument lists, never through a shell.
- Records are under `<state>/schedule`, for this account alone. One another account can write, a link, or another account's
  file is not read.
- An agent's file tools, and the shell commands the rules can read, may not write under `<state>/schedule`
  (`poolhouse.protectedwrites`, as for the authority registry); reading a job's record and log stays allowed.
- A job's process keeps only the variables naming the account, the search path, the model cache and Poolhouse's state, so it
  carries no session's token and nothing that changes what code is loaded.
- Every creation (with a digest of the steps and the commit), start, end of a run, cancel and refusal is in the authority audit log
  with who asked (`authority-audit.jsonl`).

Not covered: **the stored records and code copies are not sealed.** The runner trusts what it reads there and does not check it
against the digest in the audit log. A process of this account that is in no sandbox can edit a record or a copy and change
what a job runs, as it can already run anything; the rule above stops an agent's tools and the plain shell commands it can
read, not an archive unpacked over the folder, inline code that builds the path, or a program such a command starts.

Nothing deletes an ended job: its record, log and copies stay (the code copy of a bench job is some tens of MB), and
`runner.log` and the log of a run in progress have no cap.

## Open work

The detail of the backlog row of HANDOFF.md that points here.

- Each core flow has a daily automatic check: The device schedules `daily-core-checks` and `daily-card-checks` itself, on until `poolhouse features disable daily-checks`. Live proof on installed Mac and Windows: each answer on the Scheduled page, one made to fail, a Cancel that stays cancelled.
