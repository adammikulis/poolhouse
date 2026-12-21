# A pool of your own devices: every device a runner, a model host and a place to command the pool from

Design and gap analysis, written against `0.2dev` at `c1007d3b`. Nothing here is built unless a line says so.

Owner goal, verbatim: "I want to be able to run poolhouse on all my devices at home, and have any of them
used for test runners, local models, etc. all commanded from an app on my phone, or through claude
code/codex/whatever harness, or the app."

Tags on each claim: **[V]** read in code at the path given, **[D]** taken from a document and not
re-checked in code. The code still says pool and fleet where the plan says pool
(`docs/poolhouse-refactor-plan.md`, [D]); this note uses the commands as they are today. Timing and
performance are not claimed anywhere.

## 0. The five findings that shape the order

1. A phone is a node like any other ([glossary.md](glossary.md)): it commands the pool from its own node, with the same app as
   a computer. Not built: the Android app runs no node and depends on one linked computer (`app/android/README.md` [D]).
2. A person action is taken on the node of the device the person holds. Every person-session browser route requires the client
   address to be loopback and a Host header that is not a DNS name (`workspace/person_session.py:_validate`
   [V], `fleet/ui.py:host_ok` [V]). That is a deliberate floor, and it stays: the phone's app is a session on the phone's own
   node, not a remote session on a computer (section 2.3).
3. Tailscale is already half-built as a route: read-only detection, a learned tailnet address after the
   certificate matched, and no install or config (`fleet/tailnet.py`, `fleet/onboard/routes.py` [V]).
4. Fleet jobs cannot run tests. The daemon refuses every argv except `python -m poolhouse.bench` and
   `python -m poolhouse.fleet.calibration` (`fleet/commands.py:allowed` [V]). The test broker and the reuse
   store are per device (section 2.1).
5. The pool-wide board is built by the node (`docs/node.md`): per-device signed logs, a hybrid-clock merge,
   membership with removal, and a copy of every board on every member that takes part in it, in the Rust crate
   `app/poolhouse-node` [V]. There is no coordinator device holding a board and no host to reach; the Python
   `poolhouse-workspace` is a client of the node on its own device.

## 1. What works today for several home devices

### 1.1 Joining

- A device starts its daemon with `poolhouse-traind`; it listens on loopback until it has joined a pool or is
  given `--lan` (`fleet/daemon.py:bind_address` [V]). Once joined it binds all interfaces over TLS with a
  self-signed certificate that devices pin; loopback is plain HTTP (`Daemon.listen`, `tls.py` [V]).
- A pool is founded and approved by a person's admin key on the node (`docs/node.md`). On the existing device
  `poolhouse-pool add-device` prints a short join code; on the new device `poolhouse-pool join CODE --host H`
  joins the pool (`docs/fleet.md` "Joining a pool" [D]).
- Status: `poolhouse-pool status` and `poolhouse-pool members` (`cli/reference.py` [V]).
  `poolhouse-pool devices [--learn]` shows each member as lan, tailnet or unreachable
  (`fleet/onboard/devices_cli.py` [V]).

### 1.2 Signed logs

Built by the node (`docs/node.md`, "Board entries", "Sync" and its section on the pool): per-device append-only
signed logs, a hybrid-clock merge, membership as signed records and board sync over pinned TLS. The files named in
`docs/board-replication.md` (`device_logs.py`, `replica_sync.py`, `chain.py`, `board_graph_merge.py`) are gone from
`src/poolhouse/workspace` [V]; that note is the design record the node implements.

What runs today:

- Each device's node holds the boards of the projects it takes part in and syncs the boards both members hold and share once
  the devices are in one pool (`docs/node.md`, its section on the pool). A session registers on its own device's
  node, so there is no host to join, no code to carry, and no fallback to choose between.
- The first `poolhouse-workspace` command in a Git checkout registers the project on the device's node and resolves
  its board (`docs/node.md`, "Boards, projects, links").
- `outbox` says whether a message is `provisional` or `synced` (every device that has synced the board holds it).

