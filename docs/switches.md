# Switches: every variable and flag that changes what is safe or what is fast

Written 2026-10-11 after a run of macOS Keychain prompts: the only guard against touching the real keystore was a variable
that every test, rig and worker command had to remember to set. The rule that comes out of it: **safe by default; the real
behaviour only when the installed software runs on the real home; a missing variable never means "unsafe"**. A variable may
narrow what a process does. Whether a process may touch the machine is decided by what the process is (its state root, whether
it is pytest, whether it has a terminal), and `tests/test_documented_env_vars.py` keeps this file honest: every `POOLHOUSE_*`
name the shipped source reads has a row, every row's class is one of A to D, and the counts below match the rows.

Classes
- **A, opt-in safety**: safe only if someone sets it (or sets it for every process). The goal is no row left in A that a missing
  variable can turn unsafe; the column "structural" names what replaced the variable, or what is left.
- **B, off switch or unlock**: a variable, flag or file that disables or loosens a protection (a guard, a gate, a budget, a lease,
  a floor). The columns say who can set it, whether an agent can in its own shell, and whether it is logged.
- **C, plain config**: a path, a name, a limit, an address; no safety consequence.
- **D, opt-in speed-up**: faster when set and off by default. The decision column says why it stays off or why it was turned on.

Counts: A 34, B 39, C 126, D 6 (a variable name counts once, a row naming no variable counts once; a name is in one class only).

## A: opt-in safety

| Names | Read in | Unset means | Who sets it | Structural now |
| --- | --- | --- | --- | --- |
| `POOLHOUSE_NODE_LAN` | `poolhouse.lan` (node start, daemon bind, beacons) | was: a node on the LAN, multicast and a macOS Local Network prompt | tests/conftest.py, rigs | **fixed**: `lan.allowed()` is true only for the installed software on the account's own state root and not under pytest; `off` still narrows. A moved `POOLHOUSE_HOME`, a redirected `HOME` or a test closes it with nothing set |
| `POOLHOUSE_RUNTIME_ENSURE` | `scripts/hooks/workspace_hook.py` | was: every hook call in any tree could start a runtime build | conftest, smoke | **fixed**: the refresh runs only on the persons machine; `off` still narrows |
| `POOLHOUSE_INSTALL_AT_NEED` (`off`) | `poolhouse.provision` | a missing library is installed into the running virtual environment, and a missing tool, build or model file is downloaded, the first time it is needed | conftest at import, and `fleet.shard_run` for a received run (inherited by children) | structural under pytest (set at import): no test installs a package or downloads a build; a received run installs nothing; `off` only narrows, and a LAN-only download source narrows the same way |
| `POOLHOUSE_NONINTERACTIVE` | `poolhouse.keystore`, `person`, hooks | the real OS keystore may ask a person | conftest, `runtime_deploy`, workers | **structural**: the machine's own keystore is reachable only by the installed software on the real home (`poolhouse.real_machine`); the former no-real-keystore variable was removed and nothing can turn the real keystore on elsewhere |
| `POOLHOUSE_HOME`, `POOLHOUSE_CACHE` | `poolhouse.home` | the real `~/.poolhouse` and `~/.cache/poolhouse` | `_no_machine_state` and `_real_home` (autouse, session) | structural under pytest: the redirect is autouse and the run fails if a file under the real root changed. A rig outside pytest (`tests/pool_check`) sets both itself |
| `POOLHOUSE_BENCH_CEILING`, `POOLHOUSE_BENCH_HOME`, `POOLHOUSE_BENCH_TRACE`, `POOLHOUSE_FIT_FILE`, `POOLHOUSE_INGEST_HOME`, `POOLHOUSE_JOBS_HOME`, `POOLHOUSE_KOKORO_MODEL`, `POOLHOUSE_KOKORO_VOICES`, `POOLHOUSE_LIMITS_FILE`, `POOLHOUSE_LLAMA_BUILD`, `POOLHOUSE_PIPER_VOICE`, `POOLHOUSE_PROFILES_FILE`, `POOLHOUSE_SEARCH`, `POOLHOUSE_TRAIN_CEILING`, `POOLHOUSE_TRAIN_HOME`, `POOLHOUSE_WEB_PROFILE`, `POOLHOUSE_WHISPER_CPP_MODEL`, `POOLHOUSE_CHECKOUTS`, `POOLHOUSE_RATES` | `poolhouse.home.OVERRIDES` and one reader each | the machine's own file (measurements, limits, a voice, a search engine) | a shell | structural under pytest: `_no_machine_state` deletes them for every test |
| `POOLHOUSE_BENCH_RECEIPT` | `poolhouse.bench.keep` | a kept run writes no receipt | a job with a schedule, for each bench step (`poolhouse.schedule.execute`) | a job's process keeps no such variable from a shell, and removes a step's receipt before the step |
| `POOLHOUSE_AUTHORITY_FLOOR` | `poolhouse.authority` | gates follow the `dev` preset: delegated | conftest at import | structural under pytest (set at import, inherited by children); a rig must set it |
| `POOLHOUSE_GUARD_JUDGE` | `poolhouse.guard.native` | the guard may start its judge model | conftest at import | structural under pytest (`setdefault` at import) |
| `POOLHOUSE_STORE_MEMORY` | `poolhouse.graph.cypher` | the store sizes its buffer pool as a share of the machine's memory | `_no_machine_state` (512 MiB) | structural under pytest |
| `POOLHOUSE_WINDOW_POSITION` | `poolhouse.scrape.browser.placed` | a headed browser opens on the primary display | `.claude/settings.json` | **left**: an agent that asks for a headed window without a position could take the primary screen. `scrape/browser.py` is being changed by the real-machine worker; the fix there is "an agent with no position is headless". Headless is the default of every driver |
| `POOLHOUSE_SANDBOX_SERVE` | `poolhouse.serve.confined` | model servers run unconfined | `fleet/wsl.py`, a person | **left, risk named below**: confining by default needs a GPU lease to prove Metal and CUDA still load under the profile |
| `POOLHOUSE_SHIM_LOG` | conftest, `testreuse_key` | desktop-tool shims record to nowhere | conftest | structural under pytest (shims on `PATH` fail the run) |
| `POOLHOUSE_PROOF_MARKER` | `poolhouse.isolation.proof` | the launch proof starts its bystander process with no marker and checks the confined side cannot see one | the proof itself, on the bystander only | **structural**: the proof sets it on a process outside the confinement and fails the launch if the name is visible inside; no person or agent sets it |
| repository Git hook installation | `scripts/install-hooks.py` | no installation during test collection | explicit repository installer | testing preserves existing hooks and local configuration; only the explicit installer writes owned hooks |

