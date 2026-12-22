# The test suite

Nothing here reaches the Hub, or reads or writes anything under `~/.poolhouse`, `~/.cache` or a real
home directory, apart from the one deliberate exception: the real-model tests (*Real models* below) serve
a real model on this machine's own llama-server and GPU under a lease, read the Hugging Face cache for
their pinned files, and run only with `--real-model`. See *Nothing reads the machine* below for how the
rest is enforced rather than remembered. Every person, company and place is invented.

## Running them

One command per tier, `poolhouse test <tier>`; `-n N` sets a worker ceiling (default 0: an automatic pool up to what the broker grants; `-n 1` is sequential) and any other
argument goes to pytest. Each run queues for them in the machine-wide budget
(`scripts/testslots.py`; `python scripts/testslots.py status`) and uses what it is granted, so
run the tiers, not a bare `pytest -n N`. `DEV_TEST_BUDGET` sets the budget (default logical CPU count minus one). Agents must not disable the queue with `DEV_TEST_SLOTS=off`.

[AGENTS.md](../AGENTS.md#scoped-merge-gates-and-background-verification) defines when checks run. Agents test their own changed behavior. The main agent runs shared
structural/security gates once per consolidated integration batch, handles full end-to-end
checks and background suites, including the Linux run on the WSL device.

| tier | what runs | when |
| --- | --- | --- |
| `quick` | the tests the change reaches (below) | when relevant changed behavior needs verification |
| `fast` | every test not marked `slow` or `heavy`, and not the four that import mlx while collecting | when broader affected coverage is justified |
| `full` | every test not marked `slow` | a person's terminal; an agent is refused (GitHub runs the suite) |
| `slow` | only the tests marked `slow` | after touching packaging, the page or the fleet |
| `all` | everything, `--slow` included | CI, or explicit affected selectors (an agent: 1 to 30 files) |

```sh
poolhouse test quick --explain      # which file selects which test file; runs nothing
poolhouse test fast -n 2            # while a bench has the GPU
poolhouse test all tests/<affected-file>.py -n 1   # brokered sequential reproduction
poolhouse test full --durations=0 --durations-min=1.8    # a person's terminal: timing of the whole suite
```

A run that names test files prints `ran` or `reused from <run id>` for each file and counts both;
`--no-reuse` executes every file, and tier, `gate` and `quick` runs always execute. A tier is a
background job: `poolhouse test submit all tests/<file>.py` prints a job id for `status`, `wait`,
`result`, `cancel` and `subscribe`. Keys, what is never reused and the limits are in
[docs/test-reuse.md](../docs/test-reuse.md).

Every run records how long each passing test takes (`scripts/testdurations.py`). `poolhouse test`
estimates the run from that history before admission, prints the estimate, and classes it `background`
at 180 s or more (`DEV_TEST_BACKGROUND_S`), `interactive` below. The broker grants the shortest
estimated work first and runs long runs at lower CPU priority (`docs/test-execution.md`, *Scheduling*).
`--background` forces the class. The `slow` and `heavy` labels never enter the estimate or the class;
only measured durations do.

Use the workers granted by the maintained broker. Coordinate test concurrency with active
benchmarks; do not reserve a fixed worker pool or bypass shared admission.

### How `quick` chooses

The main agent owns `quick`, including cold-map recording and fallbacks that can start full
runs. Workers use explicit affected selectors for their own changes.

It diffs the working tree against the merge-base with the development branch (`--base` to change
it) and runs the test files **the import graph** (`scripts/affected.py`) reaches: every test file
that imports a changed module directly, counting imports inside functions and a module named in a
string (`-m poolhouse.x`, `import_module`). `--explain` prints each file and what selects it, and
runs nothing.

Where only a test helper (a `tests/*.py` that is not a test file) leads from a changed path to a test
file, the file runs only if it writes a name the change reaches: a changed definition of the helper, or
a definition that uses it (`scripts/affected_symbols.py`; `tests/test_affected_names.py`). For a changed
source module behind a helper that means a definition of the helper that uses what it imports from the
module, and only when the change stays inside function bodies. Every test behind the helper runs when
names cannot say: a statement that runs on import, an autouse fixture, a pytest hook, a decorator that
may register, a helper handed on as a value or star-imported, or no base text to compare with. A test that
imports a changed source module itself always runs.

It never widens to the whole suite, which runs only for a release, on GitHub. A changed path that
no rule can place (`pyproject.toml`, `tests/conftest.py`, a file no test names, a deleted module) is
printed with why, and the tree-wide guards run with whatever else was selected.

Three cases are narrower (`scripts/affected_rules.py`; `tests/test_affected_scripts.py` pins them
and replays recent commits). A changed **script** (`scripts/<name>.py`, an extensionless one such
as `poolhouse test`, or one in `scripts/hooks/`) selects every test file that imports it, names
`scripts/<name>` in a string or command line, builds its path from the bare name, or reaches it
through another script or a `tests/` helper that does, plus the tests that enumerate `scripts/`.
A script that `tests/conftest.py` imports, or a `-p` plugin of `poolhouse test` or what the plugin
imports (`testslots.py` and its modules, `testdurations.py`, `testphases.py`), runs in every test
session and counts as a path no rule can place. A changed **`budgets.json`** selects the
budget tests, the tests that name it and the tests of the scripts that open it. A **generated file**
(`docs/redteam/coverage.json`, `docs/commands.md`) selects the tests that name it or run its
generator; the gate (`poolhouse test gate`) re-checks the file itself.

`quick` adds the cheap tree-wide checks (`test_layers`, `test_wiring`, the conftest and isolation
guards) to every selection and leaves out the slow ones (`test_budgets`, `test_gates_*`,
`test_no_data_files`): the pre-commit hook runs the budgets, and `full` and `all` run all
of them. `tests/test_quick_select.py` pins the selection rules, and `scripts/mutation-check-quick`
mutates a function in each module named and reports any mutation `quick` let through that a
test would have caught (run it in a throwaway worktree).

### `heavy`

`tests/heavy-modules.txt` lists the modules that cost the most; `conftest.py` marks them
`heavy`. `poolhouse test heavy` rewrites the list from the recorded test durations.
Labels schedule, they never block: `heavy` and `slow` order and place a run, and never stop a file's result from being cached or reused.

## What is slow, and why

`@pytest.mark.slow` means the cost is a browser, a subprocess, a wheel build or a real network
timeout — something over about two seconds *every* time, rather than a one-off import or model
load that the first test in a worker happens to be charged for. Dropping them takes the wall
clock from about 145 s to about 109 s on four workers.

| where | what it costs |
| --- | --- |
| `test_graph_page.py`, `test_graph_page_views.py` (whole modules) | launches headless Chromium and drives a real page |
| `test_fleet_discovery.py` (whole module) | real UDP on a real interface and a real daemon subprocess |
| `test_fleet_join.py`, `test_fleet_daemon.py`, `test_fleet_serving.py` | health and beacon deadlines waited out for real |
| `test_no_real_names.py` (the two wrapper tests) | runs the commit hook through `sh`; the in-process `check()` tests are fast and stay in |
| `test_packaging.py`, `test_fleet_environment.py` | builds a wheel |

`test_packaging_install_runs.py` (slow) builds what it needs from the checkout: the Poolhouse wheel through
`packaging/build.py` (hatchling, from the local pip cache or the index) and a stand-in wheelhouse of the
extras plus every unconditional requirement read from the built wheel's metadata, then installs with
`--no-index`. The Windows-installer tests need `pwsh` (skipped with that reason when it is absent). Nothing
else is a prerequisite once hatchling is cached.

Two costs are *not* marked, because marking them would move the cost rather than remove it:

- `test_graph_thread.py::long_thread` — a module-scoped fixture that builds a two-hundred-turn
  conversation once (~5 s) and is then read by five tests. Marking those five would drop real
  recall coverage from the fast subset to save five seconds, once.
- The first `presidio` test in a worker (`test_no_real_names.py`, `test_redact.py`) pays for
  loading the analyser. Marking it slow just charges the next test instead.

## Nothing reads the machine

`conftest.py` has one autouse, suite-wide fixture, `_no_machine_state`. Every test gets it, so
a test that forgets cannot reach any of these:

- `POOLHOUSE_HOME` points the whole state root at an empty directory under the test's own
  `tmp_path`, which moves the runs store, the fit and profile records, the job files and
  every other home at once. The runs store is where an evening of measuring lives; a test
  that read it would pass or fail on what the laptop had been doing.
- `bench.progress.serving_lines` and `bench.progress.results_since` — what is serving on this machine
  right now, and what the last job kept — answer empty.
- Every variable that moves one corner back out of the state root
  (`POOLHOUSE_BENCH_HOME`, `POOLHOUSE_INGEST_HOME`, `POOLHOUSE_FIT_FILE`, `POOLHOUSE_PROFILES_FILE`
  and the rest) is *deleted*, along with `POOLHOUSE_BENCH_CEILING`, `POOLHOUSE_BENCH_TRACE`,
  `POOLHOUSE_LLAMA_BUILD`, `POOLHOUSE_SEARCH` and `POOLHOUSE_TRAIN_CEILING`, so a shell that
  exports one cannot change a result.

A test that means to exercise one of these overrides it with its own `monkeypatch.setenv`
or `monkeypatch.setattr`, which runs after the autouse fixture and is undone with it.

What still reads the real machine, on purpose:

- `test_gguf.py` compares the shipped `source_dirs()` against `Path.home() / ".unsloth"`, which
  is the value under test — it asserts what the default *is*, and never opens the path.
- `test_web.py`'s one live search is marked `live_net` and skipped unless `POOLHOUSE_LIVE_NET=1`.
- `test_fleet_install.py` asserts the `HF_HOME` an installer *writes* into a plist or unit
  file. It composes a path from a home directory; it does not read one.
- `test_serve_build.py` runs a real (tiny, hand-written) executable and real `strings` against
  fake dylibs, all inside `tmp_path`; the packaging tests build real wheels there. Neither
  compiles anything or reaches the network.

## Live services

No test reaches a paid or quota-limited API (Anthropic, OpenAI, any cloud model) or a public
endpoint on its own. A test that has to is marked `live_api` or `live_net`, and conftest skips it
unless `POOLHOUSE_LIVE_API=1` or `POOLHOUSE_LIVE_NET=1` is set. A key or login in the environment
switches nothing on, and `conftest.py` deletes the credential variables (`live.CREDENTIALS`) from
every test's environment. An autouse fixture refuses every other test a connection or a name
lookup beyond loopback, the LAN and link-local addresses; the test fails and names the call site.
`test_no_live_calls.py` also fails on an unmarked import of a paid SDK, a read of a credential
variable, or a spawn of the `claude` command anywhere under `tests/`. Local models served through
the broker are not remote services and are untouched by all of this.

## Real models

A test of what a model says, decides, ranks or calls runs a real one: no stand-in, no canned answer
(AGENTS.md, "Never a fake model"). `tests/real_model.py` is the one way in. A test marks its module
`pytest.mark.real_model`, names the plugin (`pytest_plugins = ["real_model"]`) and asks the `real` fixture for a
use:

```python
def test_it(real):
    with real.serving("embedding") as served:      # a real llama-server, leased through the broker
        vectors = embed([...], base_url=served.url)
```

`real.serving(use)` takes the lease the normal way (`ServerManager` under the session node's lease table) and
`real.leased(use)` the guard's own (`guard.native.Leased`); neither starts a server by hand. Each use pins the
smallest file that can do the job:

| use | model | size |
| --- | --- | --- |
| `chat`, `decide` | granite-4.0-h-350m Q4_K_M (shape assertions only: it is weak) | 0.2 GB |
| `judge`, `tool_calling` | Qwen3-4B-Instruct-2507 Q4_K_M (when the answer has to be right) | 2.5 GB |
| `embedding` | embeddinggemma-2 Q8_0 | 0.3 GB |
| `rerank` | Qwen3-Reranker-0.6B Q8_0 | 0.6 GB |
| `vision` | Qwen3-VL-2B-Instruct Q4_K_M and its projector | 1.9 GB |
| `other` | Qwen3Guard-Gen-0.6B Q4_K_M, a second model to tell two apart | 0.5 GB |

**Nothing here skips.** A missing model, a missing llama-server, another model already on the compute, or a machine
without the GPU a test needs fails that test and says so: `REAL MODEL MISSING: ... fetch it once: poolhouse models
fetch hf:<owner>/<repo>/<file>`, `LLAMA-SERVER MISSING ... poolhouse serve llama-cpp update`, `COMPUTE BUSY`,
`NO GPU`. A file of the wrong size (a partial download) fails the same way. The files are looked for in the
Hugging Face cache (`HF_HUB_CACHE`, `HF_HOME`, else `~/.cache/huggingface/hub`) and only read.
`POOLHOUSE_TEST_GGUF` names another file for `chat`; `POOLHOUSE_TEST_LLAMA_SERVER` names another binary. The
real home is read for these and never written (the suite's own check still fails the run if it is).

Real-model tests are left out unless `--real-model` is given, as slow ones are left out without `--slow`:

```sh
poolhouse test all tests/test_serve_real_llama.py --real-model     # this machine, with the models fetched
poolhouse test all tests/test_real_model_uses.py --real-model      # each use, driven with its real model
```

A named file whose every test is marked `real_model` is refused before admission when `--real-model` is missing,
so a run never reports nothing for a test that was asked for. Such a file is never served from the reuse store
(the marker bars it: its result depends on the models and the binary on this machine). `test_real_model_harness.py`
runs in every tier and needs no model: it points the harness at an empty hub, a bare `PATH`, a busy machine and a
machine without a GPU, and checks each one fails the test and names the fix.

GitHub's hosted runners have no GPU and none of these models, so the `--slow` shards leave the real-model tests
out; the `real-model` job in `.github/workflows/ci.yml` (nightly and on demand, one serial run) fetches the small
models into a cached Hugging Face folder, installs a llama-server and runs them with `--real-model`.

## The real keystore

No test reads, writes or prompts for an item in the real OS keystore (macOS Keychain), an
administrator password dialog or the `security` tool. This is structural, not remembered: the code
(`poolhouse.real_machine`) allows them only to the installed software (this code installed under
`~/.poolhouse/runtimes`) on the account's own `~/.poolhouse`, never in a test run, and no variable,
argument or file turns that on, so a child, a script or a rig process that forgot a flag still finds
the keystore unavailable. In process `tests/conftest.py` also refuses the real backends and fails the
test that resolves one (`tests/test_real_machine.py` checks both, and scans `src` for a new
`osascript`, `security` or administrator-privileges call outside the reviewed list). A test child that needs a working keystore sets
`PYTHON_KEYRING_BACKEND=onboard_support.FileKeyring` and `POOLHOUSE_TEST_KEYRING=<file>` (see
`tests/onboard_support.py`) and puts `tests` on its `PYTHONPATH`; a test that spawns a child with
an environment built from scratch must do the same. A test that stripped the agent markers
(`CLAUDECODE`, `POOLHOUSE_NONINTERACTIVE`) to look like a person at a screen is the most likely to
reach the keystore: give it the file keyring. Nothing in the repo pops a dialog for a hold: a sentinel hold ends by itself
(`Sentinel.resolve_holds`), and `tests/test_sentinel_automatic_holds.py` fails if one opens.

## Attack runs against a served model

`poolhouse.testing.verdicts` is what a model-backed red-team, canary or guard-eval run uses to
avoid repeating itself. Attacks still go to the model one at a time through the broker.

- **`run(attacks, execute, Subject(model_hash, guard_version))`** serves a *passing* verdict from
  `$POOLHOUSE_CACHE/verdicts/attacks/` while its key is unchanged: the hash of the model file
  (`model_hash`, read once per file version), the attack id, the guard or prompt version, and the
  bytes of every module or file in `Attack.surfaces`. Editing a guard, a prompt, a surface or
  swapping the model changes the key, so the attack runs again and a regression shows. A failing
  verdict is never served; `use_cache=False` (the runner's `--no-cache`) runs everything and
  records nothing.
- **`sample(attacks, fraction=0.1, seed=..., changed=...)`** is the quick mode: a seeded tenth plus
  every attack in a class (`Attack.klass`) with an attack that touches a changed file. The full
  sweep is the nightly and release command.
- **`Limits(max_tokens, stop, thinking=False, cache_prompt=True).body(base)`** is the request a run
  sends: few tokens, thinking off, the prompt prefix kept warm so only the attack text is
  processed, and the canary as a stop string so generation ends at the objective.

`test_verdicts.py` runs the real Bash guard as the attack target: it breaks a copy of the guard
and checks the cached run reports the regression.

## The shared fakes, in `conftest.py`

Import them like the tests already do: `from tests.kit.gguf import write_gguf`.

| name | what it is |
| --- | --- |
| `server` (fixture) | a real `http.server` on a free port with a caller-supplied handler; closes the socket as well as stopping the thread |
| `json_reply` | the `(status, body)` pair such a handler answers with |
| `threaded_server` | a context manager for a handler *class* on a free port — the eight lines fourteen modules had each written |
| `write_gguf` | a real, minimal GGUF v3 header in `tmp_path`; refuses a metadata type it cannot write rather than stringifying it |
| `LLAMA_SERVER_HELP`, `fake_binary` | llama-server's `--help`, and an executable that answers it |
| `fake_process`, `fake_memory` | one row of `psutil.process_iter` (its resident set may be a series), and what `virtual_memory()` answers (`poolhouse.testing.stand_ins.fake_psutil` is the module around a series of them) |
| `serving`, `serving_factory` (fixtures) | a real daemon (`tests/kit/daemon.py`, `Serving`) closed with its test; the factory takes a path and `Serving`'s options |
| `canned_servers` (fixture) | `start(model, recorded=lease_file, **held)`: a canned llama-server on a real socket, closed with its test |
| `browser` (fixture) | headless Chromium for the module, skipped where it will not start |
| `a_row`, `scored_rows` | one measured bench question, and *n* of them with *h* hits over *s* seconds — so a run's F1 is `hits / questions` exactly |
| `fit_files` (fixture) | points both halves of the fit source of truth (`package_file` and `$POOLHOUSE_FIT_FILE`) at `tmp_path`, fills them, and optionally fixes `hub.room` |
| `on_a_fresh_loop` | awaits a coroutine on an event loop in a thread of its own, so `asyncio.run` cannot trip over a loop a neighbouring test left running |

## The kit, in `tests/kit/`

One copy of what tests used to write again: `ports.free_port` (TCP, or `socket.SOCK_DGRAM`), `waiting.wait_until(predicate, timeout, interval, what=)`
(the first truthy answer, or an AssertionError naming `what`), `daemon.Serving` and `attribution` (which writes under the real state folders were
a test's). A test imports them (`from tests.kit.ports import free_port`) and defines none of its own; a model that answers a script is
`poolhouse.testing.ScriptedModel`.

## The rules

- A test builds its own fixtures in `tmp_path`. It never reads `data/`, `~/.poolhouse`,
  `~/.cache` or anything scraped.
- Every name is invented. Reproduce a real value's *shape* when that is what revealed a bug,
  never its content. `tests/known-fixtures.txt` lists the invented names already in use.
- A test that would pass against a broken implementation is a bug. Two shapes to watch for:
  a loop whose only assertion is inside it (add a non-emptiness guard first — an empty
  sequence passes anything), and a `try: ... except Exception: pass` around the call under
  test (assert the seam was reached instead).
- Name a test after the behaviour it pins, as a sentence.

## The node binary

Tests that start a node use the binary `poolhouse test` builds once before the run, before the
checkout is stamped (`scripts/testnode.py`), when a named test file or a module it imports names `node_kit`; a selection of
plain Python files builds nothing and never asks cargo for a version. It is kept in `test-node/<key>/` under the Rust build
folder (`~/.cache/test-cargo`, or `DEV_TEST_CARGO_DIR`), where the key hashes the cargo workspace under `app/` and the compiler, so
every checkout reuses a binary another built and a changed source gets a new one; a binary
nothing has asked for in three days is removed. The build is staged at a fixed path under that
folder with a cargo target folder of its own, so no run writes under a checkout's `app/target`.
The `node_binary` fixture only finds the binary (`DEV_TEST_NODE_BINARY`) and fails, naming
`poolhouse test`, when a run the runner did not start has none. A pytest run started by hand
exports it first: `export DEV_TEST_NODE_BINARY=$(python scripts/testnode.py build)`.

## Writes under the real state root

Tests run with `HOME`, `POOLHOUSE_HOME`, `POOLHOUSE_CACHE` and `DEV_TEST_REUSE_DIR` moved to a temporary directory, so a
write under the real `~/.poolhouse` can only come from a bug that bypasses home resolution. The
session fixture `_real_home` snapshots that tree before the run and judges it after
(`tests/state_attribution.py`). Brokers, the keystore, `poolhouse-bench prepare` and the sentinel of
other sessions write there too, so the rule is:

1. Ignored: zero-byte `*.lock` files (an mtime change on one is not a state write), the
   top-level `LIVE_WRITERS`, the `LIVE_PATHS` logs, and files a live outside process is proven to
   own (`_external_state_write`).
2. A remaining changed file **fails** the run when no other live Poolhouse process (a console
   script `poolhouse-*` or `python -m poolhouse...` outside this pytest session's own process tree)
   was seen at the start or at the end of the run: CI, a calibration run, a quiet machine.
3. When one was seen, the same files are a **warning**, printed once at teardown with the files
   and the writers seen, because the run cannot tell its own write from theirs.

Under `node/` the writer is told first (`tests/node_attribution.py`). The node that holds
`node/node.lock`, as `node/node-run.json` names it, must be a live process outside the run. Each
entry that changed in `boards/*/names.json`, `tokens.json` and `leases.json` names the session it
belongs to and the processes that session was registered from (its lineage), and a lease names the
process that holds it.

- A file whose changed entries all belong to sessions the run did not start (they existed before
  the run, or were registered from a process that started before it) is left out of the report.
- A file with an entry registered from a process of the run (the pytest process, its workers and
  everything below the topmost of them), or a lease a process of the run holds, **fails** even when
  other processes are live. So does every changed file under `node/` when the node itself is part of
  the run.
- A key, certificate, enrolment secret, grant or person file under `node/` **fails** whoever else is
  live.
- An entry whose lineage cannot place it, and any other file under `node/`, falls under rules 2
  and 3.

`tests/test_state_attribution.py` pins both outcomes with a child process that ignores the moved
`HOME`, against a temporary directory standing in for the real root.