### 1.3 Fleet jobs

- `poolhouse.fleet.Device.discover()`, `run(units, devices)` places work by label, backend, VRAM, RAM, CPUs and
  schedule window, retries on a different machine, sets a machine aside after three failures (`fleet/pool.py`
  `Requires`, `fleet/work.py` `QUARANTINE_AFTER = 3` [V]).
- What a daemon will run: `python -m poolhouse.bench` and `python -m poolhouse.fleet.calibration`, nothing else
  (`fleet/commands.py` [V]). A bench job is refused on a differing commit, a held `measuring.lock` or too little
  room (`fleet/sweeps.py`, `docs/fleet.md` [D]).
- A local model is started on the device it runs on: `poolhouse-workspace agent start` there, admitted through that
  device's broker (`docs/local-agent.md`). No command starts one on another device.
- Uploads and downloads of files resume and are digest-verified (`docs/fleet.md` [D]).

### 1.4 Model serving leases

- One manager and one broker per machine: `poolhouse-serve up MODEL [--for 'why'] [--context 256k] [--kv q8_0]`,
  `status`, `leases`, `queue`, `history`, `down MODEL`. A lease records a reason, requester, process and
  place; a server nobody tracked is reported, never killed (`docs/serving.md` [D]; broker over a loopback
  socket in `serve/broker_wire.py` [V]).
- The broker is reachable only on `127.0.0.1` (`serve/broker_wire.py` `DEFAULT_HOST` [V]). Another device
  cannot take a lease on this one.
- Which device serves what is announced in the daemon's device report (`serving` list) and visible in
  `poolhouse-pool status` (`fleet/chat.py:targets` reads it [V]).
- `poolhouse-pool plan --users N --context C [--apply]` picks a model per device and, with `--apply`,
  calls `POST /serve` on each daemon (`docs/fleet.md` "Placing users" [D]).
- A conversation reaches a model held by another device through `<device>/infer/v1/chat/completions`, which the
  device's daemon forwards to its own loopback server (`fleet/chat.py:targets`, `fleet/api.py` `/infer` [V]).

### 1.5 Test broker

- `python scripts/test fast|full|slow|all|quick [paths]` runs as a background job through a shared admission
  broker: CPU permits, heavy lane, FIFO queue, `scripts/testslots.py status` (`docs/test-execution.md` [D];
  scripts present [V]). The supervisor binds loopback.
- Passing files are reused when the file, config, platform and installed plugins match
  (`docs/test-reuse.md` [D]). The store is `~/.cache/test-reuse`, per user per device
  (`workspace/testruns.py:STORE_BASE` [V]); the key includes platform and machine, so a Mac pass is not a Linux
  pass.
- Landing a branch: the worker pushes it with git (`docs/landing.md` [D]).

### 1.6 Linux and WSL runner

- `scripts/test-on-linux [--single] [--rebuild] [--platform P] [pytest args]` runs the suite in a Docker
  container against the worktree (`scripts/test-on-linux` header [V]).
- Inside WSL: `scripts/setup-wsl-dev` creates a venv and refuses outside WSL (header [V]); the application
  can run in a WSL distribution (`fleet/wsl.py`, `wsl_network.py`, `wsl_startup.py` [V]); admission fixes
  for the Linux runner sit on unmerged branches (`fix/linux-admission-stdio-current`,
  `fix/linux-immutable-runner`, `docs/linux-wsl-current` [V: branches exist]; contents not reviewed here).
- A Windows or WSL device joins a pool as any other device would; whether it does today is a live-proof
  question and is not claimed.

### 1.7 Harness surface

- `poolhouse-workspace` is the CLI every harness uses; `poolhouse-mcp` exposes the same functions as MCP tools
  over stdio, including the board tools `workspace_status`, `inbox`, `send`, `thread`, `announce`, `claim`,
  `release`, `heartbeat`, `tasks`, `task` and more (`mcp.py` line 492, `workspace/tools.py` [V]). Register with
  `claude mcp add poolhouse -- poolhouse-mcp` (`mcp.py` docstring [V]).
