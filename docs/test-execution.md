# Shared test execution

> **Replaced by the test runner design.** The fixed numbers this note describes as current (a 30 s backfill wait, a sample clipped to three times the value, an unrecorded test at 30 s, a background class at 180 s, aging at 600 s, a build deadline and a three-day folder age, the reserved core) are replaced by measured or
> project-set values in the migration of `docs/design-test-runner.md` (full text: `git show ac0639291:docs/design-test-runner.md`) (section 15 and migration steps 1 to 11); until that step lands
> they are what the code does, and none is to be copied into new code.

Run tests with `python scripts/test changed` (what a worker runs: the files your change reaches), or with
`fast`, `full`, `slow`, `all`, or `quick`.
Explicit test paths are checked before broker admission using pytest’s argument parser.
A missing file or directory, or a node selector that collects no tests, returns
exit status 4, including in `quick`; an empty affected-test selection remains valid.
`-n N` limits the worker pool; scoped runs default to an automatic pool of what the broker grants (`-n 0`); `-n 1` runs sequentially. `-n 0` requests
an automatic pool up to broker capacity. Explicit worker ceilings remain effective.
An automatic pool is sized from the run's estimate (below): the square root of the estimated seconds, at least 1 and at most the
broker's capacity, because each worker costs about a second of start-up; a run with no estimate takes the whole capacity.
A pool of one runs pytest itself with no xdist worker (one process, one collection); an explicit `-n 1` still starts an xdist worker.
Before admission the runner builds the node binary only for a selection that can start one; that check reads the shared import facts
(`import-facts.json` in the reuse store), so it parses only sources whose bytes changed. The pytest arguments are parsed once per process.
The phase line `scripts/test` prints splits a run into collection, session setup, tests, teardown and the
seconds workers waited for CPU permits (`queued for CPU`); the queue wait is the machine's, so only the rest is the fixed overhead
that the warning measures.
Every checkout shares the same admission broker.

Agents run affected tests for their own changes: explicit file selectors, any number of them. The main agent
coordinates shared structural and security gates once per consolidated integration batch before publication.
The full suite is GitHub's job: the `ci` workflow runs it on pull requests into `main`, on `main` and nightly (docs/landing.md, "The CI run"), and an agent never runs one.
For an agent (`CLAUDECODE`, `POOLHOUSE_AGENT`, `POOLHOUSE_NONINTERACTIVE` or a Codex session set) `scripts/test`
refuses, before anything is queued, the `fast`, `full`, `slow` and `all` tiers that name no test file, and any run that names
every test file (directories count as the test files under them); the broker (`scripts/testslots_runner.py`) admits no agent
pytest run that names every test file; `quick` and `gate` stay allowed. The refusal reads `the whole suite runs on a schedule
and on pull requests; name the test files your change affects`. A person's terminal sets none of the
markers and is never refused. The main agent owns `quick`, including its cold-map recording and fallbacks that can start
full runs; a worker runs `scripts/test changed`, which names the files its change reaches by the same rules as the push
hook (`scripts/affected.py`, no testmon map needed) and runs them as the `all` tier: `--brief` answers with the choice
alone and `--why` with the rule that named each file, and `--base SIDE` picks the side to diff against. With no
`--base`, every branch is asked from its *fork* with HEAD - the last commit the two histories share -
nearest first, `development` first where one stands among them, so a repository whose main line is named
nothing a `development` would name (this project's `0.3dev`) still answers its branch's own work, not the drift
since the main line. What the diff from the fork answers for is the checkout's work alone: its commits, its
merges and its working copy. A side's own commits - a base standing at the fork, or a sibling branch or a
remote that moved on and grew *beside* the work past the fork - lie below the fork, out of the answer, so no
side can trade the checkout's work for its own drift. A side standing
exactly where the checkout stands has its fork at HEAD and answers nothing; when nothing else answers, the
working copy's own diff against HEAD does. Distance counts commits between HEAD and the side's fork with it -
a side's commit count against its own tip is no distance, and ranking sides by it selected a far, wrong side
and a whole-tree "change" (this replaced that rule). A tree with nothing changed answers one
answer per hand: on an agent's run nothing ran is said and the exit is 0, and a person's terminal takes the whole
tier. When a change no rule can place, or reaches more test files than a run may name, an agent's `changed` run is
refused with the same line `all` gives and names its files itself; a person's terminal, which no tier refuses,
takes the whole tier. A worker that names files itself names every test file its change touches in one `scripts/test
all <files>` command: each further command pays the run's fixed cost (startup, collection, queue admission) again,
while a shared command reuses the stored pass of every file already passed.

`scripts/test <tier>` runs as a background job that the command follows: `submit` prints the job id
and returns, `status`, `wait`, `result` and `cancel` act on it, and Ctrl-C on a followed run
cancels its job. Jobs use the admission below and are owned by the submitting workspace agent,
which `scripts/testslots.py status` shows beside each lease. A run that names test files reuses
earlier passes of unchanged files and says so per file ([test-reuse.md](test-reuse.md)).

## `poolhouse test`: a project describes its tests

A repository describes its tests to the runner in one file, `testfarm.toml` (`docs/design-test-runner.md` is the design; schema 1). It gives
a LIST command that prints the test ids, a RUN template that runs a subset of ids, and optionally which files each id depends on.
`poolhouse test init` writes a file to fill in and never overwrites one. `poolhouse test check` validates the file and runs LIST;
`poolhouse test list [SELECTOR...]` prints the units. `ph.test.config(root)` and `ph.test.units(root, select)` are the same for a program. The project root is the first directory at or above the
working directory (or the path a command names) that holds a `testfarm.toml` or a `.git` entry; the walk never climbs into a parent repository.

- **Strict.** An unknown key is named with the nearest known one. A command is an array of arguments, never a shell string. A number
  is finite and above zero (a margin at least 1, `canary` above 0 and at most 1), an integer longer than the parser reads is refused, `slice_base` has no default and no more seconds than the platform's timers take. A
  name matches `[a-z0-9_-]+`, an environment variable name `[A-Za-z_][A-Za-z0-9_]*`, a glob holds `*`, `**` and `?` only and stays
  inside the project directory, and no key takes a regular expression. A command line has the placeholders of its place and no other.
  A file that gives neither both `[schedule]` margins nor a `timeout` on every command the runner starts is refused: a run with no
  hang guard is not allowed.
- **An id** is text in normal form C with no control, format, separator or private-use character, not beginning with `-` or with a
  prefix `[run] refuse_prefix` names. LIST output is split at newlines only.
- **LIST runs confined**: no network, the project readable and not writable, a scratch directory the only place it writes, an
  allowlist environment, and the time limit `[list] timeout` gives. A LIST that exits nonzero, is ended by its limit, prints text that
  is not UTF-8 or prints no unit (unless `[list] allow_empty = true`) is exit status 4 with a sentence naming why.
- **Exit status 4** is a refusal; 0 is success. `poolhouse.testfarm.model.exitcodes` holds the whole table of the design.
- The runner keeps what it remembers under the platform's state location (`~/Library/Application Support/poolhouse-testfarm` on a Mac,
  `$XDG_STATE_HOME/poolhouse-testfarm` on Linux), never under the pool's home.

