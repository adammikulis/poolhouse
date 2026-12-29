# Handoff

The backlog, highest priority first. Work the numbered tiers top down; a paused tier starts only when the owner asks. Delete a row in the change that lands it. Reconcile a later row against the code before acting.

A branch named without a pull request is unmerged on GitHub unless called local. Each item needs an accepting review of its exact commit; security items also an attack pass.

A row's sessions for the local model are jobs in [docs/jobs](docs/jobs/README.md), worked by `poolhouse job backlog`.

## 0. 0.3.0: core flows proven (active)

Bar and checked state: [docs/release-readiness.md](docs/release-readiness.md). No new features until the core flows work on real devices, each with a daily automatic check. No sandbox around the owner's own agents; keep what stops other devices and outsiders. Everything under the later headings is not in 0.3.0.

| Release step, in order | Next | Where |
|---|---|---|
| Phone: approve or deny (needed for 0.3.0) | Nothing pends on any device yet. Build in order: the person's choices of actions that wait (all off; `autoapprove` leaves those pending); members list and decide each other's requests (they stay on the asking node); a phone key that needs the person's unlock (the device person key is readable by agents); the phone's screen | `app/poolhouse-node/src/approvals`, `src/poolhouse/board/autoapprove.py`, `app/android` |
| Phone: notifications (needed for 0.3.0) | After approve or deny: `NodeService` posts one when a member's request arrives | `app/android` |
| Phone: see and direct other devices' work (needed for 0.3.0) | `/ui/agent-jobs` answers only its own daemon, and a member sees only the jobs it asked for. Needs a member-to-member route for the owner's own devices to list runs, read events and steer, and the phone page to draw them | `src/poolhouse/fleet/agent_job_routes.py`, `member_view.py`, `app/android` |
| Phone: lend its model (needed for 0.3.0) | Same | `app/android/llm` |
| Phone key attestation; add and remove requests | Same | `app/poolhouse-node` |
| Windows runs without WSL (required) | Open: a person's fresh install and signed-in window; WSL as a pool device (`device_setup.py`) | `app/`, `packaging/` |
| Window quit leaves the Windows daemon running | Stop it too, keeping jobs | `app/src-tauri/src/daemon.rs` |
| A source install's Windows daemon lacks pool actions | Give the login task them | `fleet/launch.py` |
| The Windows setup is unsigned, with no firewall rule | Sign it; open the port | `app/src-tauri/windows/` |
| macOS and Linux apps use no keystore | `security` must raise no dialog | `real_machine.py` |
| Windows model servers outlive the daemon | Re-cut the job object of #146 (`0dcb37d28`) | `serve/` |
| A sandboxed coding agent starts on Windows | Lost with the WSL path: it does not start natively. A protection never blocks a core feature: run it, the pull request saying what is not covered | `src/poolhouse/sandbox/windows.py` |
| Remove the last agent script | Once installed runtimes all smoke-test with `poolhouse workspace`, delete the `poolhouse-workspace` script and move its callers (hooks, guards, messages, the node's messages, agent hooks) to the routed form | `pyproject.toml`, `scripts/hooks/`, `src/poolhouse/agent_hooks.py` |
| Prove the one-job rename | Check live that a job of each kind runs, stops and shows in the app | `docs/design-job-rename.md` |

A check that cannot run says why and stops nothing; every held state has a tested release that always works; done means proven on installed devices; fewer branches at once.

| Flow, in order | Next | Where |
|---|---|---|
| Updates need nothing from a person | The host follows the selected runtime, says what it waits for, and the service manager starts the replacement. Open: live proof on Mac and Windows; a Windows home from the older login-task installer is not handed back | `src/poolhouse/build_update.py`, `fleet/updates.py` |
| A hung older daemon keeps port 8770 after an update | `runtime restart-host` stops at no `/health` answer: end it without a person | `runtime_host.py` |
| The local model takes a task, runs its tests and delivers | Live proof of an agent and a backlog job with no sandbox, macOS and Windows; cut self-check steps by cause; allow the glob `**/*`; a continued run's self-check reads the whole branch | `agent_job_review.py`, `guard/unboxed.py` |
| A job that only repeats itself ends | A local job's self-check looped for 2h45m (2,700 turns, the same missing-file read 157 times; the tool warned each time) and the no-progress check never ended it. Repeated identical results should count as no progress | `agent_job_resume.py` |
| A session on any device uses a model on any pool device | Not built in either direction: a launch takes only a model on its own computer | `src/poolhouse/isolation/gate.py`, `fleet/` |
| `serve up` of a listed model needs `--context` | Without it, `hf:owner/repo/file.gguf` raises a traceback: "not a GGUF file on this machine" | `serve/fitted.py` |
| `serve up` on Windows is not announced to the fleet | `[WinError 32]`, a file in use | `fleet/serving.py` |
| A shared-board message from another computer skips the inbox | It shows only in `digest`, full of the sender's old queue-doctor announcements. Wanted: a message from another computer's agent reaches the inbox and wakes it | `app/poolhouse-node` |
| Tests run across pool devices | #191 merged. Open: live run on two devices, including the Windows inbound-rule prompt | `docs/test-farm.md` |
| Talk to the local model from the phone | Check app chat from the phone against a pool device's model | `src/poolhouse/fleet/chat_routes.py` |
| Phone and devices reach the pool away from home, automatically | Tailscale in the node, proven between two processes; next: member traffic over it, keys in the join, Android, real phone | `docs/tailscale.md` |
| An ordinary test run signals no process outside itself | A run-ending check once signalled 216 of 570 processes; keep that rule, with a test | `scripts/testwritedeny.py` |
| Each core flow has a daily automatic check | See [schedules.md](docs/schedules.md), "Open work" | `docs/schedules.md`, `src/poolhouse/schedule/checks.py` |
| `poolhouse doctor --live` proves the installed setup works | On the installed build: start the daemon's job path, lease a real model, send one chat, stop it. `poolhouse test` stays the only test command | `src/poolhouse/doctor.py` |
| The local model's jobs never run dry | Work mechanical jobs (tests, function splits, named exceptions, document fixes) in turn; write the next batch before the last runs | `docs/jobs/` |
| Pick the local model and quant by finished work an hour | See [model-benchmarks.md](docs/model-benchmarks.md) §8 | `docs/agent-policy.md`, section 6 |

| Release step, after the flows | Next | Where |
|---|---|---|
| Full suites and installers pass | The nightly full run, release dry run and pool check fail on `main`: run them on the development branch and fix what is red | `.github/workflows` |
| Release signing key | `scripts/release-key create --write` needs the owner's approval and the `release` environment. Every pin and trusted build roots in it | `docs/person-delegation.md` |
| GitHub protection | See [github-protection.md](docs/github-protection.md), "Open work" | `docs/github-protection.md` |
| Promote to `main` | Owner approval | `docs/release.md` |

## 1. Speed of the local model (paused)

| Order | Item | Next | Where |
|---|---|---|---|
| 1 | A long agent run keeps the server's prompt cache | Merged. Open: with the model server restarted on the installed build, rerun a long agent task as the live proof | #113 |
| 2 | Current llama.cpp with the newest draft head serves Qwen3.8-Flash-Next by default | Merged. Open: live proof of head choice, fallback and reuse on the real model, clean speed compared with the older fork, attack pass on the automatic head download | #120, branch `feat/adaptive-mtp-bench` |
| 3 | Strata engine | Served on a Windows 24 GB card (context 262,144, MTP). Open: the same on the Apple silicon computer with MTP and DFlash2 beside llama.cpp | #116, `docs/strata.md` |
| 4 | Faster serving settings the measurements show, then the 27B quant comparisons | Measure with a job with a schedule once the device is free | `docs/schedules.md`, `docs/examples/qwen3.8-27b-quants.toml` |
| 4a | One 1M-token context shared by 8 slots, at most 512k a session; agents choose no size (owner approved) | Fix the small-machine test, check a live server's `/props` `n_ctx`, review; after installing, restart the Qwen4 server at 1M (approved) and verify | #492 |
| 4b | Fastest way to run Qwen4-35B-A3B on Apple silicon, after 4a | See [model-benchmarks.md](docs/model-benchmarks.md) §7 | `docs/model-benchmarks.md`, `serve/python_engines.py` |
| 5 | Backlog runner follow-ups | Start the next job while a finished one is rechecked, same verdict; a module that exits 0 early must not pass; a stop that fails must not mark the job ready; a lead whose terminal was killed reads as live | `src/poolhouse/backlog_check.py`, `src/poolhouse/backlog_run.py` |
| 6 | An agent is cut off only for want of progress | Live proof of narrower later reviews and the repeat note. Replace or justify fixed limits: `SHELL_DEFAULT_S`, `SHELL_MAX_S`, 120 s a git call, `MOST_SECONDS`, `MOST_RUNS`, `FOLDER_BYTES`, the 30 s capture stall. Tell a fix pass what its reviewer ran | `agent_job_review.py`, `isolation/environment.py`, `agent_task_candidate.py` |
| 7 | One agent toolbox for every harness: send and ask any agent by name, read and reply, notes, project memory and backlog jobs, one implementation behind command and tools | Design and build | `src/poolhouse/lead_bridge.py`, `src/poolhouse/isolation/session_verbs.py` |
| 8 | A session on `--on URL` holds a lease on this computer's server | Hold a lease for the session, with a test. Stopped attempt: fit-check and broker errors escape the session | `src/poolhouse/harnessing.py` |
| 9 | One private-folder helper replaces `mkdir(mode=0o700)` | On Windows that mode grants the system and administrators too, so folders made so fail `windows_private.problem`. Give the ~94 places one helper that restricts the folder, with a test | `src/poolhouse`, `runtime.protect` |
| 10 | `runtime ensure --checkout PATH` from a clone on a non-development branch | Fails with "git rev-parse failed: fatal: Needed a single revision": name the branch it needs, with a test | `src/poolhouse/runtime_source.py`, `runtime_trust.py` |
| 11 | `poolhouse test --confine` refuses every run | The broker adds runner plugins that the confined selector check does not admit ("unadmitted pytest plugin or worker option"). With that fixed, run `test_kernel_selector_admission.py` and `test_test_kernel_isolation.py` | `scripts/testrun.py`, `scripts/testcommand.py`, `scripts/testkit/kernel_isolation.py` |
| 12 | `strata-proof` adopts a running Strata server and sizes prompts by the server's count | See [strata.md](docs/strata.md), "Open work" | `src/poolhouse/serve/strata/proof.py` |
| 13 | The first lease on a fresh Windows runtime races its library install | It failed once though they installed. Wait for the install, with a test | `src/poolhouse/serve/strata` |
| 14 | A Mac node cannot dial a Windows node that dials it | Likely the node's macOS Local Network grant (#493). Direct since 2026-12-28; check which side dialled | `src/poolhouse/node_permission.py` |

## 2. Security of pool membership (paused)

| Item | Next | Where |
|---|---|---|
| A contrived command can still print what the person folder holds | Fix each gap in the review record of #497 with a test, then an attack pass | `src/poolhouse/protectedwrites.py` |
| Joining a pool needs an explicit choice, and the serving device decides who gets a board | Merged, attack pass done. Open: `scripts/pool-check` and proof on two computers | #118 |
| A device that left and is admitted again without a code starts with no shared boards | An admit from before the leave still counts as vouching for it: count only vouched admits since the last leave, with a test | `app/poolhouse-node/src/gov/roster.rs` |
| Sharing a project's board (#593) leaves three gaps, none worse than before | Members learn unshared boards' names from share rows on `pool`; a board made again at the same path stays shared; a process with no parent token counts as a main session | `sharing.json`, `app/poolhouse-node` |

## 3. Devices work together (paused)

Aim: one phone app, and Mac and Windows apps, ready to pair; tell the owner when all three are.

| Item | Next | Where |
|---|---|---|
| Another device's bench jobs (refused to members: the bench starts a model server and writes the measuring store, neither boxed); jobs on a member device on Windows (no box there, so refused) | Box the bench and its model server, then let members measure; the Windows box | `src/poolhouse/fleet/api.py` (`/bench`), `src/poolhouse/isolation/member_box.py` |
| Live proof of member compute between two real devices of the owner's pool | Bind, run a job, chat, and read files across the owner's Mac and PC | `docs/pools-and-serving.md` |
| Android app | Found a pool from the app; run it on a physical phone | `app/android/README.md` |

## 4. New features (paused)

| Item | Next | Where |
|---|---|---|
| A Code view in the app, phone and desktop | OpenCode starts only from the terminal (`poolhouse-opencode`) and agent jobs. Pick a project and model, watch and steer the agent with its edits and test results; a phone shows a session running on a pool device. Start after #489 | `fleet/web/components/agent-jobs-view.html`, `docs/harnesses.md` |
| Keep the vision projector in system RAM when the card is short (`--no-mmproj-offload`) | Images stay and the context gets the VRAM; `models fit` counts it and serving picks it by itself | `src/poolhouse/serve` |

## 5. Landing, checks and friction (paused)

| Item | Next | Where |
|---|---|---|
| Bounded hung test, merged-file checks, and the macOS affected-tests job fetching the Prism archive | Re-cut small from closed #99 | `fix/merge-checks-and-hang` at `4b44c990c17fecf71bb16213317f04185de69d90` |
| `tests/test_trees.py` writes the real node state | On development too: its `ENV`, taken at import, keeps the real home, so `scripts/worktrees` runs host `main-<hash>` boards there; build it per test | `tests/test_trees.py` |
| Reviewed branches may edit guard code | Pull request and attack pass | branch `backup/guard-rule` |
| The guard and the rule on a person's global settings agree | The owner decides | `tests/test_protected_writes.py` |
| Comparison of agent-to-agent protocols (the tried protocol did not pass; its code stays unmerged) | Land only the comparison document | branch `backup/acp-trial` |
| The commit hooks' name list and the guard's handling of `llama-server --help` | Fix both | `scripts/hooks` |
| A workspace command a hook runs starts quickly: importing the command takes about 0.4 s (900 modules), and SubagentStart runs three in turn (2 s a helper) | Import a command's module only when it runs, `board.client` without updater and sandbox; budget the module count | `src/poolhouse/workspace/cli.py`, `src/poolhouse/node_launch.py`, `scripts/hooks/claude-subagent-start` |

## 6. Later

| Item | Where |
|---|---|
| Native-speed isolated code execution on the phone; only when the owner asks | `app/phone-isolation/README.md` in #119 |
| Images and other input across the product; macOS read-ahead patch for llama.cpp; Splash engine trial; agent runs visible in the app; alerts on unanswered agent questions; remaining browser failures | |
| Screens saying what each device can do; show only what works across devices | closed #117, `worktree-agent-a3f9c2fffe47ea6c0` `c1d3c00c09774e01735faecc3add95ada5c7e7f2` |
| macOS signing certificate opt-in | closed #152, `feat/macos-signing` `e6674cf850dc88186fac59c2da408b5f45996e06` |
| Phone VM prototype, not wired in | closed #119, `feat/phone-isolation-prototype` `f064aeed90df84ad9f881fb6633884bacd7b7b84` |
| Send a signed message into a running Claude Code session; sessions list not waiting for a slow board (`bbf2b9bf6`) | closed #509, `feat/phone-api` `c398d7bde7570e18ffffe3ae314d916af754e66b` |
| The phone as a test worker | `backup/phone-node` `0016cae7879f0d059cc3bbeacecdd6302ecd9df8` |

## Open from earlier work

| Item | State | Where |
|---|---|---|
| Rename `caller` to `agent_marker` and the push-credential role `lander` to `publisher` | An earlier build is the local commit `c67c750c9` (local branch `hold/w3-renames`). Its changes to `scripts/release-key`, `scripts/github-protection-apply` and `scripts/github-protection` need the guard-code rule in section 5 | `git show c67c750c9` |
| Lead agents installing login units | Decided, not built; open findings are in the document | `docs/agent-login-unit-install.md` |
| Outside a project a subagent is still refused and Codex has no device session | Follow-up from #170: `session.device` serves a session with no project, but not these two; give each a device session or refuse it with the reason, with tests | `src/poolhouse/board/session.py`, `tests/test_board_first_command.py` |
| A session with no agent name gets a different name on the pool board | Follow-up from #170: use one name for one session on every board, with a test | `src/poolhouse/board/session.py`, `src/poolhouse/board/founding.py` |
| A refused or shut-down pool is deleted after 3 days; a compromised pool is sealed read-only and never restorable | Not built | `docs/design-phone-free-pools.md` |
| Retired session registration | Finish the revival design | `docs/design-session-capabilities.md` |
| Design reviews | Open notes on session capabilities, pool keys and signed ordering | `docs/notes/attack-*.md` |
| Windows: a cancel cannot wake a blocked TLS handshake or body read from a silent peer that never closes; with no timeout, a chat Stop can hang | Follow-up to #590; `CancelIoEx` on the socket is untested | `src/poolhouse/fleet/chat_stream.py` |
| Strata pictures | Off: its server reads a file path or an address a request names. Limit it to `data:` pictures, test that a path and an http address are refused, then enable | `src/poolhouse/serve/strata/backend.py` |
| Strata Windows install check | No CI job installs it | `src/poolhouse/serve/strata` |
| Strata engine choice in the app and agents | See [strata.md](docs/strata.md), "Open work" | `src/poolhouse/fleet/serving.py` |
| Model sharing between devices | No node design: add-device with a model, code sharing, accept, remove, `fetch` | `docs/pool.md` |
| Canned node replies in tests | `test_fleet_plan.py`, `test_setup.py`, `test_fleet_tls.py`, `test_node_health_deadline.py`, `test_node_service_pool.py`, `test_fleet_pausing.py` and `test_fleet_roster.py` fake the node; `two_nodes` needs node-side service unbind | `tests/` |
| The MLX generation test passes with every `mlx-lm` that is allowed | With 0.31.3, which `pyproject.toml` allows, generation refuses a `stream` argument and the test fails | `tests/test_train_mlx_tools.py` |
| `scripts/sync-dev` | Duplicates `scripts/primary_sync.py`; merging changes messages `tests/test_sync_dev.py` asserts and adds Python to a plain-clone script | `scripts/sync-dev` |
| Launcher recovery runs no working-tree source | With no usable runtime, `runtime ensure` runs the recorded checkout's `src`, whatever branch is there, unattended; run the published commit or a verified tree | `src/poolhouse/runtime.py` |
| The checkout environment repair holds its folders on Windows | It checks each folder then writes by path, following a junction swapped in between; hold folders open without delete sharing; prove both on Windows | `src/poolhouse/runtime_checkout_env.py` |

## Not in 0.3.0

Phone founding, further governance slices, Linux as a supported platform, the macOS signing certificate, the Box enforcer, decoys, two-box layering and lab mode. Guest access is being removed: a friend joins the pool as a member.