- Each harness registers as itself; protected operations refuse an agent marker at once with the reason
  (`caller.py:refuse_agent`, `AGENT_MARKERS` [V]). `docs/person-delegation.md` invariants 1 and 2: every
  agent acts as itself, none can pose as a person [D].

## 2. What is missing, ranked within each goal

Rank is by how much of the goal a missing item blocks, first item first.

### 2.1 Any device as a test runner

1. **No pool-wide dispatch of tests.** `fleet/commands.py:allowed` refuses pytest [V]. Needed: a runner role
   whose job is `scripts/test ... --label` on a device checkout at a named commit, outside the bench
   allowlist, with its own admission. The target must hold the same commit; the bench path already refuses a
   commit mismatch (`docs/fleet.md` [D]), the same refusal applies. Security: this is remote code execution on
   a device, so it needs a person grant per project and device, never an agent token (section 2.4 rule).
2. **No shared result store.** Reuse is per device and per platform [V]. Needed: evidence records
   (`activity/gate.py` evidence ids and tree hash) posted to the board
   by the pushing agent under its own identity, so a landing reads a result from any device. Per-platform
   keys stay separate; a pass on Linux does not satisfy a macOS requirement.
3. **No capability or admission advertisement for tests.** The daemon report carries labels, backend, room,
   `measuring` and schedule windows [V] but nothing about test permit capacity, held GPU lease, branch checkouts
   present or WSL/Linux platform for tests. Needed: a `test` block in `Daemon.report()` (capacity from
   `testslots.py status`, platform key, checkout commits) so `Requires` can select on it.
4. **Board-fed landing reviews.** Built on the node: `land-review` writes the board's `landing` entries and the push hook
   reads them through `land_accepts` (`docs/landing.md` [D]; `docs/node.md`, "Landing reviews"). Only this device's own
   reviews count.
5. **Cross-device broker coordination.** Test admission and the GPU lease are separate per device. A machine
   running a model needs the test broker to see the lease (heavy lane while a model holds the GPU). Today
   `docs/test-execution.md` [D] gates heavy tests by lane, not by lease.
6. **Linux/WSL runner activation.** The runner branches above are not on `0.2dev`; an always-on Linux box
   additionally needs the daemon as a service (autostart, section 2.5(c)).

### 2.2 Any device serving local models for the pool

1. **Routing is chat-only and by announcement.** `targets()` lists device models and sends chat to the device's
   `/infer` [V]. Missing: routing for coding harnesses, a "run this on whichever device holds model X or has room"
   decision, and failure fallback. `poolhouse-pool plan` computes placement but a person runs it [D].
2. **No lease broker reachable per device.** `broker_wire` is loopback [V]. A remote request to load a model
   today is `POST /serve` from `plan --apply` [D]; it should be a lease with reason and requester under the
   caller's own identity, taken through the target's broker, so the target's queue and history stay the one
   record. Open: the `/serve` route authorizes by the daemon token, not by agent identity; a lease request needs the board identity of the asker.
3. **One thing on the GPU, pool wide.** The rule is enforced per machine by the manager (one set of settings
   per port, a lease for other settings is refused [D]). Nothing coordinates two devices, which is fine since
   each has its own GPU; the real gap is a device that is both a test runner and a model host (2.1(5)) and a
   request that would evict a model another caller leases.
4. **Wake and unload.** No Wake-on-LAN, sleep detection or idle unload exists: no WoL or idle-unload code was
   found under `serve/` or `fleet/` (searched `idle_timeout`, `idle_unload`, `unload_after`, `keep_alive`, `wake_on_lan`, `magic packet` under `serve/` and `fleet/`) [V]. The board's `wait`
   and `watch` are reads of the node, not machine power. Needed: an "asleep" state in the report and a
   person-granted wake action; unload is `poolhouse-serve down` and must go through the same lease check.
5. **Model files.** A device without the model fetches it from the Hub (`poolhouse-models pull`,
   `docs/model-discovery.md` [D]).

