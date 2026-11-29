# Handoff

## Next lead: start here

State at 2026-11-29, development branch 0.3dev.

Merged and installed: reviewed-merge guard (#198, #202); job sharing (#163); delegate sandbox removed (#204); credential-read fix (#200); app message box; lead handover; one local task per model slot (#209); agents list with history and model names (#210). Milestones and heartbeat are removed.

Owner's priorities, in order:
1. App: merged Chat and Work; repos and agents left, conversation in the middle, editable task list on the right; pick any repository by clicking (agent branch and pull request to follow).
2. Local model speed: prompt cache and prompt wording (pull request to follow, then restart the model server through the broker when no task holds it).
3. Every agent finishes without anyone to ask.

Owner's rules today: no protection blocks a core feature; short reports; tasks serial; every delivery installs: `git pull --ff-only` in the primary checkout, `poolhouse runtime ensure`, restart com.poolhouse.traind.

Qwen queue runs one at a time (`poolhouse-delegate status`): claude-52fdc0 faster tests (use `scripts/test quick`), claude-a2b97f fewer wasted steps and benchmarks, claude-e3fe78 task splitting, claude-35d90e draft measurements. Finished runs leave branches `delegate/NAME` to review and merge. Older partial work: `delegate/claude-15bfba`. The card queue is held; `poolhouse-delegate cards release` resumes it. Several finished card branches await review.

Open pull requests: #193 grant-refusal removal (branch `fix/delete-grant-person-refusals` holds Qwen's unfinished fix; a merge is in progress in its worktree); #191 test sharing (Windows session; blocker: a nested sandbox process outlives a run, then rebase); #192 monitoring, parked; others older.

Review rule: the spawning agent records `scripts/lead-review N FULLSHA --verdict accept --note ...`, then `gh pr merge N --merge --delete-branch --match-head-commit SHA`. The gates job judges guard files from development.

The Windows PC session is offline; its card queue stays held until the owner says to resume.

## Backlog

The backlog, highest priority first. Take work from the numbered tiers top down; a paused tier starts only when the owner asks. Delete a row in the change that lands it and add nothing finished. A row under the later headings is reconciled against the code before anyone acts on it.

A branch named below without a pull request is on GitHub and unmerged, except one called local. Every item needs an accepting review of its exact commit before it lands; security items also need an attack pass.

A row's sessions for the local model are cards in [docs/cards](docs/cards/README.md), worked by `poolhouse-delegate cards`; a card has no place or state of its own.

## 0. Core flows work on real devices (active)

Owner order, 2026-11-28: no new features until these work on the real devices, each with a daily automatic check. No sandbox around the owner's own agents; keep what stops other devices and outsiders.

| Cause to fix | Seen | Next |
|---|---|---|
| Stuck states have no way out | A stale lease held a graphics card; a node catching up refused work | Every held state has one release that always works, with a test |
| Features land without real use | Delegates could not run tests; the test runner did not run on Windows | Done means proven on the installed devices |
| Changes pile up in parallel and isolated tests count as working | Branches pile up and isolated tests pass for the wrong reason | Fewer branches at once; live checks decide |

| Flow, in order | Next | Where |
|---|---|---|
| One command and app button frees the graphics card | `poolhouse-serve down` cannot release a lease only the live broker holds | `src/poolhouse/serve` |
| Updates need nothing from a person | Find every step that still needs one | `src/poolhouse/build_update.py` |
| The local model takes a task, runs its tests and delivers | Live proof of a delegate and a card with no sandbox, macOS and Windows; cut self-check steps by cause; allow the glob `**/*` | `delegate_review.py`, `guard/unboxed.py` |
| A session on any device uses a model on any pool device | Not built in either direction: a launch takes only a model on its own computer | `src/poolhouse/isolation/gate.py`, `fleet/` |
| Tests run across pool devices | Close the findings on the open change | #191 |
| Talk to the local model from the phone | App chat against any pool device's model | `app/` |
| An ordinary test run signals no process outside itself | A run-ending check once signalled 216 of 570 processes; keep that one rule, with a test | `scripts/testwritedeny.py` |

## 1. Speed of the local model (paused)

| Order | Item | Next | Where |
|---|---|---|---|
| 1 | A long delegate run keeps the server's prompt cache | Merged. Open: with the model server restarted on the installed build, rerun a long delegate task as the live proof | #113 |
| 2 | Current llama.cpp with the newest draft head serves Qwen3.8-Flash-Next by default | Merged. Open: live proof of head choice, fallback and reuse on the real model, clean speed compared with the older fork, attack pass on the automatic head download | #120, branch `backup/bench-engines` |
| 3 | Strata engine | Served on a Windows 24 GB card (`unsloth-ud-iq2_xs`, context 262,144, MTP, 64 to 111 tok/s). Open: the same on the Apple silicon computer with MTP and DFlash2 beside llama.cpp | #116, `docs/strata.md` |
| 4 | Faster serving settings the measurements show, then the 27B quant comparisons | Scheduled jobs first need three failing tests settled and an attack pass | #107, `docs/examples/qwen3.8-27b-quants.queue` |
| 5 | Card runner follow-ups | Start the next card while a finished one is rechecked, same verdict; a module that exits 0 early must not pass; a stop that fails must not mark the card ready; a lead whose terminal was killed reads as live | `src/poolhouse/cards_check.py`, `src/poolhouse/cards_run.py` |
| 6 | A delegate is cut off only for want of progress | Live proof of narrower later reviews. Replace or justify the fixed limits: `SHELL_DEFAULT_S`, `SHELL_MAX_S`, 120 s a git call, `MOST_SECONDS`, `MOST_RUNS`, `FOLDER_BYTES`, the 30 s capture stall | `delegate_review.py`, `isolation/environment.py`, `delegate_candidate.py` |
| 7 | One agent toolbox for every harness: send and ask any agent by name, read and reply, notes, project memory and cards | Design and build | `src/poolhouse/lead_bridge.py`, `src/poolhouse/isolation/session_verbs.py` |
| 8 | A session on `--on URL` holds a lease on this computer's server | Hold a lease for the session, with a test. The fit check raises before an adopt-only lease, and `ServerFailed` and `BrokerError` escape the session | `src/poolhouse/harnessing.py` |
| 9 | One private-folder helper replaces `mkdir(mode=0o700)` | On Windows that mode grants the system and administrators too, so folders made so fail `windows_private.problem`. Give the ~94 places one helper that restricts the folder, with a test | `src/poolhouse`, `runtime.protect` |
| 10 | `runtime ensure --checkout PATH` from a clone on a non-development branch | Fails with "git rev-parse failed: fatal: Needed a single revision": name the branch it needs, with a test | `src/poolhouse/runtime_source.py`, `runtime_trust.py` |
| 11 | Failing on development in the person-session red-team tests | Four failures: a terminal-case helper reads the pty after the child exits; two connect tests' fixture does not share the project; a forged-headers test gets 401, not 403. Also stale: the `[False-False]` expectation and a coverage-map note | `tests/test_redteam_person_session.py`, `docs/redteam/coverage-map.toml` |
| 12 | `strata-proof` adopts a running Strata server and sizes prompts by the server's count | It starts a second ~40 GiB server and assumes 4 characters a token (this tokenizer gives ~2.8): reuse the server, take lengths from it, with tests | `src/poolhouse/serve/strata/proof.py` |
| 13 | The first lease on a fresh Windows runtime races its library install | Failed once with "the libraries could not be installed"; wait for the install, with a test | `src/poolhouse/serve/strata` |
| 14 | A Mac node cannot dial a Windows node that dials it | The dial fails with `io: No route to host (os error 65)` while `nc` from a Mac shell connects: likely the node process's own macOS Local Network grant. Make the node report a missing grant by name, with a test | `poolhouse-node permission`, `src/poolhouse/node_permission.py` |

## 2. Security of pool membership (active)

| Item | Next | Where |
|---|---|---|
| Joining a pool needs an explicit choice, and the serving device decides who gets a board | Merged, attack pass done. Open: `scripts/pool-check` and proof on two computers | #118 |
| A device that left and is admitted again without a code starts with no shared boards | An admit from before the leave still counts as vouching for it: count only vouched admits since the last leave, with a test | `app/poolhouse-node/src/gov/roster.rs` |

## 3. Devices work together (paused)

The aim is one phone app, and Mac and Windows apps, ready to pair; the owner is told when all three are.

| Item | Next | Where |
|---|---|---|
| Another device's bench jobs and member jobs on Windows are refused | Box the bench and its model server, then let members measure; the Windows box | `src/poolhouse/fleet/api.py` (`/bench`), `src/poolhouse/isolation/member_jobs.py` |
| Live proof of member compute between two real devices of the owner's pool | Bind, run a job, chat, and read files across the owner's Mac and PC | `docs/pools-and-serving.md` |
| Windows runs natively, without WSL (also holds the macOS telemetry fix, #112) | Pull request, green Windows installer check, install over an older release, then confinement of the model server and agents | branch `worktree-agent-adc2b4ba43534d41d` |
| Phone linking to a computer, including native Windows | Attack pass of the Windows permission changes; take its Windows fixes into the native branch | #111 |
| Android app | Join or found a pool from the app, guest and device-uses screens, then a test on a phone | #114, branch `feat/android-node-mode` |
| Approvals in the app for the actions a person chooses | Build it in the new app: choices all start off, a request shows exactly what will happen, no answer means no action. Keep the node's approval protocol; #114 removes the old approval app | `docs/phone-approval.md`, `app/poolhouse-node/src/gov/`, #114 |
| Phone node runs no code from other devices | Wire the node module into the app | branch `backup/phone-node` |
| VM prototype for the phone, not wired in | Review and land as a prototype | #119 |

## 4. New features (paused)

| Item | Next | Where |
|---|---|---|
| Private compute-only guest access with a one-scan join | #165 merged. Open: app screens; one shared server keeping each person's context apart | `src/poolhouse/guest` |
| Tailscale inside Poolhouse | Compile the helper, daemon control, sign-in and share screens | #115 (draft) |
| Screens saying what each device can do | Show only what works across devices | #117 |
| Poolhouse runs its own commands later, when the device is free | Settle three failing tests, attack pass, merge | #107 |

## 5. Landing, checks and friction (paused)

| Item | Next | Where |
|---|---|---|
| Merge-time checks and a bounded hung test | Second reader for the merged files | #99 |
| Tests and uninstalled copies are refused the real state folders | Finish the test run, attack pass; remove the development-linked install just before merging | #104 |
| `tests/test_trees.py` writes the real node state | Its `ENV`, taken at import, keeps the real home; build it per test | `tests/test_trees.py` |
| Risk-tiered reviews in the merge check, then reviewed branches editing guard code | Pull request and attack pass for the first; the second lands after it | branch `worktree-agent-a46c203791603610b`, branch `backup/guard-rule` |
| The guard and the rule on a person's global settings agree | The owner decides | `tests/test_protected_writes.py` |
| Comparison of agent-to-agent protocols | Land only the comparison document; the tried protocol's code stays unmerged | branch `backup/acp-trial` |
| Failing on development: the macOS affected-tests job | The app build refuses a hosted runner's Swift toolchain, and the Prism archive is not fetched. #99 holds both fixes | #99 |
| The commit hooks' name list and the guard's handling of `llama-server --help` | Fix both | `scripts/hooks` |
| A workspace command a hook runs starts quickly: importing takes about 0.4 s (900 modules) | Import each command's module when that command runs; budget the module count | `src/poolhouse/workspace/cli.py`, `scripts/hooks/claude-subagent-start` |

## 6. Later

| Item | Where |
|---|---|
| Native-speed isolated code execution on the phone; starts only when the owner asks | `app/phone-isolation/README.md` in #119 |
| macOS signing certificate opt-in; images and other input across the product; macOS read-ahead patch for llama.cpp; Splash engine trial; alerts on unanswered agent questions; remaining browser failures; cleanup of merged worktrees | |

## Release setup and guard paths

| Item | State | Where |
|---|---|---|
| Release signing key | Does not exist; `scripts/release-key create --write` needs the owner's approval. Every pin and trusted build roots in it | `docs/person-delegation.md`, `docs/release-readiness.md` |
| GitHub protection | `main` does not require the pull request; `scripts/github-protection-apply --apply` has not been run | `docs/github-protection.md` |
| Rename `caller` to `agent_marker` and `lander` to `publisher` | An earlier build is local commit `c67c750c9` (branch `hold/w3-renames`); its guard-path changes need the rule in section 5 | `git show c67c750c9` |

## Open from earlier work

| Item | State | Where |
|---|---|---|
| Lead agents installing login units | Decided, not built | `docs/agent-login-unit-install.md` |
| Nothing prunes scratch clones registered as projects | Follow-up from #170: remove projects whose folder is gone; say what happens at the 256-project limit, with a test | `src/poolhouse/board/place.py`, `src/poolhouse/workspace/board_cli.py` |
| Any workspace command in an unknown repository hosts a board that syncs to pool devices | Follow-up from #170: decide and test whether an unadded repository is hosted by default | `src/poolhouse/workspace/board_cli.py`, `tests/test_board_first_command.py` |
| Outside a project a subagent is refused and Codex has no device session | Follow-up from #170: give each a device session or refuse with the reason, with tests | `src/poolhouse/board/session.py`, `tests/test_board_first_command.py` |
| A session with no agent name gets a different name on the pool board | Follow-up from #170: one name per session on every board, with a test | `src/poolhouse/board/session.py`, `src/poolhouse/board/founding.py` |
| A refused or shut-down pool is deleted after 3 days; a compromised pool is sealed read-only | Not built | `docs/design-phone-free-pools.md` |
| Retired session registration | Finish the revival design | `docs/design-session-capabilities.md` |
| `serve()` resolves a draft head or projector asked for as `auto` | Resolve `draft="auto"` and `mmproj="auto"` before the lease, with a test (issue #40, item 2) | `src/poolhouse/serve/manager.py` |
| Strata pictures | Off: its server reads a file path or an address a request names. Limit to `data:` pictures, test refusals, then enable | `src/poolhouse/serve/strata/backend.py` |
| Strata Windows install check | No CI job installs it | `src/poolhouse/serve/strata` |
| Strata engine choice in the app and delegates | No start control in the app, no `poolhouse-delegate start --engine` | `src/poolhouse/fleet/serving.py` |
| Model sharing between devices | No node design: add-device with a model, join-with-code sharing, accept, remove and `fetch` | `docs/pool.md` |
| Test shards between two real devices | Not driven on real hardware, including the Windows inbound-rule prompt | `docs/test-farm.md` |
| Canned node replies in tests | Several test files answer for the node; replacing them with `two_nodes` needs node-side service unbind | `tests/` |
| `node_key.migrate` passphrase branch | Reported unreachable, not proved. Delete it with its test once confirmed | `src/poolhouse/node_key.py` |
| `bench` builds a `telemetry.Call` itself | Use `Call.from_reply(reply, 0.0)` in the backend | `src/poolhouse/bench/backends.py` |
| The MLX generation test fails with `mlx-lm` 0.31.3, which `pyproject.toml` allows | Generation refuses a `stream` argument | `tests/test_train_mlx_tools.py` |
| Functions and one protocol nothing calls in the library | Delete them, one card each | `src/poolhouse` |
| Three functions over 80 statements (`consistency`, `_buckets`, `imported`) | Split each where it changes subject, behaviour unchanged | `src/poolhouse/world`, `src/poolhouse/ingest` |
| The `absorb` and `tidy` splits are not carded | Card both splits | `src/poolhouse/graph/store.py` |
| `contracts/node/retained-features.json` | Mostly paths of deleted code; other files pin it by sha256, so deleting it means rewriting those pins | `contracts/node/` |
| `scripts/sync-dev` | Its own shell fast-forward beside `scripts/primary_sync.py`; merging them changes messages `tests/test_sync_dev.py` asserts | `scripts/sync-dev` |
| Launcher recovery runs no working-tree source | With no usable runtime the launcher starts `runtime ensure` with the recorded checkout's `src` on `PYTHONPATH`; run the published commit or a verified tree | `src/poolhouse/runtime.py` |
| The checkout environment repair holds its folders on Windows | Hold the folders open without delete sharing, and prove it on a Windows device | `src/poolhouse/runtime_checkout_env.py` |

## Not in the first release

The Box enforcer, decoys, two-box layering and lab mode.