## B: off switches and unlocks

| Names | Read in | Unset means | Who can set it | Agent in its own shell | Logged | Decision |
| --- | --- | --- | --- | --- | --- | --- |
| `POOLHOUSE_GUARD` (`off`) | `worktreerules.switched_off`, both Claude guards | soft rules on | a person at launch or in `.claude/settings.json` | no: a hook reads its own harness's environment, and the edit guard refuses edits to settings | no | kept; the hard rules (main, tags, force, identities, person record, hook skips) stay on when it is off |
| `POOLHOUSE_PUSH_MAIN` | nothing: inert | nothing | nobody | its use is refused | no | documented as inert; release-main approval replaced it |
| `POOLHOUSE_DELETE_BRANCH` | `scripts/hooks/pre-push` | an agent's deletion push is refused | the close-out and the tidy (`poolhouse.branches.delete_remote`), for the one ref it names | the Bash guard refuses a command that sets it; a program an agent writes can set it, and the hook still deletes only a branch it proves development holds | no | kept; it opens nothing without the hook's own proof (`poolhouse.branches.push_refusal`) |
| `POOLHOUSE_BUDGET_RISE` | `scripts/hooks/budgets-only-fall` | a rise is refused | a person at a terminal | refused under `CLAUDECODE` by the hook | no | kept |
| `SKIP_BUDGETS`, `SKIP_NAME_CHECK`, `--no-verify`, `commit -n` | the commit hooks | all hooks run | a person at a terminal | **fixed**: the Bash guard refuses all four spellings (hard rule, on even with `POOLHOUSE_GUARD=off`), and the budgets hook ignores `SKIP_BUDGETS` under `CLAUDECODE` or `POOLHOUSE_AGENT`; the hook's own message used to tell the committer to set it | no | closed |
| `POOLHOUSE_BUILD_UPDATE` (`off`), `POOLHOUSE_BUILD_PINNED` | `poolhouse.build_update` | the device follows its pool's build | a person, `runtime pin` | can set it for its own process only | the activity log records an update, not a pin | kept; pinning is a person's and shown in status |
| `POOLHOUSE_SENTINEL`, `POOLHOUSE_SENTINEL_SCAN`, `POOLHOUSE_SENTINEL_CANARY`, `POOLHOUSE_SENTINEL_DECOY`, `POOLHOUSE_SENTINEL_BECAUSE`, `POOLHOUSE_SENTINEL_SCAN_BECAUSE`, `POOLHOUSE_SENTINEL_CANARY_BECAUSE`, `POOLHOUSE_SENTINEL_DECOY_BECAUSE` | `poolhouse.sentinel`, `serve.decoy` | the sentinel runs | a person | an agent's environment only reaches its own children | yes: switching off needs a `_BECAUSE` reason, recorded | kept |
| `POOLHOUSE_NET_UNSCANNED`, `POOLHOUSE_NET_SCAN_MODELS`, `POOLHOUSE_NET_ALLOW_HOSTS`, `POOLHOUSE_FETCH_ALLOW_HOSTS` | `poolhouse.net`, `httpguard` | scanning on; only listed hosts | a person (operator) | its own process only; `_no_internet` deletes them for every test | no | kept |
| `POOLHOUSE_ALLOW_INSECURE_CREDENTIALS` | `credentials.reading` | credential files must be private | a person | its own process | no | kept |
| `POOLHOUSE_ROBOTS` (`off`) | `poolhouse.web` | robots.txt honoured | a person | its own process | no | kept |
| `POOLHOUSE_ADOPT_UNMANAGED` | `serve.machine_cli` | an unmanaged server is refused | a person | its own process | no | kept |
| `POOLHOUSE_PARALLEL_REQUESTS` | `poolhouse.gate` | one generation at a time per device | a person | its own process | yes: logs that it did | kept; this is the floor "one thing computing" |
| `POOLHOUSE_BROKER_LOCAL` | `serve.broker_wire` | the real broker | `_no_machine_state` | refused by the Bash guard | no | kept; tests only |
| `POOLHOUSE_REPUTATION_RECOVER` | `reputation.store` | a damaged store is refused | a person | its own process | no | kept |
| `POOLHOUSE_IQ` | `serve.lifecycle_cli` | `warn` | a person | its own process | no | kept |
| `POOLHOUSE_LIVE_API`, `POOLHOUSE_LIVE_NET`, `POOLHOUSE_LAN_TESTS` | `poolhouse.testing.live`, `poolhouse.lan` | the marked tests skip | a person at the machine | **`lan_network` tests skip under an agent marker**; the other two are documented "do not set" | no | kept; `POOLHOUSE_LAN_TESTS=1` also lets a person's own run listen on the LAN (`lan.allowed`), never under an agent marker |
| `POOLHOUSE_NET`, `POOLHOUSE_TEST_SSHD`, `POOLHOUSE_POOL_CHECK` | tests and the `scripts/pool-check` rig only | the marked tests skip | a person | its own process | no | kept |
| `POOLHOUSE_TEST_GGUF` | `tests/real_model.py` only | the chat model pinned there is read from the Hugging Face cache | a person | its own process | no | kept; a file named here that is missing fails the test, never skips it |
| `POOLHOUSE_TESTS` | `poolhouse test`, set by `isolation.confinement` in an editing box | `poolhouse test` runs here | the launcher, in the box's environment | its own box | no | kept; the launcher runs the command outside the box on a copy of the stage (`isolation.test_run`), and only for a session that edits |
| `POOLHOUSE_NESTED_SANDBOX` | `sandbox.confinement.sandbox_exec`, set by `isolation.test_fence` in a fenced test run | the system's `sandbox-exec` applies every profile | the launcher, in the run's environment | its own run | no | kept; read only in a sandbox that allows by default, naming a program the process cannot write: it applies the profile with the fence's refusals |
| `POOLHOUSE_TEST_TMP_TAG` | `isolation.test_site`, the run's `sitecustomize`, set by `isolation.test_fence` | names in the temporary folders are made as `tempfile` makes them | the launcher, in the run's environment | its own run | no | kept; a fenced run writes only tagged names in the shared temporary folders |
| `POOLHOUSE_TEST_OPENCODE` | `tests/test_opencode_pinned.py` only | the release kept under the account's state root is run | a person | its own process | no | kept |
| `POOLHOUSE_MUTATION` | `scripts/gates/_mutation.py` | normal runs | the mutation runner | its own child | no | kept |
| `POOLHOUSE_FLEET_TLS` | nothing: removed | nothing | nobody | ignored (a test proves it) | no | removed |