## Reuse is the default

A run that names test files reuses every unchanged file's stored pass; nothing asks for it and a brief never says
"use --no-reuse". `--no-reuse` executes each named file again at the full cost of its run and prints one line saying so. It
is for watching a mutated test fail, and for nothing else: an affected-test report, a landing request and a rerun after an
unrelated edit all use the store. The runner states why a file's result was not stored (`result not stored: ...`); the
causes measured on 2026-10-16 across 724 stored job logs were a write outside the temporary root by a fixture (the node
fixtures make their short socket folder under the literal `/tmp`, which the plugin now counts as temporary like `TMPDIR`),
a `mkdir` of the slot directory by `tests/conftest.py` (made only when `DEV_TEST_SLOTS_DIR` is unset now), a skip, and a
closure that uses a call the runner cannot observe (`ladybug`, `sqlite3`, `utime`, `fstat`).

## Test nodes do not outlive their run

`tests/environ_guard.py` sets `POOLHOUSE_NODE_PARENT_PID` to the pytest process in every test process and its children. A node
supervisor started with it (`--parent-pid`, from `node_launch._start_supervisor`) stops the node and itself once that process
has exited, whether the run was killed or ended. `scripts/test` also stops, at the start of each followed run
(`scripts/testreap.py`), the supervisors and nodes whose state folder is a test's `/tmp/ml...` folder and whose run is gone: a
supervisor whose `--parent-pid` process has exited (a zombie counts as exited, and so does a process that started after the
supervisor and took the number), a supervisor with no `--parent-pid` that has run for more than an hour, a node whose
supervisor is stopped, and a node that has run for more than an hour with no parent. A gate that runs longer than an hour keeps
its nodes while its pytest process runs. Each process is read again (start time and command line) just before the signal and is
left alone when it is no longer the one listed. It prints how many it stopped. The Rust node itself has no parent watch: a
supervisor killed with `SIGKILL` leaves its node until the next reap.

