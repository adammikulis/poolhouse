# Shared test execution

> **Replaced by the test runner design.** The fixed numbers this note describes as current (a 30 s backfill wait, a sample clipped to three times the value, an unrecorded test at 30 s, a background class at 180 s, aging at 600 s, a build deadline and a three-day folder age, the reserved core) are replaced by measured or
> project-set values in the migration of `docs/design-test-runner.md` (full text: `git show ac0639291:docs/design-test-runner.md`) (section 15 and migration steps 1 to 11); until that step lands
> they are what the code does, and none is to be copied into new code.

Run tests with `poolhouse test fast`, `full`, `slow`, `all`, or `quick`.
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
The phase line `poolhouse test` prints splits a run into collection, session setup, tests, teardown and the
seconds workers waited for CPU permits (`queued for CPU`); the queue wait is the machine's, so only the rest is the fixed overhead
that the warning measures.
Every checkout shares the same admission broker.

Agents run affected tests for their own changes: explicit file selectors, any number of them. The main agent
coordinates shared structural and security gates once per consolidated integration batch before publication.
The full suite is GitHub's job: the `ci` workflow runs it on pull requests into `main`, on `main` and nightly (docs/landing.md, "The CI run"), and an agent never runs one.
For an agent (`CLAUDECODE`, `POOLHOUSE_AGENT`, `POOLHOUSE_NONINTERACTIVE` or a Codex session set) `poolhouse test`
refuses, before anything is queued, the `fast`, `full`, `slow` and `all` tiers that name no test file, and any run that names
every test file (directories count as the test files under them); the broker (`scripts/testslots_runner.py`) admits no agent
pytest run that names every test file; `quick` and `gate` stay allowed. The refusal reads `the whole suite runs on a schedule
and on pull requests; name the test files your change affects`. A person's terminal sets none of the
markers and is never refused. The main agent owns `quick`; workers use explicit affected selectors.

`poolhouse test <tier>` runs as a background job that the command follows: `submit` prints the job id
and returns, `status`, `wait`, `result` and `stop` act on it, and Ctrl-C on a followed run
stops its job. Jobs use the admission below and are owned by the submitting workspace agent,
which `scripts/testslots.py status` shows beside each lease. A run that names test files reuses
earlier passes of unchanged files and says so per file ([test-reuse.md](test-reuse.md)).

## `poolhouse test init|check|list`: a project describes its tests

A repository describes its tests to the runner in one file, `testfarm.toml` (`docs/design-test-runner.md` is the design; schema 1). It gives
a LIST command that prints the test ids, a RUN template that runs a subset of ids, and optionally which files each id depends on.
`poolhouse test init` writes a file to fill in and never overwrites one. `poolhouse test check` validates the file and runs LIST;
`poolhouse test list [SELECTOR...] [--root DIR] [--json]` prints the units. `ph.test.config(root)` and `ph.test.units(root, select)` are the same for a program. The project root is the first directory at or above the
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
has exited, whether the run was killed or ended. The Rust node itself has no parent watch, so a supervisor killed with `SIGKILL` may leave its node running.

## Jobs: following and stopping

A run that `poolhouse test` starts in the foreground is a job: a detached supervisor records its status and the caller shows its log.
A queued or running job with the same arguments and the same tree hash (the git tree of everything not ignored, hashed only when a
live job has the same arguments) is followed instead of started again: the caller prints `following job X, same tree and selectors`,
`poolhouse test status` shows `followers N`, and a follower's Ctrl-C leaves the job running for the others; the last follower's stop
stops it, and a job whose followers have all gone stops itself. A stopped, failed or finished job is never followed, and a job whose
tree is not recorded is never followed. A run that joined a job and finds its checkout changed when the job passed is told so and
exits 4.

`poolhouse test stop JOB` stops the job for every follower. The job is recorded `stopping` first, so no run joins it, and its runner
gets SIGTERM and then SIGKILL for its process group; the job is recorded `stopped` once the runner has ended, and goes back to its
earlier state when it has not. A job left `stopping` for ten seconds is stopped again by the next stop.

## Fixed overhead

A run's fixed overhead is its collection, session setup and teardown, the three phases `testphases` prints; the calls
between workers are not part of it, so an uneven share of slow tests does not read as overhead. The limit is 5 s (AGENTS.md).
`tests/test_runner_overhead.py` bounds the CPU seconds the runner takes to start and one pytest process takes to start and
collect, because CPU time holds on a busy machine where wall time does not. Measured 2026-10-16 on a 16-core machine at load
about 35: a one-file run took 17 s wall, 6.3 s of it inside pytest. Contributors found and removed: the `langsmith` pytest
plugin imported by every pytest process (`testcommand.UNUSED_PLUGINS`), the hook installer that `tests/conftest.py` ran in
every xdist worker (now `tests/git_hooks.py`, once, by the controller, and a machine-local wrapper counts as installed), and a
second selector validation in the job process.