Not a variable but a switch: `CLAUDECODE`, `POOLHOUSE_AGENT` and `POOLHOUSE_NONINTERACTIVE` mark an agent (`caller.AGENT_MARKERS`); a command could run
`env -u CLAUDECODE`: the marker is an input to automatic policy (`caller.marked`) and the audit log (`authority-audit.jsonl`) records who ran each action, so this is detected afterwards, not stopped.
`poolhouse device-setup` and `poolhouse pool listen` are an ordered agent's on the owner's instruction, and are audited by the authority registry.

## C: plain config

| Names | What they set |
| --- | --- |
| `POOLHOUSE_ACTIVITY`, `POOLHOUSE_ACTIVITY_RETENTION_DAYS`, `POOLHOUSE_ACTOR`, `POOLHOUSE_SESSION`, `POOLHOUSE_SESSION_HARNESS`, `POOLHOUSE_SESSION_ID`, `POOLHOUSE_WORKSPACE_AGENT`, `POOLHOUSE_SUBAGENT`, `POOLHOUSE_WORKSPACE_HOME`, `POOLHOUSE_WORKSPACE_TOKEN`, `POOLHOUSE_WORKSPACE_DENYLIST`, `POOLHOUSE_BOARD`, `POOLHOUSE_AGENT`, `POOLHOUSE_HOOK_STATE`, `POOLHOUSE_ATTENTION_EVERY_S`, `POOLHOUSE_LABELS`, `POOLHOUSE_NO_IDENTITY` | who is speaking and where it is recorded; set by the launchers, never typed |
| `POOLHOUSE_NODE_PARENT_PID`, `POOLHOUSE_ADMISSION_WAIT_S`, `POOLHOUSE_REQUEST_WAIT_S`, `POOLHOUSE_LEASE_FOR`, `POOLHOUSE_SLOTS`, `POOLHOUSE_LOG_DAYS`, `POOLHOUSE_LOG_FILES`, `POOLHOUSE_LOG_MB`, `POOLHOUSE_MIN_INTERVAL` | the owner process of a started test node (its supervisor stops when that process is gone), waits, reasons and sizes |
| `POOLHOUSE_CORE_LIMIT_TEST_CHILD` | internal Unix Rust test-child marker in `app/poolhouse-node/src/main.rs`; the core-limit test sets it on its isolated child to run the zero-core-limit assertion instead of spawning again. Compiled only for tests; not product configuration or a protection bypass |
| `POOLHOUSE_STATUS_COMMAND` | a JSON list that replaces the command the lead's attention hook runs to read the stuck-run verdict line (`scripts/hooks/stuck_verdict.py`) |
| `POOLHOUSE_PROJECT`, `POOLHOUSE_PYTHON_RERUN` | `scripts/hooks/find_python.py`: the folder of the project whose `.venv`, `venv` and `.python-version` name the interpreter a script or hook moves to (empty: none; the tests set it); and the mark of a run that was already moved, which is never moved again (set by the finder for the run it starts, removed there at once) |
| `POOLHOUSE_TEST_MOVED` | `poolhouse.test_cli`: the mark of a process started to run a checkout's runner under its interpreter and its `src`, which is never moved again (set by the command for the process it starts, removed there at once) |
| `POOLHOUSE_ATTENTION_WAIT_S` | seconds the event that starts an attention check waits for its answer (4 when unset); a later answer is shown at the next event (`scripts/hooks/claude-lead-attention`) |
| `POOLHOUSE_HOOK_FAILURES_DEADLINE_S` | seconds `scripts/hooks/claude-hook-failures` may run before it says in the agent's context that it did not finish and exits 0 (5 when unset or not a number); a test sets it to stand for a slow or a hung state folder |
| `POOLHOUSE_LEAD_ASK_WAIT_S` | seconds an agent job's question waits for its lead's answer, set on the launching command; the project's one request timeout when unset (`poolhouse.lead_bridge`) |
| `POOLHOUSE_LOOPBACK_PORTS` | the window of loopback ports a sandboxed coding session may serve on, and the socket that hands it a bound one; set by the launcher inside the box, never typed (`poolhouse.loopback_window`) |
| `POOLHOUSE_STUDIO_LAUNCH_FD` | the descriptor number of the private socket on which a Studio worker's parent sends its launch message; `poolhouse.fleet.studio_worker_launch` sets it for the one child it starts and `poolhouse.studio_launch` reads it there; set by the launcher, never typed |
| `POOLHOUSE_GITHUB_STATUS_URL` | the address of the githubstatus.com summary that `scripts/github_status.py` reads for `scripts/status` and `scripts/ci_watch.py` |
| `POOLHOUSE_STEP_LEDGER` | a file a check names so every step it asks of a person is written to it, one JSON line each (the onboarding step count; `app/poolhouse-node/src/gov/signer.rs`) |
| `POOLHOUSE_ADOPT_CACHE`, `POOLHOUSE_BUILD`, `POOLHOUSE_DEST`, `POOLHOUSE_MODE`, `POOLHOUSE_MODELS`, `POOLHOUSE_NAME`, `POOLHOUSE_OFFLINE_MODELS`, `POOLHOUSE_OFFLINE_WHEELS`, `POOLHOUSE_OFFLINE_ZIP`, `POOLHOUSE_PREFIX`, `POOLHOUSE_REF`, `POOLHOUSE_REPO`, `POOLHOUSE_SRC`, `POOLHOUSE_TRACK`, `POOLHOUSE_VERSION`, `POOLHOUSE_WIRE`, `POOLHOUSE_BUILD_ID`, `POOLHOUSE_BUILD_SEQ` | the installer and the build the node reports |
| `POOLHOUSE_AGENT_APP`, `POOLHOUSE_API_KEY`, `POOLHOUSE_CANARY_API_KEY`, `POOLHOUSE_CREDENTIALS_FILE`, `POOLHOUSE_DECIDE_KEY`, `POOLHOUSE_DECIDE_URL`, `POOLHOUSE_DEVICE_KEY_PASSPHRASE`, `POOLHOUSE_JOIN_CODE`, `POOLHOUSE_JOIN_FINGERPRINT`, `POOLHOUSE_JOIN_HOST`, `POOLHOUSE_JOIN_PORT`, `POOLHOUSE_MEMORY_KEYS`, `POOLHOUSE_MEMORY_PASSPHRASE`, `POOLHOUSE_MEMORY_PROFILE`, `POOLHOUSE_SIGNING_PASSPHRASE`, `POOLHOUSE_RELEASE_SIGNING_KEY`, `POOLHOUSE_VOLUME_KEYCHAIN`, `POOLHOUSE_MEMBER_NAME` | a secret or a name handed to one command, or the keychain item name; never a switch |
| `POOLHOUSE_DESTRUCTIVE_FLOOR`, `POOLHOUSE_DESTRUCTIVE_MODEL`, `POOLHOUSE_THINK` | stricter or tuned behaviour a person turns on |
| `POOLHOUSE_BACKEND`, `POOLHOUSE_DEVICE`, `POOLHOUSE_MODEL_PATHS`, `POOLHOUSE_SCAN_VOLUMES`, `POOLHOUSE_LLAMA_PATCHES`, `POOLHOUSE_MTP`, `POOLHOUSE_PDF_ENGINE`, `POOLHOUSE_UI_VOCAB`, `POOLHOUSE_PYTHON`, `POOLHOUSE_CONTRACTS`, `POOLHOUSE_GATES_FULL`, `POOLHOUSE_GUARD_CACHE`, `POOLHOUSE_PHASES_FILE`, `POOLHOUSE_SMOKE_GGUF`, `POOLHOUSE_FAKE_LLAMA` | engines, paths and the model locations a person points at |
| `POOLHOUSE_DAEMON_ROOT` | set by a daemon (`fleet.runtime_paths`) for itself and what it starts: where its settings are, so its download source governs what is installed |
| `POOLHOUSE_WSL_DISTRO`, `POOLHOUSE_WSL_NETWORK`, `POOLHOUSE_WSL_VENV`, `POOLHOUSE_WINDOWS_PYTHON`, `POOLHOUSE_WINDOWS_USER`, `POOLHOUSE_DEV_BRANCH`, `POOLHOUSE_DEV_ROOT`, `POOLHOUSE_DEV_VENV`, `POOLHOUSE_LINUX_IMAGE`, `POOLHOUSE_LINUX_PLATFORM`, `POOLHOUSE_LINUX_REBUILD`, `POOLHOUSE_LINUX_SINGLE`, `POOLHOUSE_LINUX_VOLUME`, `POOLHOUSE_GYM_FILES_ROOT`, `POOLHOUSE_GYM_PYTHON`, `POOLHOUSE_GYM_PYTHONS`, `POOLHOUSE_FILES_ROOT`, `POOLHOUSE_JOB_DIR`, `POOLHOUSE_JOB_ID`, `POOLHOUSE_OUT` | ports, WSL and Linux test-container shapes, worlds and job files |
| `POOLHOUSE_TREES_MAX_AHEAD`, `POOLHOUSE_TREES_REPEAT_MIN` | the post-commit hook's commit threshold and its minutes between runs |
| `POOLHOUSE_TEST_HOLDER_MANIFEST`, `POOLHOUSE_TEST_HOLDER_ROLE_BANK`, `POOLHOUSE_TEST_ROLE_CONTROL_REPORT`, `POOLHOUSE_TEST_ROLE_IMPORT_REPORT`, `POOLHOUSE_FROZEN_BINARY`, `POOLHOUSE_FROZEN_CODING_BINARY`, `POOLHOUSE_ACCEPTANCE_DECIDE_CACHE`, `POOLHOUSE_ACCEPTANCE_DECISION_DEVICE`, `POOLHOUSE_ACCEPTANCE_VISION` | inputs of the test kernel and the acceptance runs |
| `POOLHOUSE_TEST_LLAMA_SERVER` | the llama-server binary the real-model tests start in place of `~/.poolhouse/llama.cpp/current/llama-server` or the one on `PATH`; a file named here that is missing fails the test, never skips it. `isolation.test_fence` hands it to a fenced run unchanged and the run only reads it (`tests/real_model.py`) |
| `POOLHOUSE_TEST_RUN` | the token of one test run: `tests/machine_guard.py` makes a new one for each pytest run and `isolation.test_fence` sets the fenced run's. A process whose environment carries the run's token is the run's own, so the machine guard lets a test signal it and `isolation.test_run` ends what a fenced run left behind by it; set by the launcher and the test kernel, never typed |