## Jobs: following and cancelling

A run that `scripts/test` starts in the foreground is a job: a detached supervisor records its status and the caller shows its log.
A queued or running job with the same arguments and the same tree hash (the git tree of everything not ignored, hashed only when a
live job has the same arguments) is followed instead of started again: the caller prints `following job X, same tree and selectors`,
`scripts/test status` shows `followers N`, and a follower's Ctrl-C leaves the job running for the others; the last follower's cancel
stops it, and a job whose followers have all gone stops itself. A cancelled, failed or finished job is never followed, and a job whose
tree is not recorded is never followed. A run that joined a job and finds its checkout changed when the job passed is told so and
exits 4.

`scripts/test cancel JOB` stops the job for every follower. The job is recorded `cancelling` first, so no run joins it, and its runner
gets SIGTERM and then SIGKILL for its process group; the job is recorded `cancelled` once the runner has ended, and goes back to its
earlier state when it has not. A job left `cancelling` for ten seconds is cancelled again by the next cancel.

## Fixed overhead

A run's fixed overhead is its collection, session setup and teardown, the three phases `testphases` prints; the calls
between workers are not part of it, so an uneven share of slow tests does not read as overhead. The limit is 5 s (AGENTS.md).
`tests/test_runner_overhead.py` pins that a run's two build checks walk its imports once and that the rules keep each
source's parse between calls; `test_testphases.py` and the store's `fixed_s` hold what a run pays inside pytest.
Measured 2026-10-16 on a 16-core machine at load about 35: a one-file run took 17 s wall, 6.3 s of it inside pytest.
Contributors found and removed: the `langsmith` pytest plugin imported by every pytest process (`testcommand.UNUSED_PLUGINS`),
the hook installer that `tests/conftest.py` ran in every xdist worker (now `tests/git_hooks.py`, once, by the controller, and a
machine-local wrapper counts as installed), and a second selector validation in the job process.

The seconds around the run - choosing the files and reaching pytest - were measured on this machine (2026-11-29,
load 2 to 5) from two sides: the job store's own records of real `scripts/test` runs, and timed calls of the runner's
own code. A worker's cost is the sum of its commands: the seconds of each run, the seconds of choosing files between
them, and the seconds a model spends finding file names. What landed cuts the second and third terms outright -
`scripts/test changed` answers in 2.6 to 8.6 seconds (2.6 s at rest) and the run takes its own answer - and the
first to what the machine is doing inside pytest and at the broker.

The rows are read from the reuse store's own job records (`~/.cache/test-reuse/fdd89712b9c56a06/jobs/*/` - this
checkout's scope - each holding `spec.json` and `status.json`), all of them, counted by a script over the folder: a
run's wall is `finished - started`, its pytest phases are the recorded `fixed_s`, its queue is `queued_s`, and a run
whose `summary.ran` is 0 answered from stored passes and started no pytest at all.

The `before` column is the 46 passed records of one test file at `-n 0` or `-n 1` that started pytest, kept by
the store within its three-month window and dated 2026-11-26 to 28 - the days of this shape nearest the landed
runner: median 19.0 s wall, of which median 14.8 s was spent outside pytest - the runner's
checks, the broker's admission and the follower - and 4.5 s inside; median queue 0.0 s; the range (4.4 to 511.4 s)
is the machine being busy, so the median carries the comparison. The `after` column is the 82 records of the same
shape of 2026-11-29, most of them the `-n 1` run of `tests/test_testphases.py` (~1 s of tests) run again and again
through the landed runner, with and without `--no-reuse`: median 9.0 s wall, median 5.0 s outside pytest, median
4.1 s inside, median queue 0.0 s. Taken the way a person reads their own run - the records where the machine was
quiet (wall 6.6 to 10.9 s, 51 of them) - the median is 8.2 s wall, fixed 3.5 s, queue 0 s; the records past 11 s
are the machine being busy, the same records that carried 511 s before, and they are counted, not ranged. The
seconds outside pytest - 14.8 to 5.0, a median saving of about 9.8 s on a one-file run - are what this change
removed: the second walk of the run's imports the two build checks used to each make, and the work the runner did
before asking the broker, now under a second; pytest's own phases (median 4.5 s before, 4.1 s after) did not move,
and nothing here was bought by running less. Both columns are what `scripts/teststore_report.py` prints from the
store's own records over the date windows named in its own two commands (run on this machine 2026-11-29, and its
figures stand today's, 82 records and 51 quiet ones):
`python3 scripts/teststore_report.py ~/.cache/test-reuse/fdd89712b9c56a06 2026-11-26 2026-11-28 10.9`, then the same
command with `2026-11-29 2026-11-29`. `tests/test_teststore_report.py` pins its figures on a small synthetic store;
a person re-runs it with the dates of their own machine.

