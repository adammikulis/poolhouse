# Handoff

The backlog, highest priority first. Take work from the numbered tiers top down; a paused tier starts only when the owner asks. Delete a row in the change that lands it and add nothing finished. A row under the later headings is reconciled against the code before anyone acts on it.

A branch named below without a pull request is on GitHub and unmerged, except one called local. Every item needs an accepting review of its exact commit before it lands; security items also need an attack pass.

A row's sessions for the local model are cards in [docs/cards](docs/cards/README.md), worked by `poolhouse-delegate cards`; a card has no place or state of its own.

## 1. Speed of the local model (active)

| Order | Item | Next | Where |
|---|---|---|---|
| 1 | A long delegate run keeps the server's prompt cache | Merged. Open: with the model server restarted on the installed build, rerun a long delegate task as the live proof | #113 |
| 2 | Current llama.cpp with the newest draft head serves Qwen3.8-Flash-Next by default | Merged. Open: live proof of head choice, fallback and reuse on the real model, clean speed compared with the older fork, attack pass on the automatic head download | #120, branch `backup/bench-engines` |
| 3 | Strata engine | Merged, attack pass done; no Strata server has been started. Run `poolhouse-serve strata-proof` on a free GPU on the Apple silicon computer, with MTP and with DFlash2, beside llama.cpp, then on a Windows computer with a 24 GB card and 64 GB of memory. ISTA-DASLab and the DFlash2 repository are admitted by that computer's allow file only; whether Poolhouse knows them everywhere is the owner's | #116, `docs/strata.md` |
| 4 | Faster serving settings the measurements show, then the 27B quant comparisons | Scheduled jobs first need three failing tests settled and an attack pass | #107, `docs/examples/qwen3.8-27b-quants.queue` |
| 5 | A server with too few slots is grown only for a lease that asks for its engine | `ServerManager._slots_shortfall` compares model, slots and context but not the engine: compare it, with a test | `src/poolhouse/serve/manager.py` |
| 6 | A measurement is given its own lease through `Broker.start` | It does not set `ASKING` as the queued path does, so the measurement's own lease is refused as a second load: set it, with a test | `src/poolhouse/serve/broker.py` |
| 7 | `poolhouse-serve down` says stopped only when the server process has ended | It does not read the broker's answer to the stop, so the process can run on as an orphan: read it and confirm the end, with a test | `src/poolhouse/serve/ops.py` |
| 8 | Delegate work resumes, one small testable task at a time | The two runtime selection tests that fail on development (the runtime they build cannot import `poolhouse.lazy`), the test-node build step test that exits 127 (the CI step now runs `cargo fetch`, which the test's search path lacks), and `scripts/test quick --explain` running tests | `tests/test_runtime_selection.py`, `tests/test_testnode.py`, `scripts/test` |
| 9 | Card runner follow-ups | Start the next card while a finished one is rechecked (the model idles 35 to 81 s a card), with the verdict unchanged. Tighten the check the runner reruns: what its confinement reaches, and a module that exits 0 early counting as a pass. A lead whose terminal was killed without ending the session reads as live; a stop that fails marks the card ready; decide whether a delegate's session should place the process that started it | `src/poolhouse/cards_check.py`, `src/poolhouse/cards_run.py` |
| 10 | A card's self-check costs in proportion to its work | One two-line removal took 83 review turns and 36 minutes; each pass may take 100 turns whatever the change. Bound it by the size of the change | `src/poolhouse/delegate_review.py` |
| 11 | One agent toolbox for every harness: send and ask any agent by name, read and reply, notes, project memory and cards, one implementation behind command and tools, replacing the lead-only server | Design, build and attack pass, by a lead: confinement and access rules | `src/poolhouse/lead_bridge.py`, `src/poolhouse/isolation/session_verbs.py` |
| 12 | A session on `--on URL` holds a lease on this computer's server | A harness started with `--on` against a server of this computer takes no lease, so it never stops a card's delegate, and a card starts in any gap over a minute between its requests: hold a lease for the session, with a test | `src/poolhouse/harnessing.py` |
| 13 | One shared private-folder helper replaces `mkdir(mode=0o700)` | On Windows that mode also grants the system and administrators, so a folder made this way fails `windows_private.problem` (it broke the managed-code folder, #174, and the launcher folder, #177). About 94 places in `src/poolhouse` make a folder with that mode: give them one helper that makes the folder and then makes it this account's alone (`windows_private.restrict` on Windows, the mode elsewhere), with a test that every folder a check later validates is made through it | `src/poolhouse` (grep `mode=0o700`), `src/poolhouse/runtime.py` (`protect`) |
| 14 | `runtime ensure --checkout PATH` from a clone on a branch that is not the development branch | Fails with `git rev-parse failed: fatal: Needed a single revision` (also with `--ref 0.3dev`), after a first run on the development branch passed that step: find which `rev-parse` gets the empty or ambiguous revision, make it name the branch it needs, with a test | `src/poolhouse/runtime_source.py`, `src/poolhouse/runtime_trust.py` |
| 15 | `poolhouse-serve strata-proof` adopts a running Strata server and sizes prompts by the server's own count | It starts a second ~40 GiB server of the same model beside a running one (port 8080 beside the leased one; `down --orphans` says no orphan on record), and sizes prompts at 4 characters a token (`CHARS_PER_TOKEN = 4`) where this tokenizer counts about 2.8, so its 245,000-token step is about 361k tokens and fails with HTTP 400 "request exceeds the context window": reuse the running server (model path and engine in the compatibility test) and take lengths from the server, with tests | `src/poolhouse/serve/strata/proof.py` |
| 16 | The first lease on a fresh Windows runtime does not race its library install | The first start failed once with `did not start on port 52713: the libraries could not be installed: core: Refresh Training essentials in Libraries to install the app verified compute runtime` although the libraries had installed (the compute probe passed by hand moments later, and an immediate retry started): find whether the probe races the install or times out at 20 s on a cold environment, and wait for the install, with a test | `src/poolhouse/serve/strata` |
| 17 | `poolhouse-delegate` runs on native Windows | Layers found: the home folder in a project path check (fixed, #179), `os.getuid` in `activity/source_snapshot.py` `validate_storage` (fix written: a `windows_private.storage_problem` that does not read the OWNER RIGHTS and CREATOR OWNER placeholders as another account; not yet committed), `poolhouse-workspace whoami` refusing with "private session directory Windows permissions grant access to another account" on runtime 908117b (works on the 0.3dev tip). A delegate started from inside a coding session is refused by design ("a coding session cannot change what another coding session may reach"). Open: update the runtime, start a delegate from an unconfined main session and have the served model answer one task and run its tests. On Windows no job object exists (no `CreateJobObject` in the source): a delegate's processes are not confined beyond the account | `src/poolhouse/activity/source_snapshot.py`, `src/poolhouse/windows_private.py`, `src/poolhouse/isolation/refusals.py` |

## 2. Security of pool membership (active)

| Item | Next | Where |
|---|---|---|
| Joining a pool needs an explicit choice, and the serving device decides who gets a board | Merged, attack pass done. Open: `scripts/pool-check` and proof on two computers | #118 |
| A device that left and is admitted again without a code starts with no shared boards | An admit from before the leave still counts as vouching for it: count only vouched admits since the last leave, with a test | `app/poolhouse-node/src/gov/roster.rs` |

## 3. Devices work together (paused)

The aim is one phone app, and Mac and Windows apps, ready to pair; the owner is told when all three are.

| Item | Next | Where |
|---|---|---|
| Access rules for member compute and for a device with no pool | Finish before member compute lands | branch `worktree-agent-ae3737d798aecbad8` |
| Remote jobs, files and chat between members (on development nothing but tests calls `service_draft` or `service_bind`) | Rest of the tests, pull request | branch `worktree-agent-ae3737d798aecbad8` |
| Windows runs natively, without WSL (the branch also holds the macOS telemetry fix, #112) | Pull request, green Windows installer check, install over an older release, then confinement of the model server and agents | branch `worktree-agent-adc2b4ba43534d41d` |
| Phone linking to a computer, including native Windows | Attack pass of the Windows permission changes; take its Windows fixes into the native branch | #111 |
| Android app | Join or found a pool from the app, guest and device-uses screens, then a test on a phone | #114, branch `feat/android-node-mode` |
| Approvals in the app for the actions a person chooses (the rule is in `AGENTS.md`) | Build it in the new app: choices all start off, a request shows exactly what will happen, no answer means no action. Keep the node's approval protocol; #114 removes the old approval app and its native library | `docs/phone-approval.md`, `app/poolhouse-node/src/gov/`, #114 |
| Phone node runs no code from other devices | Wire the node module into the app | branch `backup/phone-node` |
| VM prototype for the phone, not wired in | Review and land as a prototype | #119 |

## 4. New features (paused)

| Item | Next | Where |
|---|---|---|
| Private compute-only guest access with a one-scan join | Coverage rows, pull request, attack pass, app screens; then the llama.cpp change that lets one shared server keep each person's context apart in memory | branch `worktree-agent-afb66e817d395794c` |
| Tailscale inside Poolhouse | Compile the helper, daemon control, sign-in and share screens | #115 (draft) |
| Screens saying what each device can do | Show only what works across devices | #117 |
| Poolhouse runs its own commands later, when the device is free | Settle three failing tests, attack pass, merge | #107 |

## 5. Landing, checks and friction (paused)

| Item | Next | Where |
|---|---|---|
| Merge-time checks and a bounded hung test | Second reader for the merged files | #99 |
| A delegate commits inside its sandbox; generated delegate briefs follow it | Attack pass, review; then rebase the briefs | #101, branch `backup/delegate-briefs` |
| Tests and uninstalled copies are refused the real state folders | Finish the test run, attack pass; remove the development-linked install just before merging | #104 |
| No hook rewrites a command | Second reader; afterwards a running session needs a restart | #106 |
| Hook failures reach the agent | Attack pass again | #108 |
| Risk-tiered reviews in the merge check, then reviewed branches editing guard code | Pull request and attack pass for the first; the second lands after it | branch `worktree-agent-a46c203791603610b`, branch `backup/guard-rule` |
| The guard and the rule on a person's global settings agree | The owner decides | `tests/test_protected_writes.py` |
| Comparison of agent-to-agent protocols (the tried protocol did not pass; its code stays unmerged) | Land only the comparison document | branch `backup/acp-trial` |
| Failing on development | Red-team coverage floor, `cargo-audit`, `npm-audit`, the macOS affected-tests job's Swift toolchain error | CI |
| The commit hooks' name list and the guard's handling of `llama-server --help` | Fix both | `scripts/hooks` |
| A workspace command a hook runs starts quickly: importing the command takes about 0.4 s (900 modules), and SubagentStart runs three in turn (2 s a helper) | Import each command's module when that command runs, and `board.client` without the updater and sandbox modules; budget the module count | `src/poolhouse/workspace/cli.py`, `src/poolhouse/node_launch.py`, `scripts/hooks/claude-subagent-start` |

## 6. Later

| Item | Where |
|---|---|
| Native-speed isolated code execution on the phone; starts only when the owner asks | `app/phone-isolation/README.md` in #119 |
| macOS signing certificate opt-in; images and other input across the product; macOS read-ahead patch for llama.cpp; Splash engine trial; delegate runs visible in the app; alerts on unanswered agent questions; remaining browser failures; cleanup of merged worktrees | |

## Release setup and guard paths

| Item | State | Where |
|---|---|---|
| Release signing key | Does not exist; the owner wants it, and `scripts/release-key create --write` needs the owner's approval. Every pin and trusted build roots in it | `docs/person-delegation.md`, `docs/release-readiness.md` |
| GitHub protection | `main` does not require the pull request and checks the development branch does; `scripts/github-protection-apply --apply` has not been run (the release environment first, then the rest once the agent identity and signing key exist) | `docs/github-protection.md` |
| Rename `caller` to `agent_marker` and the push-credential role `lander` to `publisher` | An earlier build is the local commit `c67c750c9` (local branch `hold/w3-renames`). Its changes to `scripts/release-key`, `scripts/github-protection-apply` and `scripts/github-protection` need the guard-code rule in section 5 | `git show c67c750c9` |

## Open from earlier work

| Item | State | Where |
|---|---|---|
| Lead agents installing login units | Decided, not built; open findings are in the document | `docs/agent-login-unit-install.md` |
| The first source repository of the runtime deploy is any process's choice | With no recorded source (or a checkout that has vanished) the sandbox-excluded `poolhouse runtime ensure --checkout PATH` records PATH and builds it outside the sandbox, build backend and smoke included, and a held `runtime.deploy` gate no longer closes that (it did before the gate left `ensure`). The installers run `ensure` under `POOLHOUSE_NONINTERACTIVE`, which is an agent marker, so refusing marked processes would stop an unattended install: decide what makes the first source the installer's or a person's (a path the installer passes and the account confirms, or a build of it inside the sandbox's confinement), and test that a process an agent started cannot choose it (`docs/runtime-deploy-attack.md`, "First use", states the gap) | `src/poolhouse/runtime_trust.py` (`primary_for`), `docs/runtime-deploy-attack.md` |
| Nothing prunes scratch clones registered as projects | Follow-up from #170: the limit is 256 projects; remove the projects whose folder is gone, and say what happens when the limit is reached, with a test | `src/poolhouse/board/place.py`, `src/poolhouse/workspace/board_cli.py` |
| Any workspace command in an unknown repository hosts a board that syncs to pool devices under the folder's name | Follow-up from #170: decide whether a repository the person did not add is hosted and synced by default, and test the answer | `src/poolhouse/workspace/board_cli.py`, `tests/test_board_first_command.py` |
| Outside a project a subagent is still refused and Codex has no device session | Follow-up from #170: `session.device` serves a session with no project, but not these two; give each a device session or refuse it with the reason, with tests | `src/poolhouse/board/session.py`, `tests/test_board_first_command.py` |
| A session with no agent name gets a different name on the pool board | Follow-up from #170: use one name for one session on every board, with a test | `src/poolhouse/board/session.py`, `src/poolhouse/board/founding.py` |
| A refused or shut-down pool is deleted after 3 days; a compromised pool is sealed read-only and never restorable | Not built | `docs/design-phone-free-pools.md` |
| Session credential sandbox | Finish and prove it | `docs/agent-sandbox.md` |
| Retired session registration | Finish the revival design | `docs/design-session-capabilities.md` |
| Design reviews | Open notes on session capabilities, pool keys and signed ordering | `docs/notes/attack-*.md` |
| `serve()` resolves a draft head or projector asked for as `auto` | `serve(model, draft="auto")` and `mmproj="auto"` hand the word to llama-server, which fails to open a file of that name (issue #40, item 2): resolve both before the lease, with a test | `src/poolhouse/serve/manager.py` |
| Strata pictures | Off: its server reads a file path or an address a request names. Limit it to `data:` pictures, test that a path and an http address are refused, then enable | `src/poolhouse/serve/strata/backend.py` |
| Strata sandbox and Windows install check | `POOLHOUSE_SANDBOX_SERVE` is refused for this engine, Windows runs it unconfined, and no CI job installs it | `src/poolhouse/serve/confined.py` |
| Strata engine choice in the app and delegates | Both serve llama.cpp unless a Strata server is already up, which a session or delegate then takes; no start control in the app, no `poolhouse-delegate start --engine` | `src/poolhouse/fleet/serving.py` |
| Model sharing between devices | No node design: add-device with a model, join-with-code sharing, accept, remove and `fetch` | `docs/pool.md` |
| Test shards between two real devices | Not driven on real hardware, including the Windows inbound-rule prompt | `docs/test-farm.md` |
| Isolated launcher and delegates | Linux and Windows confinement, harder delegate tasks, refusal reporting, egress wiring, the unwired `workspace.task_caps` module, live proof on the installed runtime, older test failures to re-run | `docs/design-isolated-launcher.md`, `docs/harnesses.md` |
| Canned node replies in tests | `test_fleet_plan.py`, `test_setup.py`, `test_fleet_tls.py`, `test_node_health_deadline.py`, `test_node_service_pool.py`, `test_fleet_pausing.py` and `test_fleet_roster.py` answer for the node; replacing them with `two_nodes` needs node-side service unbind | `tests/` |
| `node_key.migrate` passphrase branch | Reported unreachable (the `elif passphrase` arm), not proved. Delete it with its test once confirmed | `src/poolhouse/node_key.py` |
| `bench` builds a `telemetry.Call` itself | `Call.from_reply(reply, 0.0)` in the backend instead of the client's own record | `src/poolhouse/bench/backends.py` |
| Installing at first use works where the `uv` on PATH cannot run | A pyenv shim with no version for the folder exits 127 and the install fails: try that the program runs, else install with Poolhouse's own means, with a test | `src/poolhouse/net/uvinstall.py` |
| The MLX generation test passes with every `mlx-lm` that is allowed | With 0.31.3, which `pyproject.toml` allows, generation refuses a `stream` argument and the test fails | `tests/test_train_mlx_tools.py` |
| Every documented variable is read by the source or listed as external | The test fails for `POOLHOUSE_TEST_OPENCODE`, which only a test reads | `tests/test_documented_env_vars.py`, `docs/harnesses.md`, `docs/switches.md` |
| A chat view test of the pool page fails now and then | Find why and fix it | `tests/test_fleet_page.py` |
| Functions and one protocol nothing calls in the library | Delete them, one card each | `src/poolhouse` |
| Three functions over 80 statements in the world and CSV import code (`consistency`, `_buckets`, `imported`) | Split each where it changes subject, behaviour unchanged | `src/poolhouse/world`, `src/poolhouse/ingest` |
| A delegate's sandbox cannot run a test that opens a graph store (its full-text extension is downloaded at first use and the box has no network), nor the node contract tests (the box leaves out `contracts/node/domains/credentials.toml`) | Give the box the installed extension and that source file, then card the `absorb` and `tidy` splits | `src/poolhouse/graph/store.py`, `src/poolhouse/isolation` |
| `contracts/node/retained-features.json` | Mostly paths of deleted code; no script, source or test reads it, but other files in `contracts/` cite it with a sha256, so deleting it means rewriting those pins | `contracts/node/` |
| `scripts/sync-dev` | Its own shell fast-forward beside `scripts/primary_sync.py`; merging them changes messages `tests/test_sync_dev.py` asserts and adds a Python dependency to a script for a plain clone | `scripts/sync-dev` |

## Not in the first release

The Box enforcer, decoys, two-box layering and lab mode.
