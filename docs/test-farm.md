# Test farm

`scripts/test TIER [FILE...] --on DEVICE` runs the tests on another device of the pool, so an agent on the Mac
tests Windows, WSL, Linux or another Mac without anyone at that device. It is the entry point the local tiers
use: same tier names, same printed lines, same content-keyed reuse, and `--on all` runs it on every other device.

```
scripts/test all tests/test_x.py --on "Windows PC"     those files on one device (name or fingerprint)
scripts/test quick --on all                            the files the change reaches, on every other device
scripts/test gate --on wsl-box                         the structural checks there
scripts/test full --on all --split                     (a person) divide the list between this machine and the devices
poolhouse test-devices                                  the devices: platform, free slots out of two, last result
```

The exit status is the worst of the runs; 70 means a device never ran its part (not in the pool, shards off,
unreachable, refused, Python 3.13 missing). A refused or unreachable device is named on stderr with its reason.

## Who takes tests and who sends them

Being a member of the pool is the whole rule. There is nothing to enable and nobody to ask: a device takes tests from, and its
sessions send tests to, **every other member a person let in**. A member is let in when it is an active member of a governed pool
and it founded the pool or came in through a join code, a tap, a delegate's window or a handoff (`Pool::vouched`, from the pool's
own roster, the `by` of each device). Not members for this: a device admitted under policy `open` (nobody signed for it; any
device on the network segment of an open pool can be one), a member that was removed or left, a device of another pool, and a
device that is in no pool. The rule needs both ends: a device that itself joined under `open` takes nobody's tests, whoever
founded the pool it joined. A session of the sending device needs only to be registered: no `shard_call` grant, no `shard_consent`
grant, no typed yes, no accept list. The grants and the lists are deleted, not kept as modes.

The one switch is `off`, per device, in `<state>/shards.json` (absent means `on`): `python -m poolhouse.testfarm.consent off`
stops the next upload and the next send at once, `on` takes it back, `status` shows it and the members whose tests the device takes
now. Any registered session sets it, a person or an agent, with no approval; it is an audit entry on the pool board. A
`shards.json` the node cannot read, or that is of an older shape (it names `enabled` or an accept list), counts as `off`, never as `on`, and
`consent on` replaces it: there is no migration of an old file. What ends it with no switch: `member_remove` (the member is
refused at its next request and its running shards are cancelled within about a second), a member that leaves, and a connection the
node refuses (a certificate the pool record does not hold as active). A device that is not taken can ask whether tests are taken
(`shard_caps`) and nothing else: `shard_put`, `shard_start`, `shard_status` and `shard_cancel` are refused with `denied`, and the
refusal is an audit entry on the pool board (at most one a minute for each device).

The Python and checkout that run a shard are the interpreter and checkout of the process that started the node
(`--shard-python`, `--shard-repo`, from the supervisor; the Python must be 3.13), and from nothing else: `shard_consent` takes no interpreter or checkout, because a node runs a received tree on them and a session must not choose what it is run with.
No other device sets them, and no session of this device does.

### A received run is boxed, or not taken

A member's tree is code that runs on this device, so a received run must not read this device's keys and credentials. On macOS the
run starts in the fence of a test run (`isolation.test_fence`, via `fleet/shard_box.py`): its own home, temporary folder and
Poolhouse state, an allow-listed environment (no token, key or agent variable passes), a Seatbelt profile that refuses it the
credential folders and files (`~/.ssh`, cloud and package tokens, the Hugging Face token), Poolhouse's own state (the node's keys,
tokens and pool keys), the keychain services and every Unix socket outside its own folders (agent sockets), and that allows all the
rest, the GPU included, so the tests run. Every other platform has no fence yet (Windows has no job object or sandbox that denies
file reads; Linux and WSL have none wired here): such a device does **not** take received runs. Its node says so with one line
(`this device cannot yet box a received test run, so it takes none ...`), refuses `shard_put` and `shard_start`, and still sends
its own runs to the devices that box. The node learns it from how it was started: `--shard-boxed` is given only where
`fleet/shard_box.boxes()` finds the fence. The fence is `isolation.test_fence`; a checkout without it takes no received run.