A run whose files are all served from stored passes starts no pytest and takes no permit: the 44 such records of
2026-11-29 read 1.5 to 3.5 s wall (median 2.0 s), and the timed run beside these notes answered in 2.9 s. A chosen
selection answers in 2.4 to 2.8 s on this checkout (`scripts/test changed --brief --base <side>`, timed 2026-11-29;
8.6 s was an earlier reading with the machine busy); of its git work, measuring every branch against HEAD cost 2.7 s
in a `merge-base` and a `rev-list` per branch - 280 of them, timed against this checkout - and the selection itself
now costs 1.1 to 1.8 s here, a refusal line's wall of 2.3 to 2.8 s through the runner when the change is this
checkout's wide tree. The batched pass measures only the sides a repository's branches stand apart on; the rest
keep their own fork and are asked one `merge-base` each, and a branch of its own - the shape a worker's run answers
for - selects in 0.05 to 0.08 s.
and the rules' scan of the tree (`affected_rules.corpus`, the scan behind `affected.select`) costs 6.5 s of CPU cold -
a full AST parse of all 3,220 sources, which is what every call paid before the memo (the 11.4 s wall an earlier
reading quoted is the same parse under the machine's load) - and 0.27 s warm.
A wide selection ends an agent's run with one refusal line on stderr and exit 4; a person's terminal is told
the same on the log and takes the whole tier. A main line the checkout sees only as `origin/<name>` - a worker's
fresh clone, and this layout - is asked from its fork like any other side; before that fix a 21-file branch read
as 1,378 files against a side 933 commits below HEAD, and a clone with no local main line selected nothing to run
(`tests/test_testchanged.py::test_a_main_line_seen_only_as_a_remote_ref_is_a_side`).

| what | before | after |
| --- | --- | --- |
| wall, one-file run (`scripts/test all tests/test_testphases.py -n 1`, ~1 s of tests), from the store's job records | 46 records 2026-11-26 to 28: median 19.0 s wall, 14.8 s of it outside pytest, 4.5 s inside (the 2026-10-16 note above: 17 s wall at load 35) | 82 records of 2026-11-29 through the landed runner: median 9.0 s wall, 5.0 s outside pytest, 4.1 s inside; the 51 records where the machine was quiet read median 8.2 s (6.6-10.9 s), fixed 3.5 s, queue 0 s; a run all served from stored passes takes no permit and starts no pytest: 1.5-3.5 s wall, median 2.0 s |
| a worker choosing what to run | a model finding file names in its own turns - seconds to minutes of wall, and a file it forgot ran nothing | `scripts/test changed --brief` answers in 2.4-2.8 s on a quiet machine (8.6 s with the machine busy) and the run takes the choice as its own arguments; the branch measurements that cost 2.7 s of its git work cost 1.1-1.8 s here and 0.05-0.08 s on a branch of its own |
| the rules' scan of the tree, per look at a change (`affected_rules.corpus`, the scan behind `affected.select`) | a full AST parse of all 3,220 sources every call - 6.5 s of CPU per call measured on 2026-11-29 (the 11.4 s wall of an earlier reading is the same parse under the machine's load) | one shared file per parse under the repository's git directory, every worktree of it reading the same parses: the same parse once cold, 0.27 s warm on this tree (2026-11-29) |
| the two build checks of a run (`testapp.needed`, `testnode.needed`) | each walked the run's imports once, twice per run | one shared walk (`testapp._test_texts`), pinned by `test_runner_overhead.py`; a run of files that cannot start a native binary asks cargo nothing |
| the files a worker runs, from the same store's 2026-11-29 records | one command per file, every command paying its fixed cost again; the same shape's 2-file sequential runs of 2026-11-26 to 28 read a median of 34.8 s (4 records) | one run of the files the rules place: 2 files median 13.3 s (123 records), 3 files 23.7 s (36), 4 files 32.0 s (26), 5 files 34.8 s (24), 8 files 57.4 s (8) - the run pays its files' seconds once, and reuse answers an unchanged file in about 2 s instead of 8 to 19 |

Nothing above is a test that got faster: no test was weakened, skipped or deleted, and the `all` tier a chosen run
uses holds every test of its files, `--slow` included. The pytest process itself still pays what `testphases`
prints - `scripts/testphases` warns on any run past 5 s of fixed overhead, as the limit in AGENTS.md asks. A run
whose selection is wider pays its own files' seconds, not new overhead.