## D: opt-in speed-ups

Gains come from `docs/test-time.md` (2026-10-09, 16 logical CPUs, load about 25), `docs/serving.md` and a measurement in this change; a speed-up
with no measurement says so and stays off.

| Switch | Where | Now | Measured gain | Risk if on by default | Decision |
| --- | --- | --- | --- | --- | --- |
| `poolhouse test quick` (testmon map) | `poolhouse test` | opt-in tier; `full` is the default | none recorded for `quick`; the `full` idle baseline is 183 s wall (`tests/full-tier-time.json`) | `quick` never runs the whole suite; a path it cannot place is named and left to the release run | stays opt-in: no number to justify it |
| `poolhouse test TIER --on DEVICE\|all --split` | `docs/test-farm.md` | opt-in | `docs/test-farm.md` says no speed-up has been measured on real machines | a second device in the loop | stays opt-in: unmeasured |
| CI `cache: pip` and a cargo target cache | `.github/workflows/ci.yml` | none (only `redteam.yml` caches pip) | not measurable off CI | a cache written by one run is read by another; the workflows pin every action by SHA and none of the cache actions' SHAs can be checked offline | not changed: needs a CI run to measure and a pinned SHA to verify |
| `--cache-reuse 256` and `--no-warmup` on `poolhouse serve up` | `serve/backend.py::_cache_argv` | off for `up`; on in `bench`, `harness`, `ingest`, `localloop` | no number recorded; `ServerSpec` says a benchmark otherwise reprocesses its preamble "twenty or thirty times a run" | a changed server shape for every lease | stays: re-measure under a GPU lease first (not available here) |
| `up --plan auto` and the placement-fitted context | `docs/serving.md`, "plan" | opt-in; `up` serves the largest fit | the table in `docs/serving.md` is estimated; a real `--n-cpu-moe` load is listed as unverified | a plan that overcommits a machine's memory | stays: needs the GPU lease |
| per-commit hooks: the person-name check reads each staged file whole | `scripts/hooks/no-real-names` | on, whole file | 20.7 s of a 27.2 s pre-commit (`docs/test-time.md`, load about 25); measured again 2026-10-11 with one docs file and one test file staged: 11 s wall for the whole commit (timed with `date` before and after, machine not quiet) | a missed name | not changed: privacy hook, its own change with a break-it pass |

Already on by default and so not rows: q8_0 KV cache, flash attention, the MTP head when trusted, `-n` workers from the broker, reuse of an unchanged file's pass
(`--no-reuse` turns it off), incremental gates (`POOLHOUSE_GATES_FULL` turns it off), `concurrency: cancel-in-progress` in CI.