What the executor does around the run (`fleet/shard_run.py`), because the run chooses what is on disk where it writes: the run's copy is a folder of
its own in the system's temporary place, never under the node's job folder (the fence refuses a run Poolhouse's state, where that folder is); the
log of the run is ours, kept in the job folder where the run cannot reach it; the one file the run writes that we read (its junit file) is opened
once without following a link and taken only as a regular file with one name (`shard_result.read_regular`; on Windows a link or a reparse point is
refused the same way); every process that carries the run's mark, in whatever session it detached into, is ended before that file is read; and a
run that cannot be boxed is refused by the executor too, so a node that believes it boxes never starts one unfenced.

What a received run can still reach, per platform (the attack pass judges this):

| | macOS (fenced) | Windows, Linux, WSL |
| --- | --- | --- |
| files | reads the account's files except credentials, Poolhouse state and the keychain; writes only its own folder and temporary folder | takes no received run: nothing |
| environment | the allow-list (`PATH`, language, user name, the interpreter's variables and the model locations, read-only); no secret | nothing |
| network | loopback and the network except Unix sockets outside its folders; other computers' ports are refused by the profile | nothing |
| processes | its own and its children's; it may not signal others | nothing |
| keys and credentials | refused: credential folders, Poolhouse state, keychain, agent sockets | nothing |

No sender can name a download source: a shard is a tier, up to 200 `tests/NAME.py` names and a tree, and the executor downloads
nothing. A test inside the run that downloads a model finds no Hugging Face token (it is not in the environment and the token files
are refused).

What a member can do under the rule: any member a person let in can have every other such member (that boxes) run a tree's tests
as that device's user inside the fence above, and any process of the user on a member that registers a session with its node can
send tests the same way. It cannot name argv, env or cwd (the receiver builds the command), reach another member's shards, exceed
two runs at a time or the size and time limits, or reach a device outside the pool or admitted under `open`. Not boxed: a run uses
this device's CPU, disk and network like any test run, and can write inside its own folders and temporary folder.

## What runs where

| step | where | what |
| --- | --- | --- |
| pick the devices | the Mac | the pool's other active members, from the local node; `all` or a name or a fingerprint |
| ask what they take | the Mac's node to each device | `shard_caps`: accepts or why not, platform (a WSL Linux says `wsl`), free slots |
| reuse | the Mac | a file that passed on that device with this content, platform and tier is not sent |
| pack and upload | the Mac to the device | the working tree as a gzip tar (uncommitted edits travel), 256 KiB at a time, over the node's TLS |
| run | the device | its node checks the digest, takes CPU slots from its lease service, starts the executor on the device's own Python 3.13 and checkout, which unpacks the tree into a scratch checkout and runs `scripts/test TIER --no-reuse` there |
| result | the device to the Mac | per-file counts, failing node ids with messages, platform, wall and CPU seconds, an output tail |
| record | the Mac | the printed lines, the per-device ledger, and a `test-result device=NAME ...` message on the board |

## Mechanism

The node (`app/poolhouse-node/src/shard/`) is the transport, so a shard rides the pool's own membership: a
request is a device op on a TLS 1.3 connection pinned to the certificate the pool record holds for the device, and
the sender is that certificate, never a field of the request. Removed or unknown devices are refused at every
op. The local API has two methods: `shard_call` (a registered session asks one op of a pool device; the node adds
`op` and `by`, the session behind the token, as a label for the audit trail; it needs a registered session and nothing else) and `shard_consent` (the `off` switch).

- Device ops, members only (`shard_caps` for any member; the rest only for a member this device takes tests from, above): `shard_caps`, `shard_put` (one chunk, in order, from offset 0, 256 KiB at most, hex),
  `shard_start`, `shard_status`, `shard_cancel`. A shard belongs to the certificate that created it: another
  member gets "no such shard" for its status and its cancel.
- The job: `id` (32 hex), `tree_sha256`, `size`, `tier` (`all fast full gate slow`), `files` (0 to 200 names, each
  `tests/NAME.py`, none for the gate) and `timeout_s` (1 to 3600). Any other field (argv, env, cwd) is refused.
  The executor builds the only command it runs: `python scripts/test TIER --no-reuse --junitxml=OWN FILE...`.
- The tree: tracked and untracked-not-ignored files under `src tests scripts contracts patches packaging docs app`
  and top-level files. Limits: 24 MiB packed, 256 MiB unpacked, 20000 members; plain files only, no links, no `..`,
  no absolute, hidden, backslash or drive paths; a gzip stream that inflates past the limit is refused before a
  member is read. The node checks the sha256 of the upload before anything starts; the executor checks everything
  else again (`fleet/shard_spec.py`, `shard_tree.py`) because it trusts nothing it did not verify.
- Concurrency and the lease: two shards run at once; six are open at once (uploading or running), two uploading
  per sender; an upload idle for ten minutes is dropped. Each running shard holds the device's CPU slots (half
  its cores, at least one, class background) in the node's lease table until it ends, so it queues behind and
  yields to the device's own work like any other holder. `shard_start` and `shard_done` are `audit` entries on
  the pool board.
- Cancel and time: the executor enforces `timeout_s` on the runner (an interrupt, then a kill). Cancelling, a
  node stop or `timeout_s` plus 120 s makes the node send SIGTERM to the executor, which interrupts the runner;
  after 45 s it kills the executor's whole process group, and it always kills the group when the executor has
  gone, so no child outlives a shard. The runner shares the executor's group (the node leads it). Windows:
  `taskkill /T /F` on the tree.
- Output and results: a runner that writes more than 64 MiB is cancelled (exit 124); a result is at most 900 KiB
  (3000 slowest tests, 200 failures); the executor's own output tail is 8000 characters.
- Environment: the executor starts without `PYTHONPATH`, `PYTHONHOME` and the variables that mark an agent's
  shell (`CLAUDECODE`, `AI_AGENT`, `POOLHOUSE_WORKSPACE_*`, `POOLHOUSE_SESSION_*`, ...); the runner also loses
  anything that looks like a credential, and gets its own `POOLHOUSE_HOME` inside the scratch folder.
- Per-device results: the reuse key holds the device's fingerprint, its platform (`wsl` included), Python and the
  tier besides the file's content key, so a pass on Windows never satisfies macOS or WSL. Only a run that ended
  with pytest's exit 0 or 1 records passes, and only for files with passes and no failures. The ledger is
  `remote-results.json` in the project's reuse folder; `poolhouse test-devices` reads the last result from it.
- Retired: the member HTTP route (`/workspace/v1/test-shards`), `Settings.test_shards` and
  `fleet/shard_consent.py`. There is one remote path.

## Windows, WSL, Linux

Each of those is its own pool device with its own node, certificate and mode; WSL is not the Windows around
it. The Python used is the one that started the node, and it must be 3.13: otherwise the node says "Python 3.13 is needed and PATH is X" and the
sender sees it as a refusal. Files are written byte for byte and the scratch checkout is made with
`core.autocrlf=false`, so line endings are the sender's. Paths in the tree are POSIX relative names; the device
joins them with its own separators, and a name with a backslash or a drive is refused.

## Tests

`app/poolhouse-node/tests/shard_default.rs` (two real devices of a secure pool, then of an open one: members take and send with no
grant and no consent step, an open joiner and a removed member are refused, `off` stops the next upload and the next send, a device
that cannot box takes none) and `app/poolhouse-node/tests/shard.rs` (two real devices, TLS on loopback, a shell stub for the interpreter): the
modes, membership and revocation, a forged requester, every malformed request, ordering and size of an
upload, the lease, two at once, cancel killing a grandchild. `tests/test_testfarm.py` (the executor as the node
starts it, over a real git tree whose `scripts/test` is a stub: hostile trees and jobs, the environment, the
ledger keys, the report, the command line) and `tests/test_testfarm_nodes.py` (two node processes on loopback
ports, no beacon, no multicast, with a real executor: consent, a run, reuse, a failure, the gate, an escaping
tree, cancel, the two-at-once cap, devices by name and fingerprint) cover the Python side.

## Not verified

Native Windows has not run it: the Rust side compiles for it (the process helpers use `taskkill`) and the
executor avoids POSIX-only calls, but `scripts/test` itself has only run on macOS and Linux, and WSL start-up,
the firewall and the real network are the device setup's (`docs/windows-wsl.md`). Neither has a speedup been
measured on real machines.