CPU capacity defaults to the logical CPU count minus two, with a minimum of
one, for all agents together. `DEV_TEST_RESERVED_CORES` changes that reservation. This reserves capacity;
it does not pin execution to a particular efficiency core. `DEV_TEST_BUDGET` can only lower the budget of the
machine-wide broker folder (a private folder takes any value).

The budget is in processor cores, and counts what a permit's whole process tree uses: the test, and every compiler, browser
or emulator it starts, one whose parent has gone included (`scripts/testcores.py`, `scripts/testplan.py`). The meter that
measures memory reads each tree's processor time about every second. A permit counts for what it is expected to use (one
core, or for a test file that has been measured higher the mean of its last eight peaks, in `cores.json` beside the leases)
until it has been held for 10 s, then for what it is measured to use, a quarter of a core at least. A new permit is given
only while that sum stays within the budget, so a run that turns out heavier holds back new admissions; running work is
never stopped or paused. With nothing running a request is admitted however heavy it was measured, so a very heavy test
runs, alone. What other programs use beyond the reserved cores is taken from the machine-wide budget, never more than
three quarters of it (`DEV_TEST_OTHER_CORES` states the figure instead). `scripts/testslots.py status` and `poolhouse test
status` show the cores in use against the budget and for each run. macOS and Windows do not report the processor time of
processes that have already exited, so a child shorter than a second is missed from its test's figure there; it is still
in the computer's load.

Memory is admitted too (`scripts/testmemory.py`). A permit is granted when the measured room covers what its work is
expected to use: the room is the memory the machine can still give (Windows: the smaller of free physical memory and free
commit; Linux: `MemAvailable`; macOS: free memory, halved under warning pressure and none under critical pressure; one
implementation, `poolhouse.hub.memory.headroom`) less a reserve (`DEV_TEST_MEMORY_RESERVE_MB`, default the larger of 2 GiB
and a thirty-second of what is installed) and less what the running permits are still expected to grow by. What a permit is
expected to use is the largest of the last eight peaks measured for that kind of work (a test file, a collection, a run's
coordinator, a build) in `memory.json` beside the leases, shared by every checkout; only work never measured takes a stated
default. Each granted permit's process tree is measured about every second while it runs. Nothing is refused: a request whose
role (coordinator, test, build) has nothing running is granted whatever the memory, so one job always runs on an idle machine
and a running run is never stalled behind one that cannot start. A request that waits says why, with the figure that limits
it, in its queued line, in `scripts/testslots.py status` and in the wait-limit error. The pool of workers a run starts is cut
to what the room holds. Cargo builds started by the repo's scripts get `CARGO_BUILD_JOBS` equal to the permits they were
granted (a quarter of the cores asked for), and the Android build's Gradle `--max-workers` is its grant. A cargo build a
test starts runs on the test's one permit, so it gets `CARGO_BUILD_JOBS=1`, and one under `testslots.py run` gets the permits
that command holds.

Everything a run starts has low CPU priority, whatever its class: `poolhouse test`, the gate and `testslots.py run` lower
themselves (`nice` 10; the below-normal priority class on Windows), and tests, builds and browsers inherit it
(`testslots_policy.lower_priority`). It costs nothing on an idle machine. macOS background QoS (`taskpolicy -b`) is not
used: it kept a 0.17 s single-thread probe on the efficiency cores for 5.0 s.

A process the broker saw below a lease holder that has since died is ended, by the start time it was seen with and never by
its name: the next waiting request, `scripts/testslots.py status` or a run's start does it, and the queue doctor ends the job
whose runner is gone (also a job with no owner, and a stopping one).
Existing active permits finish before new work enters. A run that waits for its first permit is told
how many permits are in use and `N run(s) ahead` with their labels; the seconds it waited are in its run record
and in the job status as `queued_s`, so a time limit on the run counts from the grant. The gate's
check scripts (`scripts/budgets` with ruff and pyright, the reference and coverage checks) run beside
the structure tests without a permit. Load that is not ours (an editor's pyright server, a virtual machine, the window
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
supervises a pytest command that loads `-p testslots_pytest` (`poolhouse test` also loads `-p testagentenv_pytest`, which clears the agent markers for every test) and uses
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
execution through `poolhouse test` uses `-n 1`. A directly supervised pytest command can use `-n 0`
to run without xdist workers.

On macOS, `poolhouse test --confine` (or `DEV_TEST_CONFINE=1`) runs pytest under the Seatbelt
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

`poolhouse test all --confine --artifact-output` creates fresh private console, JUnit and
evidence files. Confined output and supervisor diagnostics stay in that namespace; the caller
receives its location before collection. Private shadow Git metadata disables executable
configuration and filters. Tree hashing there uses raw source bytes, tracked deletions,
executable modes, symlinks and recorded gitlinks; repository `.git/info/exclude` and global
ignore configuration are not imported, and unsupported split or sparse indexes fail closed.

# The real state root is write-denied

Without `--confine`, `poolhouse test` (and `scripts/testslots run`) still keep every test process from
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
repository's common Git directory (shared by every worktree; `poolhouse test` passes the path in
`DEV_TEST_HISTORY`), keeps an exponentially weighted value per test with a sample count (a sample is
clipped to three times the current value once three exist, so one loaded run barely moves it) and drops
tests whose file or definition is gone. A test's estimate is its CPU seconds, and at least a quarter of
its wall seconds. `poolhouse test heavy` rewrites `tests/heavy-modules.txt` from this history.
Only measured durations decide a run's length: the `slow` and `heavy` labels (the marker and
`tests/heavy-modules.txt`) never enter the estimate or the class and must not bar a test from any
tier, cache or queue.

