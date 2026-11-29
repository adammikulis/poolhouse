# Handoff

The backlog, highest priority first. Take work from the numbered tiers top down; a paused tier starts only when the owner asks. Delete a row in the change that lands it and add nothing finished. A row under the later headings is reconciled against the code before anyone acts on it.

A branch named below without a pull request is on GitHub and unmerged, except one called local. Every item needs an accepting review of its exact commit before it lands; security items also need an attack pass.

A row's sessions for the local model are cards in [docs/cards](docs/cards/README.md), worked by `poolhouse-delegate cards`; a card has no place or state of its own.

## 0. A delegate runs every test it is assigned, safely (active)

| Item | Next | Where |
|---|---|---|
| A delegate runs any assigned test | Owner order; #150. Open: run the whole suite the delegate way in chunks and fix failures (one run projected past the 4 h cap); attack pass on `isolation/nest.c` (starts outside the fence, can be handed a bootstrap port); prove a real model and a live delegate box; no outside network | `src/poolhouse/isolation`, `scripts/delegate_suite.py` |
| The kernel refuses an ordinary test run any signal to a process outside its own sandbox | A run-ending check signalled 216 of one computer's 570 processes, its browser and system agents among them. A delegate's fenced runs refuse it (`isolation/test_fence.py`); add that rule to the profile ordinary runs are under, with a test that an outside process is refused | `scripts/testwritedeny.py` |

## 1. Speed of the local model (active)