### 2.3 The phone

The phone is a member like any computer: the same app, the same node, the same person session on its own loopback, the same
pool membership and the same actions. The only difference is the app's navigation, a bottom panel instead of a left panel.
[design-pool-only-link.md](design-pool-only-link.md) has the join and the approval keys.

What exists [V]: a native Android app that runs a model on the phone and links to one computer. Not built, ranked:

1. **The node in the Android app**, so the phone founds and joins pools and holds its boards.
2. **The computer's app screens in the Android app**, served by the phone's own node.
3. **Push notifications** to an app that is not open: FCM or a local poll; FCM is a third-party service and is an owner question
   (section 5, question 3).

iPhone: nothing exists. A native iPhone app is **blocked until the product takes off** (app store or TestFlight distribution and
signing need a paid Apple developer account, section 5.1).

### 2.4 Commanding from a harness

Mostly present: workspace CLI and MCP exist (section 1.7). Gaps, ranked:

1. **The MCP surface covers the board, not the pool.** Tools for the pool are `look`, `bench` and a few
   serving reads (`mcp.py` [V]); missing tools: list devices with capability, request a lease on a device, submit
   or read a job of kind test on a device. Each takes the agent's own token (`_token()`
   in `workspace/tools.py` [V]); none takes a person credential.
2. **Board access from another device is the node's replication.** A harness on each device registers on that
   device's node (`docs/node.md`); the claim that Codex and Claude on two devices both reach
   one board needs a live proof on the owner's devices and is not asserted.
3. **Rule for every new remote action.** The action is allowed to an agent only through a capability the
   agent's own token carries, minted by a person; a job that executes code on a device (2.1(1), 2.2(2))
   requires a person-recorded grant for that device and project. No path takes a person's session and gives it
   to a harness, or the other way. This is `docs/person-delegation.md` invariants 1 and 2 [D] applied.

### 2.5 Reachability, secure context and Tailscale

This section answers the coordinator's added request. Web-platform requirements below are browser behavior,
not repository facts; the repository facts are tagged.

**(a) Secure context.** A page loaded over plain `http://` from a LAN address is not a secure context in a
browser on another device. There the async clipboard API is unavailable. What the UI actually uses today [V, `grep` over
`src/poolhouse/fleet`]: `fetch`, `localStorage`, `sessionStorage` and `navigator.clipboard` (copy buttons in `chat-view.html`,
`projects-view.html`, `pool-actions.html`). So the UI itself loads over plain LAN HTTP, except the copy buttons. The daemon on
the LAN is already HTTPS, but with its own self-signed certificate that browsers do not trust [V `tls.py`]. The session cookie
sets `Secure` only if asked, and sign-in uses a launch ticket (`fleet/session.py:cookie_header`, `routes.py:_sign_in` [V]).
The apps pin certificates and need none of this.

| option | HTTPS name | Browser sees | Breaks or limits |
|---|---|---|---|
| option A: the tailnet (`tailscale serve`, a certificate for the tailnet DNS name) | `host.tailnet-name.ts.net`, stable | Valid public-CA certificate, secure context | Requires the Tailscale client on every device and an account; certificate issuance is transparent-log public (the machine name appears in CT logs); the daemon's `host_ok` refuses a Host that is a DNS name and a `serve` proxy arrives as loopback with that Host, so person routes stay refused [V `ui.py`, `person_session.py`] |
| option B: a local certificate authority the browser trusts | a name the owner picks, needs local DNS or mDNS | Secure context once the CA is installed | we would own a CA private key, an attack target and a security surface; the CA install is a person-only device setting; renewals and DNS are ours to run |
| option C: plain LAN, no HTTPS trust | IP or `.local` | Not secure, or a warning page | copy buttons fail; the launch ticket travels over the self-signed TLS only |