Before admission `poolhouse test` estimates the run: the recorded seconds of the selected files and nodes,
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

Each `poolhouse test` run keeps a run record in the slots directory (`*.run`: class, estimate, workers
wanted and granted, enqueue and start time). `testqueue.forecast(runs, budget, now)` (module
`scripts/testqueue.py`) returns for each run its position among queued runs under the real ordering,
the count and estimated work ahead, and an estimated start time from the remaining estimate of the
running runs plus the work ahead; `testslots.py status` prints these per queued run.

## CI shards

The CI `shards` job runs the test files as eight jobs. `scripts/ci_shards.py list --shards 8 --index N`
prints the files of job N: every file under `tests/` goes to the job with the least recorded time so far,
longest first, from the seconds per file in `tests/ci-durations.json` (a file with no record takes the
median). The division is `poolhouse.fleet.shard_split.split`, the same one `poolhouse test TIER --on all --split` uses over the pool's
devices, from the same file; that is the only durations file, and a split run does not write it. Each job runs its files with `--slow --timeout=120 --junitxml=junit.xml` and uploads the junit file
whether the tests passed or not; a test that needs longer carries `@pytest.mark.timeout(N)`. The check the
repository requires, `test (ubuntu-latest, 3.13, --slow)`, is the job that waits for every shard. The next
Python runs the same shards on the nightly schedule only.

The experimental layer's test files (every file that imports a package of the `experimental` layer in
`tests/test_layers.py`) are shards like any other: they run on pull requests, on `main` and nightly, on both
Pythons nightly, and no shard skips them. `tests/test_experimental_tests_run_in_ci.py` derives the list from that
layer, fails when a package has no test file or a file is in no shard, and fails when the shards job
excludes a file with `--ignore`, `--deselect`, `-k` or `-m`. Locally they run like any file:
`poolhouse test all tests/test_graph_bench.py`.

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
its tests are parametrized on in one `cargo test --no-run` call at the job count of its permit (`testunits.build`), in the module's
`native_targets_built` fixture; a test that uses it carries `@pytest.mark.timeout(N, func_only=True)`, so N counts the run and
the build has its own deadline (`testnode.BUILD_TIMEOUT_S`). `run_targets` then runs the executables cargo reported, in the
package folder, and never asks cargo again: a run no longer waits behind another cargo's lock on the shared target folder or
walks its fingerprints. The folder is outside every checkout and outside `~/.poolhouse` and `~/.cache/poolhouse`, which a test may not write;
the reuse plugin counts it as a place a test may write because it holds only what the sources say. Folders idle for three days
are removed. Cargo's own lock on the target folder serialises two runs that build at once.

## Fixed cost of a scoped run

Measured 2026-10-19 on a 16-core macOS machine at load 32 with
`poolhouse test all tests/test_test_time.py tests/test_testclass.py tests/test_testorder.py --no-reuse`: a `cProfile` of the detached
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

## Limits on one run

A change that reaches more than 150 test files runs only those that cover it (`quick` and the pre-push check): the changed tests,
those that import or name a changed file, those a rule picks because they read it (the command reference, the variable and word
scans, the candidate build, a budget file's readers, run-time imports), the hook tests where a hook reaches it, those named after
it and the tree-wide guards.
Every one of those runs, however many, so none is lost to where its name sorts; the run names what was left out, and
`poolhouse test all tests/<file>.py` runs any of them. Outside CI
no selection picks a test that changes the real device it runs on. A parallel run that reports nothing for 5 minutes with no test
running and no worker waiting for permits, or 45 minutes with one, ends itself and names it (`scripts/teststall.py`).