| Order | Item | Next | Where |
|---|---|---|---|
| 1 | A long delegate run keeps the server's prompt cache | Merged. Open: with the model server restarted on the installed build, rerun a long delegate task as the live proof | #113 |
| 2 | Current llama.cpp with the newest draft head serves Qwen3.8-Flash-Next by default | Merged. Open: live proof of head choice, fallback and reuse on the real model, clean speed compared with the older fork, attack pass on the automatic head download | #120, branch `backup/bench-engines` |
| 3 | Strata engine | Served on a Windows 24 GB card (`unsloth-ud-iq2_xs`, context 262,144, MTP, 64 to 111 tok/s). Open: the same on the Apple silicon computer with MTP and DFlash2 beside llama.cpp; the Windows measurements are in #180's rows below | #116, `docs/strata.md` |
| 4 | Faster serving settings the measurements show, then the 27B quant comparisons | Scheduled jobs first need three failing tests settled and an attack pass | #107, `docs/examples/qwen3.8-27b-quants.queue` |
| 5 | Card runner follow-ups | Start the next card while a finished one is rechecked (the model idles 35 to 81 s a card), with the verdict unchanged. Tighten the check the runner reruns: what its confinement reaches, and a module that exits 0 early counting as a pass. A lead whose terminal was killed without ending the session reads as live; a stop that fails marks the card ready; decide whether a delegate's session should place the process that started it | `src/poolhouse/cards_check.py`, `src/poolhouse/cards_run.py` |
| 6 | A delegate is cut off only for want of progress | Live proof on the real model of narrower later reviews, the box facts in a reviewer's brief and the repeat note (a first review of 640 turns repeated 170 of 399 calls after its compaction; whether the note ends that is unmeasured). Fixed limits still in code cards may not change: a shell command's 180 s default and 600 s most (`SHELL_DEFAULT_S`, `SHELL_MAX_S`), which a card check's wait and the preflight share; 120 s for each git call of `delegate_candidate` and `isolation/test_run`; test runs' `MOST_SECONDS` (4 h) and `MOST_RUNS`; `FOLDER_BYTES` of an unsandboxed copy; the 30 s stall of a source capture and a git that waits on a slow disk without processor time. Replace each with evidence of no progress, or record the harm it prevents. A fix pass is not told what the reviewer already ran. The cards hold what the local model can do | `src/poolhouse/delegate_review.py`, `src/poolhouse/isolation/environment.py`, `src/poolhouse/cards_check.py`, `src/poolhouse/delegate_candidate.py` |
| 7 | One agent toolbox for every harness: send and ask any agent by name, read and reply, notes, project memory and cards, one implementation behind command and tools, replacing the lead-only server | Design, build and attack pass, by a lead: confinement and access rules | `src/poolhouse/lead_bridge.py`, `src/poolhouse/isolation/session_verbs.py` |
| 8 | A session on `--on URL` holds a lease on this computer's server | A harness started with `--on` against a server of this computer takes no lease, so it never stops a card's delegate, and a card starts in any gap over a minute between its requests: hold a lease for the session, with a test | `src/poolhouse/harnessing.py` |
| 9 | One private-folder helper replaces `mkdir(mode=0o700)` | On Windows that mode grants the system and administrators too, so folders made so fail `windows_private.problem` (#174, #177 fixed two). Give the ~94 places one helper that restricts the folder, with a test | `src/poolhouse`, `runtime.protect` |
| 10 | `runtime ensure --checkout PATH` from a clone on a non-development branch | Fails with "git rev-parse failed: fatal: Needed a single revision": name the branch it needs, with a test | `src/poolhouse/runtime_source.py`, `runtime_trust.py` |
| 11 | Failing on development in the person-session red-team tests | Four other failures: a terminal-case helper reads the pty after the child exits; two connect tests' fixture does not share the project; a forged-headers test gets 401, not 403. Also stale: the `[False-False]` expectation and the coverage-map note for `human:fleet/launch_open.py:_open` | `tests/test_redteam_person_session.py`, `docs/redteam/coverage-map.toml` |
| 12 | `strata-proof` adopts a running Strata server and sizes prompts by the server's count | It starts a second ~40 GiB server beside a running one and assumes 4 characters a token (this tokenizer gives ~2.8), so its 245,000 step exceeds 262,144: reuse the server, take lengths from it, with tests | `src/poolhouse/serve/strata/proof.py` |
| 13 | The first lease on a fresh Windows runtime races its library install | Failed once with "the libraries could not be installed" although they had; a retry started. Wait for the install, with a test | `src/poolhouse/serve/strata` |
| 14 | `poolhouse-delegate` on native Windows | `os.getuid` in `validate_storage` (fix written, uncommitted); `whoami` needs a runtime past 908117b; no Windows job object confines a delegate's processes. Open: one delegated task answered and its tests run | `activity/source_snapshot.py`, `windows_private.py` |
| 15 | A Mac node cannot dial a Windows node that dials it | The Mac node's dial to the Windows device fails with `io: No route to host (os error 65)` while `nc` from a Mac shell connects and `poolhouse-node permission` reports Local Network access granted from the shell: likely the node process's own macOS Local Network grant after a rebuild. Find which program holds the grant, make the node report a missing grant by name, with a test | `poolhouse-node permission`, `src/poolhouse/node_permission.py` |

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
| `tests/test_trees.py` writes the real node state | On development too: its `ENV`, taken at import, keeps the real home, so `scripts/worktrees` runs host `main-<hash>` boards there; build it per test | `tests/test_trees.py` |
| Risk-tiered reviews in the merge check, then reviewed branches editing guard code | Pull request and attack pass for the first; the second lands after it | branch `worktree-agent-a46c203791603610b`, branch `backup/guard-rule` |
| The guard and the rule on a person's global settings agree | The owner decides | `tests/test_protected_writes.py` |
| Comparison of agent-to-agent protocols (the tried protocol did not pass; its code stays unmerged) | Land only the comparison document | branch `backup/acp-trial` |
| Failing on development | The macOS affected-tests job: the app build refuses a hosted runner's Swift toolchain, and the Prism archive is not fetched. #99 holds both fixes and leaves the build's demand as it is | #99 |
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
| The first source repository of the runtime deploy is any process's choice | With no recorded source (or a vanished checkout) the sandbox-excluded `ensure --checkout PATH` records and builds PATH outside the sandbox, and a held `runtime.deploy` gate no longer closes that. Refusing agent-marked processes would stop an unattended install if an installer runs `ensure` marked (`POOLHOUSE_NONINTERACTIVE` is a marker; nothing in `packaging/` sets it today, so check): make the first source the installer's or a person's, and test that an agent-started process cannot choose it | `src/poolhouse/runtime_trust.py` (`primary_for`), `docs/runtime-deploy-attack.md` |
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
| The MLX generation test passes with every `mlx-lm` that is allowed | With 0.31.3, which `pyproject.toml` allows, generation refuses a `stream` argument and the test fails | `tests/test_train_mlx_tools.py` |
| Functions and one protocol nothing calls in the library | Delete them, one card each | `src/poolhouse` |
| Three functions over 80 statements in the world and CSV import code (`consistency`, `_buckets`, `imported`) | Split each where it changes subject, behaviour unchanged | `src/poolhouse/world`, `src/poolhouse/ingest` |
| The `absorb` and `tidy` splits are not carded | A delegate now runs the graph store and node contract tests (its `scripts/test` runs outside its box): card both splits | `src/poolhouse/graph/store.py` |
| `contracts/node/retained-features.json` | Mostly paths of deleted code; no script, source or test reads it, but other files in `contracts/` cite it with a sha256, so deleting it means rewriting those pins | `contracts/node/` |
| `scripts/sync-dev` | Its own shell fast-forward beside `scripts/primary_sync.py`; merging them changes messages `tests/test_sync_dev.py` asserts and adds a Python dependency to a script for a plain clone | `scripts/sync-dev` |
| Launcher recovery runs no working-tree source | With no usable runtime the launcher starts `runtime ensure` with the recorded checkout's `src` on `PYTHONPATH`, so whatever branch is checked out there runs unattended; run the published commit or a verified tree instead | `src/poolhouse/runtime.py` |
| The checkout environment repair holds its folders on Windows | There it checks each folder and then writes by path, so a folder swapped for a junction in between is followed; hold the folders open without delete sharing, and prove it and the repair on a Windows device | `src/poolhouse/runtime_checkout_env.py` |

## Not in the first release

The Box enforcer, decoys, two-box layering and lab mode.