CPU capacity defaults to the logical CPU count minus one, with a minimum of
one. `DEV_TEST_RESERVED_CORES` changes that reservation. This reserves capacity;
it does not pin execution to a particular efficiency core. `DEV_TEST_BUDGET`
sets an explicit owner override. The capacity does not change with the machine's load.
Existing active permits finish before new work enters. A run that waits for its first permit is told
how many permits are in use and `N run(s) ahead` with their labels; the seconds it waited are in its run record
and in the job status as `queued_s`, so a time limit on the run counts from the grant. The gate's
check scripts (`scripts/budgets` with ruff and pyright, the reference and coverage checks) run beside
the structure tests without a permit; they start at lower priority (`nice` +10) so they yield to
admitted tests. Load that is not ours (an editor's pyright server, a virtual machine, the window
server) is not admitted by this broker.

The supervisor admits pytest startup, then each worker's configuration and collection, and each
test's complete setup, call and teardown. Idle workers hold no CPU permits. A
long final test therefore leaves the remaining capacity available to other
suites. A worker pool retains enough workers to use freed capacity after another
suite finishes. Multi-threaded model and benchmark test files also acquire a heavy
lane before their CPU permit. The `slow` marker alone does not require a lane.
Thread-library defaults are one thread per test process; explicitly configured
thread settings remain effective.

Lease records are published as complete JSON on an already locked inode under
the scheduler mutex. Published updates retain that inode and run under the same
mutex. Readers skip malformed or incomplete records and retry on the next
admission pass. A queued lease restores a missing or replaced record while
retaining its original FIFO position and a live file lock.

Normal command waits report a changed queue state at most once per second,
or repeat unchanged status after twenty seconds. Short waits stay quiet.
Per-test RPC waits do not print into pytest's progress output; use the shared
status command to inspect their queue.

`python scripts/testslots.py status` reports active permits and waiting work, and names the
request that is first in line and why it is not running.
A queued minimum cannot exceed the configured capacity. Small requests can fill
a temporarily unusable gap until two of them have passed an older larger request or it has
waited 30 s (`DEV_TEST_BACKFILL_WAIT_S`), then it reserves the gap, so a wide head request waits for the
running work and not for the queue behind it. Wait limits raise an error;
they never disable admission. A command started
inside a live test permit fails promptly instead of queuing behind its parent.
Run an independent suite after the parent releases its permit.

A test's permit is taken before the test timer starts (`testslots_pytest.py` is the outermost wrapper of
`pytest_runtest_protocol`), so `pytest-timeout` counts only the time the test runs. The seconds a test waited are its
`admission_wait` property in the junit file and part of the `queued for CPU` total. A test whose wait reaches the wait limit
(`DEV_TEST_WAIT_S`) is skipped and listed under `not started` as `NOT STARTED, machine overloaded: waited N s for a permit`, and the
later tests of that process are listed the same way without waiting again. It is neither a failure nor a pass: a run in which
nothing failed ends with status 75, and a failure keeps status 1. A test that runs past its timeout fails with `test timed out after N s
running (the test timeout)`, followed by the seconds it waited for its permit.

Admission is one pass over the directory under its mutex, and a pass grants every request that fits, in
grant order. A request runs a pass when it arrives (unless the last pass left every worker busy), when it
releases its permit, and when it waits and no pass has run for 0.3 to 0.6 s (holders that died, aged
requests). A waiter reads only its own record: every 5 ms when the last pass put it among the first
`cap + 12` requests, every 100 ms otherwise, so three hundred waiters cost a few mutex acquisitions per
second. A dead holder's record is removed when it is first seen, at least every 0.25 s after, and before it
is given a grant. A wait for the mutex stops with a cancelled caller, and a release never does.

`python scripts/testslots.py pytest --want auto --min 1 --label NAME -- COMMAND`
supervises a pytest command that loads `-p testslots_pytest` (`scripts/test` also loads `-p testagentenv_pytest`, which clears the agent markers for every test) and uses
`DEV_TEST_WORKERS` as its worker ceiling. `{workers}` in a command argument is
replaced by that ceiling. `DEV_TEST_SLOTS_DIR` identifies the shared host broker.
The supervisor supplies `DEV_TEST_PYTEST_ENDPOINT`, `DEV_TEST_PYTEST_TOKEN`, and
`DEV_TEST_REMOTE_BROKER`; propagate those into a supervised container. The token
is private to that run and its admission endpoint closes when the run ends.