**(b) Tailscale as transport only.** Already the design for detection and routing
(`docs/onboarding.md` "Devices on other networks", `docs/security.md` [D]; `fleet/tailnet.py`,
`fleet/onboard/routes.py` [V]): a tailnet address is a route, the pinned certificate still decides, and an
address is stored only after the certificate matched there.
- Tailnet membership grants nothing: no device, agent, approval, lease or job is accepted because a device is on
  the tailnet. Identities, logs and person credentials stay ours. The "tailnet identity of the caller" is
  explicitly not checked [D onboarding.md], and this note keeps it that way.
- A Tailscale ACL is a second fence, written by the person in the Tailscale admin console to limit which
  tailnet nodes reach the daemon port (default 8770, `fleet/daemon.py:DEFAULT_PORT` [V]); we neither write nor
  rely on it.
- Binding: a joined daemon already binds `0.0.0.0` (`bind_address` [V]), so it is reachable on its tailnet
  address with no change. The not-yet-built "listen on the tailnet interface only" is listed as not done
  [D onboarding.md]. The board's sync is the node's transport between members on its own listener (`docs/node.md`, its section on the pool),
  authenticated by the pinned certificate and by a row signature from the origin device's key, so a relayed row is
  verified by the origin and not by the path or the tailnet.

**(c) Install and `tailscale serve` are system settings.** We prepare and check; the `autostart.install` gate decides the install at once. The pattern is `poolhouse.fleet.autostart`: `prepare` stages unit files and a manifest and installs
nothing; `install`, `rollback` are decided at once by the `autostart.install` gate (`fleet/autostart_cli.py` handles `AgentRefused` [V]); `status` and `verify` compare installed with prepared and change
nothing [V]. A Tailscale slice follows it: `prepare` writes the exact `tailscale serve` command and a
manifest; `verify` runs only the read-only `tailscale status --json` that `READ_ONLY` already limits
the detector to [V]; the person runs the commands in a terminal. Funnel is never used (public exposure).

**(d) Detection without a dependency.** Done [V]: `detect()` finds the CLI on `PATH` or in the macOS app,
runs only `status --json`, and returns not installed, down, or up; nothing runs when no command needs the
tailnet (`docs/onboarding.md` the section on running without it [D]). LAN works unchanged without it.

## 3. Recommended slice order

Sizes: S under a day of agent work, M a few days, L about a week or more. Each slice is its own reviewed
branch landed before the next starts. Dependencies name slice numbers.

| # | Slice | Size | Needs | Builds on |
|---|---|---|---|---|
| 1 | `poolhouse-pool devices` shows the route per device | S | none | `fleet/onboard/lan.py:in_tailnet`; `tests/test_onboard_tailnet.py` |
| 2 | Device capability block in `Daemon.report()` (test capacity, platform key, checkouts, awake/asleep) and a `Requires` filter on it | S-M | none | `fleet/pool.py`, `fleet/daemon.py:report`, `scripts/testslots.py status` |
| 3 | Board-fed landing reviews (built: `land-review`, the push hook) | done | none (single device) | `docs/landing.md`; `docs/node.md`; `workspace/job_integration.py` |
| 4 | The node in the Android app: the phone founds and joins pools and holds its boards | L | 1 | `docs/design-pool-only-link.md` |
| 5 | Remote test runner: a person-granted job kind for `scripts/test` on a named commit, result posted as evidence by the runner's own agent | L | 2, 3 | `fleet/commands.py`, `docs/test-execution.md`, `docs/test-reuse.md`, `workspace/testruns.py`; branches `docs/linux-wsl-current`, `fix/linux-admission-stdio-current`, `fix/linux-immutable-runner` to be reviewed first |
| 6 | Replica board: logs between devices, outbox, no agent-settable host (built by the node) | done | none, but ahead of any N>2 claim | `docs/node.md`; `docs/board-replication.md` (the design record) |
| 7 | Lease through a remote broker under the asker's identity; `plan --apply` becomes a lease with reason | M | 2, 4 | `serve/broker_wire.py`, `serve/leases.py`, `fleet/api.py` `/serve` |
| 8 | Approvals and pool actions from any member: approve/deny, start/stop lease, submit test, read results | M | 4, 5, 7 | `docs/person-delegation.md` sections 7 and 12 |
| 9 | Pool MCP tools: devices, lease request, test submit/read, each with the agent's own token | M | 3, 5, 7 | `mcp.py`, `workspace/tools.py` |
| 10 | Tailscale prepare/verify slice in the autostart pattern (commands staged, person installs) | S-M | 1 | `fleet/autostart_cli.py`, `fleet/tailnet.py`, `docs/onboarding.md` |
| 11 | The computer's app screens in the Android app, with a bottom panel | M-L | 4 | `fleet/web/components`, `app/android` |
| 12 | Wake and idle unload | M | 2, 7 | none exists; Wake-on-LAN needs the sleeping device's NIC settings, a person setting |

