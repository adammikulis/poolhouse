# Handoff

The backlog, highest priority first. Take work from the numbered tiers top down; a paused tier starts only when the owner asks. Delete a row in the change that lands it and add nothing finished. A row under the later headings is reconciled against the code before anyone acts on it.

A branch named below without a pull request is on GitHub and unmerged, except one called local. Every item needs an accepting review of its exact commit before it lands; security items also need an attack pass.

A row's sessions for the local model are jobs in [docs/jobs](docs/jobs/README.md), worked by `poolhouse job backlog`; a job has no place or state of its own.

## 0. 0.3.0: core flows proven (active)

The bar and its checked state are in [docs/release-readiness.md](docs/release-readiness.md). No new features until the core flows work on the real devices, each with a daily automatic check. No sandbox around the owner's own agents; keep what stops other devices and outsiders. Everything under the later headings is not in 0.3.0.

| Release step, in order | Next | Where |
|---|---|---|
| Merge ready work | Review and merge #318, #319; finish the draft #268 | `docs/landing.md` |
| Install the one-job rename once | Merge `integration/jobs` into `0.3dev`, `poolhouse runtime ensure`, restart `poolhouse-traind` (its first start clears the old state), `poolhouse pool found`; check live that a job of each kind runs, stops and shows in the app | `docs/design-job-rename.md` |

A check that cannot run says why and stops nothing; every held state has one release that always works, with a test; done means proven on the installed devices; fewer branches at once.

| Flow, in order | Next | Where |
|---|---|---|
| Updates need nothing from a person | The host follows the selected runtime itself and says what it waits for. The service manager starts the replacement. Open: live proof on Mac and Windows; a Windows home from the older login-task installer is not handed back | `src/poolhouse/build_update.py`, `fleet/updates.py` |
| The local model takes a task, runs its tests and delivers | Live proof of an agent and a backlog job with no sandbox, macOS and Windows; cut self-check steps by cause; allow the glob `**/*`; a continued run's self-check reads the whole branch | `agent_job_review.py`, `guard/unboxed.py` |
| A session on any device uses a model on any pool device | Not built in either direction: a launch takes only a model on its own computer | `src/poolhouse/isolation/gate.py`, `fleet/` |
| Tests run across pool devices | #191 merged. Open: live run on two devices | `docs/test-farm.md` |
| Talk to the local model from the phone | Check app chat from the phone against a pool device's model | `src/poolhouse/fleet/chat_routes.py` |
| An ordinary test run signals no process outside itself | A run-ending check once signalled 216 of 570 processes; keep that rule, with a test | `scripts/testwritedeny.py` |
| Each core flow has a daily automatic check | The device schedules `daily-core-checks` and `daily-card-checks` itself (the card, the host, the app, a local agent round trip, the process-ending helper), on until `poolhouse features disable daily-checks`. Live proof on the installed Mac and Windows: each check's answer on the Scheduled page, a failing one made to fail once, a Cancel that stays cancelled | `docs/schedules.md`, `src/poolhouse/schedule/checks.py` |
| The local model's jobs never run dry | Mechanical jobs (tests for untested modules, a long function split, exceptions named, a document corrected): work them in turn; write the next batch before the last runs | `docs/jobs/` |

| Release step, after the flows | Next | Where |
|---|---|---|
| Full suites and installers pass | The nightly full run, release dry run and pool check fail on `main`: land #318, run them on the development branch and fix what is red | `.github/workflows` |
| Windows app window | `release-dry-run.yml` job `upgrade-app` (windows) fails: the window starts `poolhouse-headless.exe --root C:\Users\...\.poolhouse\traind`, WSL's daemon refuses a launch secret on a Windows mount, and the window reads its identity secret from the Windows side. Fresh installs fail too. Then drop `continue-on-error` there | `app/src-tauri/src/main.rs`, `src/poolhouse/fleet/launch_secret.py`, `src/poolhouse/fleet/wsl.py` |
| Release signing key | `scripts/release-key create --write` needs the owner's approval and the `release` environment. Every pin and trusted build roots in it | `docs/person-delegation.md` |
| GitHub protection | `scripts/github-protection --check` reports 12 findings. `scripts/github-protection-apply --apply` needs the owner's approval: the release environment first, the rest once the agent identity and signing key exist | `docs/github-protection.md` |
| Promote to `main` | Owner approval | `docs/release.md` |

## 1. Speed of the local model (paused)