`--container` exposes the authenticated host endpoint to Docker through
`host.docker.internal`. Docker Desktop file locks do not coordinate with macOS
host locks, so container workers request host permits through this endpoint.
Native supervisors bind to loopback. The Linux runner installs dependencies
under one setup permit, releases it, then starts supervised pytest. Serial
execution through `scripts/test` uses `-n 1`. A directly supervised pytest command can use `-n 0`
to run without xdist workers.

On macOS, `scripts/test --confine` (or `DEV_TEST_CONFINE=1`) runs pytest under the Seatbelt
confinement kernel; without it the run follows the ordinary path and the isolation guards in
`tests/conftest.py`. The kernel constructs private startup home, state, cache and temporary
roots before collection and launches pytest through the maintained Seatbelt backend, which
denies every write outside the private scratch root. Source reads name tracked files
individually; dependency prefixes are read-only. The child receives only its authenticated
private Unix admission and descriptor-transfer endpoints. Fixtures that need more require
explicit pre-launch endpoint reservations, and the kernel accepts only reviewed gate files and
the nodes listed in `scripts/testkit/kernel_selectors.py`; other selectors fail before collection
rather than receiving loopback access. The human-floor terminal fixture uses a supervisor-owned
PTY bank through bounded authenticated operations on that endpoint. The kernel does not walk the
real state root: a canary file outside the scratch root and the profile's write denial carry
the isolation proof.

The supervisor pins stdout and stderr descriptors before the confined launch. Regular output
files and JUnit destinations must be owned, have one hard link, and stay outside protected
state by physical path and directory identity. Child output forwarding and JUnit promotion each
permit at most 16 MiB. Sockets, named FIFOs and unidentified device destinations are refused;
output writes have a five-second deadline per forwarded block. A failed preparation removes the
control and holder directories it created.

`scripts/test all --confine --artifact-output` creates fresh private console, JUnit and
evidence files. Confined output and supervisor diagnostics stay in that namespace; the caller
receives its location before collection. Private shadow Git metadata disables executable
configuration and filters. Tree hashing there uses raw source bytes, tracked deletions,
executable modes, symlinks and recorded gitlinks; repository `.git/info/exclude` and global
ignore configuration are not imported, and unsupported split or sparse indexes fail closed.

# The real state root is write-denied

Without `--confine`, `scripts/test` (and `scripts/testslots run`) still keep every test process from
writing under the real `~/.poolhouse` (`scripts/testwritedeny.py`), so a test that reaches for it gets
`EPERM` at the line that did it instead of failing the run afterwards ("real state root changed
during the run", which also names other agents' live writers the suite did not cause). On macOS the
pytest tree runs under `sandbox-exec` with an allow-default profile that denies `file-write*` under the
account's state and cache roots and every root the launching environment names (`POOLHOUSE_HOME`, `POOLHOUSE_CACHE` and each set `home.OVERRIDES` variable); a root that holds the checkout, the temporary directory or HOME is left out with a printed notice; on Linux under `bwrap` with the root
bound read-only, but only when a probe on a scratch directory shows both that it denies and that a
nested `bwrap` still starts. Windows and a host without either tool run unwrapped, and the
after-the-fact check alone applies, with a notice. `DEV_TEST_WRITE_DENY=0` turns it off for one run. The supervisor sets `DEV_TEST_WRITE_DENY=1` in a child only after it wrapped that child, and a value set by hand is never proof: a run already under a denial is recognised by effect (opening an existing file under the root for writing is refused), and `tests/test_real_state_write_denied.py` checks the same way, without creating or changing anything.

What it does not cover: the denial is a path rule on file writes. The Keychain (securityd, a Mach service), `launchctl`, `open` and `fleet.autostart` act through other processes and are not stopped; a hard link made outside the root to a file inside it lets a write through (measured by `test_a_hard_link_to_a_file_in_the_root_is_written_through_or_blocked_and_this_is_which`); and the listed modules below run undenied. The list is matched by path relative to `tests/`, not by file name.

A process that is already sandboxed cannot apply another `sandbox-exec` profile (measured: the call
fails with `sandbox_apply: Operation not permitted` unless the two profiles are identical). The test
modules that start `sandbox-exec` themselves are listed in `tests/seatbelt-modules.txt`, marked
`seatbelt` by `tests/conftest.py`, and a run that selects them is split in two: everything else under
the denial, then those modules beside it without, with the JUnit files merged. A module that fails with
that message under the denial belongs on the list (`tests/test_test_write_deny.py` fails when one that
names the Seatbelt backend is missing). A full `fast` run measured this way (macOS, 2026-10-09) showed
no other test writing the real root.

A test that tries the forbidden write leaves a "touched" note in the reuse store, so
`tests/test_real_state_write_denied.py` is never stored as reusable; it costs two seconds a run.

# Holder channel resources on macOS

Reviewed holder protocol nodes use three offline-prepared immutable fixture prefixes. The
supervisor verifies the reviewed manifest digest, complete file/link inventory and source
stamp, then copies the manifest into its private control directory before collection. One
fresh, private, short invocation namespace supplies TMPDIR and permits Unix bind, inbound and
outbound operations only inside that namespace. TCP stays denied.

## Scheduling: measured duration, shortest work first

Every run writes a duration history. The `testdurations` pytest plugin records the CPU and wall
seconds of each passing test, merges them under a file lock into `test-history/durations.json` in the
repository's common Git directory (shared by every worktree; `scripts/test` passes the path in
`DEV_TEST_HISTORY`), keeps an exponentially weighted value per test with a sample count (a sample is
clipped to three times the current value once three exist, so one loaded run barely moves it) and drops
tests whose file or definition is gone. A test's estimate is its CPU seconds, and at least a quarter of
its wall seconds. `scripts/test heavy` rewrites `tests/heavy-modules.txt` from this history.
Only measured durations decide a run's length: the `slow` and `heavy` labels (the marker and
`tests/heavy-modules.txt`) never enter the estimate or the class and must not bar a test from any
tier, cache or queue.