Optional, never authority: the parked NATS bundle (`docs/nats-coordination-quickstart` and the
`feat/nats-*`, `fix/nats-*` branches, listed by `git branch`) was one possible transport for slice 6, which the
node's own transport between members now covers; a use for it would depend on a review of those branches that this note did
not make.

Slices 1, 2, 3 and 10 have no dependency on each other and can run in parallel. The phone path is 1 then 4 then 11
(with 5 and 7 supplying the things it would command). Harness commanding is already usable for the board;
slice 9 completes it.

## 4. What the order assumes

- The pool is a set of members that each hold the boards they take part in; no device is the board's host, and no new
  always-on device is required for slices 1 to 5, 8 and 9.
- A person's session is never an agent identity and never relayed by a model. Nothing in this note adds an environment
  variable, flag or trusted agent role that skips that.
- Anything that executes code on another device needs a person-recorded grant for that device and project.
- Tailscale, a local CA and plain LAN all remain supported transports; none adds authority.

## 5. Owner-only decisions

Each open question is one question, options with costs. Decisions already taken are in section 5.1; the questions below are numbered again from 1 and none of them has been decided.

1. **Remote access off the home network at all?** No: the pool stays at home, tailnet slices are optional.
   Yes via Tailscale (the transport decided in section 5.1): the ACL is yours to write. Not via any public port or Funnel
   in any option.
2. **Which devices are always-on?** No device has to be: each member holds the board and syncs it when it is
   reachable. A device that takes tasks, serves a model or runs tests while others sleep needs the autostart install
   (a person action) and a decision on sleep. Cost of a desk machine: its power draw.
3. **Push notifications through a third-party service (FCM or Web Push relays), or poll while the app is open?**
   Push costs a third party learning that events occur (not their content if we send only a tick); polling costs
   freshness.
4. **Which device may run tests for which project, and may a runner be reached by an agent without a fresh
   person grant each time?** Per-job grant is safest and slowest; a standing grant per device and project
   (expiring) is the middle; none is not acceptable for slice 5.
5. **Does the NATS bundle get reviewed as a transport, or is the node's own transport between members the only path?**
   Review costs a read of the parked branches; skipping costs nothing now and leaves the choice open.

### 5.1 Decisions (2026-10-08)

**Browser HTTPS, stable names and other networks: Tailscale first.** Decided: Tailscale is the first transport for
reach from outside the home (a stable tailnet name, no open port, valid HTTPS through `tailscale serve` for a browser). It is
transport only and never authority: a device being on the tailnet grants nothing, the pinned certificate and membership still
decide, and Funnel is never used. Installing Tailscale and running `tailscale serve` are person-only steps; the code prepares
and verifies (slice 10) and never installs. Rejected: a local CA first, because it costs a CA key to protect and our own naming
and renewal for a benefit (no third party) the household does not need first.

**Constraint (2026-10-08): nothing on this plan depends on a paid Apple developer account until the product
takes off.** The owner has none. Blocked until the product takes off: a native iPhone app, TestFlight,
APNs push, notarized or signed macOS and iOS builds distributed to others, app attest or a signed helper.
Unblocked alternatives: the Android app is sideloaded, Mac builds are unsigned local builds on the owner's own devices, and
guest tenancy is Level 1 only (`docs/pool-encryption.md`, section 8.1).