| Order | Item | Next | Where |
|---|---|---|---|
| 1 | A long agent run keeps the server's prompt cache | Merged. Open: with the model server restarted on the installed build, rerun a long agent task as the live proof | #113 |
| 2 | Current llama.cpp with the newest draft head serves Qwen3.8-Flash-Next by default | Merged. Open: live proof of head choice, fallback and reuse on the real model, clean speed compared with the older fork, attack pass on the automatic head download | #120, branch `backup/bench-engines` |
| 3 | Strata engine | Served on a Windows 24 GB card (`unsloth-ud-iq2_xs`, context 262,144, MTP, 64 to 111 tok/s). Open: the same on the Apple silicon computer with MTP and DFlash2 beside llama.cpp; the Windows measurements are in #180's rows below | #116, `docs/strata.md` |
| 4 | Faster serving settings the measurements show, then the 27B quant comparisons | Measure with a job with a schedule once the device is free | `docs/schedules.md`, `docs/examples/qwen3.8-27b-quants.queue` |
| 4a | A model server shares one context among its slots: 1M tokens, 8 slots, at most 512k a session, and agents choose no size | Owner approved. Fix the small-machine test, check `/props` `n_ctx` on a live server, review; after installing, restart the Qwen4 server at 1M (also approved) and verify | #492 |
| 4b | Find the fastest way to run Qwen4-35B-A3B on an Apple silicon computer | After 4a. Measure llama.cpp (and Q4) against oMLX, MTPLX, Kapitsa, mlx-vlm, Strata and Splash, through leases, one at a time, on real prompts (`bench speed --prompt-file`): prefill, decode, time to first token at 4K to 256K, cache reuse, 4 streams, sustained, tool calls. Downloads are approved for testing only; a new default or trusted publisher needs the owner | `docs/model-benchmarks.md`, `src/poolhouse/serve/python_engines.py` |
| 5 | Backlog runner follow-ups | Start the next job while a finished one is rechecked, same verdict; a module that exits 0 early must not pass; a stop that fails must not mark the job ready; a lead whose terminal was killed reads as live | `src/poolhouse/backlog_check.py`, `src/poolhouse/backlog_run.py` |
| 6 | An agent is cut off only for want of progress | Live proof of narrower later reviews and the repeat note. Replace or justify the fixed limits: `SHELL_DEFAULT_S`, `SHELL_MAX_S`, 120 s a git call, `MOST_SECONDS`, `MOST_RUNS`, `FOLDER_BYTES`, the 30 s capture stall. Tell a fix pass what its reviewer ran | `agent_job_review.py`, `isolation/environment.py`, `agent_task_candidate.py` |
| 7 | One agent toolbox for every harness: send and ask any agent by name, read and reply, notes, project memory and backlog jobs, one implementation behind command and tools | Design and build | `src/poolhouse/lead_bridge.py`, `src/poolhouse/isolation/session_verbs.py` |
| 8 | A session on `--on URL` holds a lease on this computer's server | Hold a lease for the session, with a test. A stopped attempt found: the fit check raises before an adopt-only lease, and `ServerFailed` and `BrokerError` escape the session | `src/poolhouse/harnessing.py` |
| 9 | One private-folder helper replaces `mkdir(mode=0o700)` | On Windows that mode grants the system and administrators too, so folders made so fail `windows_private.problem` (#174, #177 fixed two). Give the ~94 places one helper that restricts the folder, with a test | `src/poolhouse`, `runtime.protect` |
| 10 | `runtime ensure --checkout PATH` from a clone on a non-development branch | Fails with "git rev-parse failed: fatal: Needed a single revision": name the branch it needs, with a test | `src/poolhouse/runtime_source.py`, `runtime_trust.py` |
| 11 | Failing on development in the person-session red-team tests | Four other failures: a terminal-case helper reads the pty after the child exits; two connect tests' fixture does not share the project; a forged-headers test gets 401, not 403. Also stale: the `[False-False]` expectation and the coverage-map note for `human:fleet/launch_open.py:_open` | `tests/test_redteam_person_session.py`, `docs/redteam/coverage-map.toml` |
| 11a | Two serving tests fail on development | `TestLaunchRefusal::test_one_line_per_flag` and `TestStartRunsPreflight::test_a_failing_preflight_stops_the_launch` | `tests/test_serve_backend.py`, `tests/test_serve_preflight.py` |
| 12 | `strata-proof` adopts a running Strata server and sizes prompts by the server's count | It starts a second ~40 GiB server beside a running one and assumes 4 characters a token (this tokenizer gives ~2.8), so its 245,000 step exceeds 262,144: reuse the server, take lengths from it, with tests | `src/poolhouse/serve/strata/proof.py` |
| 13 | The first lease on a fresh Windows runtime races its library install | Failed once with "the libraries could not be installed" although they had; a retry started. Wait for the install, with a test | `src/poolhouse/serve/strata` |
| 14 | A Mac node cannot dial a Windows node that dials it | The Mac node's dial to the Windows device fails with `io: No route to host (os error 65)` while `nc` from a Mac shell connects and `poolhouse-node permission` reports Local Network access granted from the shell: likely the node process's own macOS Local Network grant after a rebuild. Find which program holds the grant, make the node report a missing grant by name, with a test | `poolhouse-node permission`, `src/poolhouse/node_permission.py` |

## 2. Security of pool membership (paused)

| Item | Next | Where |
|---|---|---|
| Close the remaining gaps that let a contrived command print what the person folder holds | Listed in the review record of #497; one is new with it. Fix each with a test, then an attack pass | `src/poolhouse/protectedwrites.py` |
| Joining a pool needs an explicit choice, and the serving device decides who gets a board | Merged, attack pass done. Open: `scripts/pool-check` and proof on two computers | #118 |
| A device that left and is admitted again without a code starts with no shared boards | An admit from before the leave still counts as vouching for it: count only vouched admits since the last leave, with a test | `app/poolhouse-node/src/gov/roster.rs` |

## 3. Devices work together (paused)

The aim is one phone app, and Mac and Windows apps, ready to pair; the owner is told when all three are.

| Item | Next | Where |
|---|---|---|
| Another device's bench jobs (refused to members: the bench starts a model server and writes the measuring store, neither boxed); jobs on a member device on Windows (no box there, so refused) | Box the bench and its model server, then let members measure; the Windows box | `src/poolhouse/fleet/api.py` (`/bench`), `src/poolhouse/isolation/member_box.py` |
| Live proof of member compute between two real devices of the owner's pool | Bind, run a job, chat, and read files across the owner's Mac and PC | `docs/pools-and-serving.md` |
| Windows runs natively, without WSL (the branch also holds the macOS telemetry fix, #112) | Pull request, green Windows installer check, install over an older release, then confinement of the model server and agents | branch `worktree-agent-adc2b4ba43534d41d` |
| Phone linking to a computer, including native Windows | Attack pass of the Windows permission changes; take its Windows fixes into the native branch | #111 |
| Android app (landed in `app/android`: opens unlinked, directs a linked computer, chats with a model on the phone) | Join or found a pool from the app, guest and device-uses screens; run it against a real computer once #111 lands, and on a physical phone (none has run it) | `app/android/README.md`, #111, branch `feat/android-node-mode` |
| Approvals in the app for the actions a person chooses (the rule is in `AGENTS.md`) | Build it in the new app: choices all start off, a request shows exactly what will happen, no answer means no action. Keep the node's approval protocol; the old Java approval app and its native library are gone from `app/android` | `docs/phone-approval.md`, `app/poolhouse-node/src/gov/`, `app/android/` |
| Phone node runs no code from other devices | Wire the node module into the app | branch `backup/phone-node` |
| VM prototype for the phone, not wired in | Review and land as a prototype | #119 |

## 4. New features (paused)

| Item | Next | Where |
|---|---|---|
| Private compute-only guest access with a one-scan join | #165 merged. Open: app screens; one shared server keeping each person's context apart | `src/poolhouse/guest` |
| Tailscale inside Poolhouse | Compile the helper, daemon control, sign-in and share screens | #115 (draft) |
| Screens saying what each device can do | Show only what works across devices | #117 |

## 5. Landing, checks and friction (paused)

| Item | Next | Where |
|---|---|---|
| Merge-time checks and a bounded hung test | Second reader for the merged files | #99 |
| Tests and uninstalled copies are refused the real state folders | Finish the test run, attack pass; remove the development-linked install just before merging | #104 |
| `tests/test_trees.py` writes the real node state | On development too: its `ENV`, taken at import, keeps the real home, so `scripts/worktrees` runs host `main-<hash>` boards there; build it per test | `tests/test_trees.py` |
| Risk-tiered reviews in the merge check, then reviewed branches editing guard code | Pull request and attack pass for the first; the second lands after it | branch `worktree-agent-a46c203791603610b`, branch `backup/guard-rule` |
| The guard and the rule on a person's global settings agree | The owner decides | `tests/test_protected_writes.py` |
| Comparison of agent-to-agent protocols (the tried protocol did not pass; its code stays unmerged) | Land only the comparison document | branch `backup/acp-trial` |
| Failing on development | The macOS affected-tests job does not fetch the Prism archive; #99 holds a fix | #99 |
| The commit hooks' name list and the guard's handling of `llama-server --help` | Fix both | `scripts/hooks` |
| A workspace command a hook runs starts quickly: importing the command takes about 0.4 s (900 modules), and SubagentStart runs three in turn (2 s a helper) | Import each command's module when that command runs, and `board.client` without the updater and sandbox modules; budget the module count | `src/poolhouse/workspace/cli.py`, `src/poolhouse/node_launch.py`, `scripts/hooks/claude-subagent-start` |

## 6. Later

| Item | Where |
|---|---|
| Native-speed isolated code execution on the phone; starts only when the owner asks | `app/phone-isolation/README.md` in #119 |
| macOS signing certificate opt-in; images and other input across the product; macOS read-ahead patch for llama.cpp; Splash engine trial; agent runs visible in the app; alerts on unanswered agent questions; remaining browser failures | |

## Open from earlier work

| Item | State | Where |
|---|---|---|
| Rename `caller` to `agent_marker` and the push-credential role `lander` to `publisher` | An earlier build is the local commit `c67c750c9` (local branch `hold/w3-renames`). Its changes to `scripts/release-key`, `scripts/github-protection-apply` and `scripts/github-protection` need the guard-code rule in section 5 | `git show c67c750c9` |
| Lead agents installing login units | Decided, not built; open findings are in the document | `docs/agent-login-unit-install.md` |
| Any workspace command in an unknown repository hosts a board that syncs to pool devices under the folder's name | Follow-up from #170: decide whether a repository the person did not add is hosted and synced by default, and test the answer | `src/poolhouse/workspace/board_cli.py`, `tests/test_board_first_command.py` |
| Outside a project a subagent is still refused and Codex has no device session | Follow-up from #170: `session.device` serves a session with no project, but not these two; give each a device session or refuse it with the reason, with tests | `src/poolhouse/board/session.py`, `tests/test_board_first_command.py` |
| A session with no agent name gets a different name on the pool board | Follow-up from #170: use one name for one session on every board, with a test | `src/poolhouse/board/session.py`, `src/poolhouse/board/founding.py` |
| A refused or shut-down pool is deleted after 3 days; a compromised pool is sealed read-only and never restorable | Not built | `docs/design-phone-free-pools.md` |
| Retired session registration | Finish the revival design | `docs/design-session-capabilities.md` |
| Design reviews | Open notes on session capabilities, pool keys and signed ordering | `docs/notes/attack-*.md` |
| Strata pictures | Off: its server reads a file path or an address a request names. Limit it to `data:` pictures, test that a path and an http address are refused, then enable | `src/poolhouse/serve/strata/backend.py` |
| Strata Windows install check | No CI job installs it | `src/poolhouse/serve/strata` |
| Strata engine choice in the app and agents | Both serve llama.cpp unless a Strata server is already up, which a session or agent then takes; no start control in the app, no `poolhouse job start --engine` | `src/poolhouse/fleet/serving.py` |
| Model sharing between devices | No node design: add-device with a model, join-with-code sharing, accept, remove and `fetch` | `docs/pool.md` |
| Test shards between two real devices | Not driven on real hardware, including the Windows inbound-rule prompt | `docs/test-farm.md` |
| Canned node replies in tests | `test_fleet_plan.py`, `test_setup.py`, `test_fleet_tls.py`, `test_node_health_deadline.py`, `test_node_service_pool.py`, `test_fleet_pausing.py` and `test_fleet_roster.py` answer for the node; replacing them with `two_nodes` needs node-side service unbind | `tests/` |
| The MLX generation test passes with every `mlx-lm` that is allowed | With 0.31.3, which `pyproject.toml` allows, generation refuses a `stream` argument and the test fails | `tests/test_train_mlx_tools.py` |
| `scripts/sync-dev` | Its own shell fast-forward beside `scripts/primary_sync.py`; merging them changes messages `tests/test_sync_dev.py` asserts and adds a Python dependency to a script for a plain clone | `scripts/sync-dev` |
| Launcher recovery runs no working-tree source | With no usable runtime the launcher starts `runtime ensure` with the recorded checkout's `src` on `PYTHONPATH`, so whatever branch is checked out there runs unattended; run the published commit or a verified tree instead | `src/poolhouse/runtime.py` |
| The checkout environment repair holds its folders on Windows | There it checks each folder and then writes by path, so a folder swapped for a junction in between is followed; hold the folders open without delete sharing, and prove it and the repair on a Windows device | `src/poolhouse/runtime_checkout_env.py` |

## Not in 0.3.0

Phone founding, further governance slices, the Android app, guest access, Tailscale, native Windows, the macOS signing certificate, the Box enforcer, decoys, two-box layering and lab mode.