Before admission `scripts/test` estimates the run: the recorded seconds of the selected files and nodes,
summed per file without collecting, plus for each file with no record its test functions (counted in the source) at the
mean seconds of a recorded test with the slowest one percent left out, at most 30 s a file (30 s when nothing is recorded),
divided by the workers the broker would grant. Named files whose pass the test-reuse store would serve (a read-only lookup, no
claim) cost nothing; a reused file never runs, so the plugin records no duration for it, and a
selection of directories or nodes is estimated in full. It prints the estimate (`test: estimated 38 s`, or `estimated 42 min from 3,120
recorded tests`). An estimate of `DEV_TEST_BACKGROUND_S` (default 180) or more classes the run
`background`, below it `interactive`, whatever the tier name. With fewer than 50 recorded tests the
command shape decides: tiers `full`, `slow`, `record`, `all` or `fast` with no file or node selector,
and `--redteam` are background. `--background` forces the class; `quick` and `gate` are interactive. A background run prints one line saying why, its pytest
processes start at `nice` +10 (no change where `os.nice` is absent), and `testslots.py status` shows each
lease's class.

The estimate travels with the lease (`DEV_TEST_ESTIMATE_S`). Queued requests are granted shortest
estimated work first: the order key is the estimate minus the seconds waited, so a longer run arriving
at about the same time as a shorter one goes behind it and a long wait outweighs a large estimate. A
request that has waited `DEV_TEST_BACKGROUND_WAIT_S` (default 600) is granted ahead of the ordering.
A run asks for a permit for each test, so its waiting ages the run: a request is published with the
estimate counted for at most that bound, less the longest the run's requests have waited in a row (the
first permit's wait included, requests waiting side by side counted once). Shorter runs therefore pass
a long run for at most the bound in all, not once per test; after that its requests compete by their
own wait, and a short run that has waited longer than its own estimate still goes ahead of them.
A run takes every worker that is free (or its `--want`, when given): no class and no queued run holds
another to a share of the budget, and the queue order prevents starvation. Nothing is held or delayed to
a time of day. While a lease written by older code (`version` below 2) is live, every lease keeps
arrival order.

Each `scripts/test` run keeps a run record in the slots directory (`*.run`: class, estimate, workers
wanted and granted, enqueue and start time). `testqueue.forecast(runs, budget, now)` (module
`scripts/testqueue.py`) returns for each run its position among queued runs under the real ordering,
the count and estimated work ahead, and an estimated start time from the remaining estimate of the
running runs plus the work ahead; `testslots.py status` prints these per queued run.

## CI shards

The CI `shards` job runs the test files as eight jobs. `scripts/ci_shards.py list --shards 8 --index N`
prints the files of job N: every file under `tests/` goes to the job with the least recorded time so far,
longest first, from the seconds per file in `tests/ci-durations.json` (a file with no record takes the
median). Each job runs its files with `--slow --timeout=120 --junitxml=junit.xml` and uploads the junit file
whether the tests passed or not; a test that needs longer carries `@pytest.mark.timeout(N)`. The check the
repository requires, `test (ubuntu-latest, 3.13, --slow)`, is the job that waits for every shard. The next
Python runs the same shards on the nightly schedule only.

