# The one-job rename

Status: in progress. Step J0 (this document, the glossary rows and the gates) has landed, and J1 to J5 are on `integration/jobs`; J6
(the backlog's `cards_*` modules and `docs/cards/*.toml` become `backlog_*` and `docs/jobs/*.toml`, a ready job is posted to the board and the
`card` rule has landed) is in pull requests, and so is J8 (a Studio run is a job of kind `studio` in `studio/run_records.py`, each node's execution a step of its runs, and the `studio-run-record` rule has landed); every other step is still to come. `docs/glossary.md` holds the target vocabulary and says which names the code still uses.

## Owner decisions

1. One noun, `job`. Jobs are told apart only by their `kind`; a "test job", "setup job", "member job" or "scheduled job" is a
   job of kind `test`, `setup` and so on. A schedule is a property of a job.
2. `run` is one execution of a job. Its outcome is `done`, `failed` or `stopped`. A retry, a review round and a resume are runs.
   `missed` (a scheduled start that did not happen) is a run's reason with outcome `failed`, not an outcome.
3. One store (`~/.poolhouse/jobs`), one runner, one command (`poolhouse job`). The foreground verb is `poolhouse job ask`,
   queuing one is `add`.
4. The board's signed work request is a job too: a job posted to the board has a requester and a claimant, and the
   operations `tasks.create`, `claim`, `heartbeat`, `checkpoint`, `submit` become `jobs.submit`, `claim`, `heartbeat`,
   `checkpoint`, `finish`. There is no `task` noun left; the word is banned for these meanings and ordinary English is
   allowlisted. Clean breaks: no byte parity with the old signed entries and no compatibility paths.
5. Backlog files (today `docs/cards/*.toml`) become `docs/jobs/*.toml`, sharing one file format with the scheduler's jobs of kind
   `sequence`.
6. Rename before the 0.3 cut. No migrations, no shims, no old names read. Glossary first.
7. The whole stack installs once. Every rename pull request J1 to J10 targets the integration branch `integration/jobs` (cut from
   `0.3dev`), which merges into `0.3dev` once, at the end, with one install and one reset of the old stores. `0.3dev` stays
   installable meanwhile and is merged into the branch regularly. Only J0 targets `0.3dev`, because it is warn-only and changes
   no behaviour.

## Vocabulary, old to new

| Old | New | Step |
|---|---|---|
| long command, `poolhouse.jobs` record per kind (`bench`, `ingest`, `train`) | job of kind `command`, `bench`, `ingest` or `train` | J1, J4 |
| `Job` in `fleet/jobs.py`, `fleet/measuring.py`, `serve/strata/prepare.py`, `serve/llamacpp_compile.py` | the one `poolhouse.jobs.Job` (the compile's own record is a job of kind `command`) | J1, J4 |
| test farm job, `scripts/testjobs.py` | job of kind `test` | J4 |
| setup job (`fleet/setup_queue.py`) and its stages | job of kind `setup`; stages are steps | J7 |
| member job (`isolation/member_jobs.py`) | job of kind X placed on a member device | J7 |
| scheduled job | job with a schedule | J4 |
| agent task, `agent_task_*`, `poolhouse-agent`, `~/.poolhouse/delegates`, `delegate-queue` | job of kind `agent`, `poolhouse job`, `~/.poolhouse/jobs` | J3, J5 |
| delegate, delegates (an agent running work for a lead) | job of kind `agent`, or the lead | J5 |
| card, `cards_*`, `docs/cards/*.toml`, the board's cards ledger | job posted to the board; `docs/jobs/*.toml` | J6 |
| the board's `tasks.*` entries, `domain_tasks`, `task_*` modules, the Tasks view | `jobs.*`, the Jobs view | J9 |
| `poolhouse-jobs` | `poolhouse job` | J3 |
| `cancelled`, `cancelling`, `interrupted`, `missed` as a job state | outcome `stopped` (`stopping` while ending) or `failed` with a reason; `missed` is a reason | J1, J9 |
| "Windows Job object" in text | process group | J2 |
| the compile's `-j`, "jobs" | build threads | J4 |
| `check` of each kind's own success test | the job's `check` | J1 |
| setup stages, a Studio node's run record | step | J7, J8 |

The signed acts `delegate` and `delegate_end` keep their names: a pool's identity is the hash of its signed bytes (glossary,
admission signer). They are allowlisted for ever; every other use of the word goes.

## Target

- Record. `~/.poolhouse/jobs/<id>/job.json`: `id`, `kind`, `argv` or `steps`, `device`, `schedule`, `check`, `requester`,
  `claimant` (for a job posted to a board), `name`, `cwd`, `env`, `confined` (a job another device asked this one to run, which
  starts only in its box), `created`. Its runs are `runs/<n>.json`: `started`, `ended`, `outcome` (`done`, `failed`, `stopped`), `reason`,
  `pid`, `process_group`, `log`, `returncode`, `phase` (what a run with no process yet waits for), `capacity_held` and its `steps`. One
  module, `poolhouse.jobs`, owns both and holds the one class `Job`. The daemon's runner keeps its jobs in the same format under its own
  files folder, and holds each with its latest run as a `fleet.jobs.Live` (a view that reads and changes the two records, never a record
  of its own): what the daemon calls a job's state is read off that run.
- Store. `~/.poolhouse/jobs` only. The other folders that hold jobs today (`delegates`, `delegate-queue`, `bench`, `train`, `ingest`,
  `engine-runs`, the test farm's and the setup's) are listed in `contracts/state-folders.toml` and go at the reset.
- Runner. One runner starts the work in one process group, writes the log and the run, and stops the group as one unit. Kinds
  differ in what they run, not in how it is run.
- API. The node contract's `tasks.*` domains become `jobs.*` (`submit`, `claim`, `heartbeat`, `checkpoint`, `finish`); the daemon's
  routes, the Python `poolhouse.api` and the apps follow in the same step (J9).
- Command. `poolhouse job` with `ask`, `add`, `start`, `status`, `follow`, `wait`, `result`, `stop`, `list`; `poolhouse-agent` and
  `poolhouse-jobs` stop existing. `contracts/command-names.toml` lists the current and the retired names.
- Backlog files. `docs/jobs/*.toml`, one format shared with jobs of kind `sequence`.

## The pull requests

Each step lands its own words (the rule in `contracts/glossary-rules.toml` sets `landed = true`, so one use left fails
`glossary-words`), lowers the budgets it moves and edits `contracts/command-names.toml` and `contracts/state-folders.toml` when
it changes a command or a folder. No step raises a budget.

| Step | Target | What it touches | How a reviewer verifies it |
|---|---|---|---|
| J0 | `0.3dev` | `docs/glossary.md`, this document, the retired-word rules and allowlist, `retired-words` and `job-types` gates, `contracts/command-names.toml`, `contracts/state-folders.toml`, `tests/test_console_scripts.py`. No code moves | `scripts/test gate`; `scripts/budgets` shows `retired-words` and `job-types` at today's counts; each new gate has a test that a planted violation fails |
| J1 | `integration/jobs` | `poolhouse/jobs.py`: the one `Job` and `Run`, the check, outcomes `done`, `failed`, `stopped`, the store layout; the old per-kind pid record becomes `KindRecord` until J4, and the compile's parameter bundle `serve/llamacpp_compile.Job` is renamed `Build` (it is not a record of work) | `job-types` falls; `tests/test_jobs.py` covers retries, resume and a run that ends without its check holding |
| J2 | `integration/jobs` | the one runner (process group start, log, stop as one unit) taking over `fleet/jobs.py`'s runner, `detach` and `scripts/testjobs.py`'s runner | one process-group test on macOS and Windows; "Windows Job object" gone from text; no second runner remains (`duplicates` gate) |
| J3 | `integration/jobs` | `poolhouse job` command; `poolhouse-agent` and `poolhouse-jobs` removed from `pyproject.toml`, the registry and the launchers | `tests/test_console_scripts.py` and the command-names test; `poolhouse job --help` in an isolated state |
| J4 | `integration/jobs` | kinds `bench`, `ingest`, `train`, `test`; schedule as a property; build threads; the three other `Job` classes deleted | `job-types` reaches 1; the bench, ingest, train and test-farm tests run through the one store |
| J5 | `integration/jobs` | kind `agent`: `agent_task_*` become the job's agent module, `delegates` and `delegate-queue` folders go, `delegate` the word goes (the signed acts stay) | `retired-words` for `agent-task` and `delegate` at their allowlist only; agent job tests pass |
| J6 | `integration/jobs` | cards become jobs posted to the board; `cards_*` modules, `docs/cards/*.toml` to `docs/jobs/*.toml` in the shared file format | `card` rule widened to every file and landed; the lead-review and landing flows run on a real board |
| J7 | `integration/jobs` | kinds `setup`, `check`, `sequence`; steps; member placement | setup journeys (`tests/test_fleet_setup_*.py`) pass; `setup-job` and `member-job` landed |
| J8 | `integration/jobs` | kind `studio`: a Studio run is a job, its resume a run and each node's execution a step (`studio/run_records.py`); the graph keeps no run, child or active-index record | Studio browser tests pass; no second node-run record |
| J9 | `integration/jobs` | the board's `tasks.*` to `jobs.*`: `contracts/node`, the Rust node, `poolhouse.api`, the app, the apps' Tasks view; the job-state words; the `task` rule is widened to every use that means a unit of work and its ordinary-English uses are allowlisted | the node's contract tests, the cargo tests and the contract-equality gates; `task` widened and landed, `job-state` landed |
| J10 | `integration/jobs`, then `0.3dev` | every rule `landed = true`, the retired budgets deleted, `job-types` at 1, the install-time reset, the docs sweep, this document's status | `scripts/test gate` green; one install and reset on the owner's setup, checked live: a job of each kind runs, stops and shows in the app |

## Install-time reset

The merge of `integration/jobs` into `0.3dev` is installed once (`poolhouse runtime ensure`). The new runtime, on its first start and
only when no job is running (it waits for the running ones; it never ends one), removes the folders of the old names listed under
`retired = true` in `contracts/state-folders.toml` and starts with an empty `~/.poolhouse/jobs`. Nothing is read from the old
folders and nothing is converted. Boards: the signed `tasks.*` and card entries of the old build are not read by the new one, so the
owner's pools are re-founded as part of the same install; this is the cost of clean breaks, stated here so the install is planned
for it.

## The gates J0 adds

- `retired-words` (budgeted): counts every use of a retired word that `contracts/glossary-allowlist.toml` does not name. The count
  may only fall (`scripts/budgets`, `budgets.json`). A step sets `landed = true` on its rules when it has removed the words; from
  then one use fails `glossary-words`.
- `job-types` (budgeted): counts classes named `Job` under `src/poolhouse`; it falls to 1 and no further.
- `tests/test_command_names.py`: every current name in `contracts/command-names.toml` is a console script or an umbrella
  subcommand, every console script is listed, and no retired name resolves.
- `tests/test_state_folders.py`: `contracts/state-folders.toml` equals the folders found by an AST scan of every
  `home.state("...")` and `home.guarded("...")` literal under `src/poolhouse`.
- `tests/test_console_scripts.py`: every `[project.scripts]` target imports and answers `--help` in isolated state.

## Open points for the owner

- Decided by the owner on 2026-12-14, no longer open: the install founds a new pool and converts nothing. All old state is cleared; no step
  writes a reader, a converter or a compatibility path for old boards, cards, delegate folders or ledgers. Old entries are not read, and J10's
  reset removes them.
- `card` and `task` are ordinary English too, so J0 counts `card` only in the files of the board's cards and `task` only by the names of the board's work-request domain (its operations, `domain_tasks`, the `task_*` workspace modules, the board's tasks module and views). J6 widened the `card` rule to every file (the files where `card` means a graphics card, a model's card, an approval card, a card of a page or a payment card are named in `contracts/glossary-allowlist.toml`, each with its meaning) and J9 widens `task` to every use that means a unit of work, each allowlisting the ordinary uses it finds before it sets `landed = true`.