The experimental layer's test files (every file that imports a package of the `experimental` layer in
`tests/test_layers.py`) are shards like any other: they run on pull requests, on `main` and nightly, on both
Pythons nightly, and no shard skips them. `tests/test_experimental_tests_run_in_ci.py` derives the list from that
layer, fails when a package has no test file or a file is in no shard, and fails when the shards job
excludes a file with `--ignore`, `--deselect`, `-k` or `-m`. Locally they run like any file:
`scripts/test all tests/test_graph_bench.py`.

`scripts/ci_shards.py record --junit junit-*.xml` rewrites the durations file from the junit files of a
CI run (the mean over the files that ran it), and `record --history` from the per-test history above.
`scripts/ci_shards.py summary --shards 8` prints each job's total and the longest file.

## Rust builds in tests

The tests that run `cargo test` (`tests/native_cargo.py`, `test_native_authority_*.py`, `test_phone_native_governance.py`) get a
staged copy of `app/` and a target folder from `testnode.shared_build`: the copy sits at a fixed path under
`~/.cache/test-cargo/workspaces/<key of the sources and compiler>/app`, rewritten only where a file differs, and the target
folder `~/.cache/test-cargo/targets/<key of Cargo.lock and compiler>` is shared by every run with the same lock file and compiler,
so registry dependencies remain shared. Each staged source snapshot has a fixed compiler wrapper whose path enters Cargo's workspace artifact hash; returning to an older snapshot cannot reuse a newer snapshot's workspace executable (`DEV_TEST_CARGO_DIR` names another
folder). A source snapshot that has never been built costs the workspace crates and their test targets, not the registry
dependencies; a Cargo.lock or compiler that has never been built costs everything. Measured on the 49 targets of
`tests/test_governed_grants_native.py` at load 20 on a 16-core machine: a snapshot new to a warm target folder took 77 s with
`CARGO_BUILD_JOBS=1` and 38 s with 4; a target folder new as well took 116 s and 40 s.

`tests/native_cargo.py` therefore compiles in two steps. `NodeUnits.prepare` builds every target a module names in `NATIVE_TARGETS` (`testunits.LIB` for the library's unit tests) or
its tests are parametrized on in one `cargo test --no-run` call at a quarter of the cores (`testunits.build`), in the module's
`native_targets_built` fixture; a test that uses it carries `@pytest.mark.timeout(N, func_only=True)`, so N counts the run and
the build has its own deadline (`testnode.BUILD_TIMEOUT_S`). `run_targets` then runs the executables cargo reported, in the
package folder, and never asks cargo again: a run no longer waits behind another cargo's lock on the shared target folder or
walks its fingerprints. The folder is outside every checkout and outside `~/.poolhouse` and `~/.cache/poolhouse`, which a test may not write;
the reuse plugin counts it as a place a test may write because it holds only what the sources say. Folders idle for three days
are removed. Cargo's own lock on the target folder serialises two runs that build at once.

## Fixed cost of a scoped run

Measured 2026-10-19 on a 16-core macOS machine at load 32 with
`scripts/test all tests/test_test_time.py tests/test_testclass.py tests/test_testorder.py --no-reuse`: a `cProfile` of the detached
job process with a timestamp around each stage of `main`, run against an empty private broker directory (`DEV_TEST_SLOTS_DIR`,
`DEV_TEST_BUDGET=15`, so the queue wait left is the protocol's) and against the shared broker, whose permit table was sampled every
50 ms while the run waited. The reuse store held 2,988 import facts.

| stage | seconds |
| --- | --- |
| follower process: imports, argument parse, job record | 0.8 |
| job process: imports | 0.35 |
| job process: argument parse (validation and classification) | 0.9 before, 0.6 after |
| job process: node-needed check (`testnode.needed`) | 2.4 to 3.3 before, 0.3 after |
| four tree hashes | 0.3 |
| pytest process start, plugin load, conftest import, collection | 1.1 to 1.4 |
| first-test setup (session fixtures, two walks of the real state root, about 4,000 files) | 0.6 to 0.8 |
| per-test autouse fixtures | about 0.025 each |
| reuse recording after pytest | 0.65 |
| queue wait, empty broker | 0.1 for the whole run |
| queue wait, shared broker at budget 7 of 15 | 2 to 12 for the whole run |
| `python packaging/build.py` (hatchling cached) | 4.5 per input digest per checkout |

On the shared broker no permit was free during 85 percent of the sampled waiting (the load rule had halved the budget to 7), and
the grant latency of the head of the queue after a release was 17 ms with no other request waiting and 80 ms with 60 waiting, so the
wait is the machine's. What a run controls is how many leases it takes: a worker holds one for its bootstrap and collection, and every
test takes one. A built wheel is stamped with the commit and the checkout it was built from, so it is not shared between checkouts.
