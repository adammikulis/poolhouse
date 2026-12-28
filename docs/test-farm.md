# Test farm

`poolhouse test TIER [FILE...] --on DEVICE` runs the tests on another device of the pool, so an agent on the Mac
tests Windows, WSL, Linux or another Mac without anyone at that device. It is the entry point the local tiers
use: same tier names, same printed lines, same content-keyed reuse, and `--on all` runs it on every other device.

```
poolhouse test all tests/test_x.py --on "Windows PC"     those files on one device (name or fingerprint)
poolhouse test quick --on all                            the files the change reaches, on every other device
poolhouse test gate --on wsl-box                         the structural checks there
poolhouse test full --on all --split                     (a person) divide the list between this machine and the devices
poolhouse test devices                                     the devices: platform, free slots out of two, last result
```

`--split` divides the files by the seconds per file in `tests/ci-durations.json`, the file CI's shards are balanced by, with
`poolhouse.fleet.shard_split.split` (longest first, to the device that would finish it soonest; a file that names a Mac-only
feature stays here). `scripts/ci_shards.py record` is the one way that file is rewritten.

The exit status is the worst of the runs; 70 means a device never ran its part (not in the pool, shards off,
unreachable, refused, Python 3.13 missing). A refused or unreachable device is named on stderr with its reason.

## Who takes tests and who sends them

Being a member of the pool is the whole rule. There is nothing to enable and nobody to ask: a device takes tests from, and its
sessions send tests to, **every other member a person let in**. A member is let in when it is an active member of a governed pool
and it founded the pool or came in through a join code, a tap, an admission signer's window or a handoff (`Pool::vouched`, from the pool's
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

The node's supervisor names the Python and the package folder that run a shard (`--shard-python`, `--shard-source`), both the
installation's own, and from nothing else: `shard_consent` takes no interpreter or folder, because a node runs a received tree on them and a
session must not choose what it is run with.
No other device sets them, and no session of this device does.

The tests run in an environment Poolhouse keeps under its state (`shard-runner/`, one for each content of the hashed lock): this package's
base libraries and the `test` extra, installed from that lock, which is what the preflight of a test run asks for (`scripts/envcheck.py`,
shipped inside the package). It is large (about 6.2 GB on disk on Linux, 1.9 GB on Windows, 1.3 GB on an Apple Silicon Mac), so it is built
before any shard and never inside one: the first time a device is asked whether it takes tests it starts one install in the background and
answers `preparing`, and it answers yes only when that preflight passes in the environment. A failed or interrupted install is tried again
after a wait that doubles from one minute to an hour; `shard_caps` says why it failed, and `shard-runner/prepare.log` holds the whole output.
Until the environment is there a shard is refused. Nothing is installed at need inside a run (`POOLHOUSE_INSTALL_AT_NEED=off`). Environments
of older locks are removed once no run uses them. One whose `site-packages` gained or lost an entry, or whose base Python is gone, is checked
again before use; a file changed in place is not noticed (anything running as this user can change it). The tree under test runs its own
preflight too, so a tree whose `test` extra asks for a newer release than this device's lock holds is refused by it. A test that needs a
library outside the base and the `test` extra fails on such a device.

### Running a member's tests

Invited members can send tests with no approval. Their tests execute as this device's user, with a scratch checkout and a cleaned environment. On macOS, Seatbelt additionally restricts access to credential folders, Poolhouse state, keychain services and agent sockets. Windows, Linux and WSL do not currently have that fence: an invited member's test code can access files and credentials available to the device user. Pool membership should therefore be limited to people trusted to run code on the device. Open-joined devices and outsiders cannot send tests.

The receiver selects the interpreter and command. Results are read as regular files without following links; runs are limited in size and duration. The Windows Job contains descendant processes. On POSIX, a child that leaves the owned process group may outlive the run; its termination is not confirmed, and the result says that a process of the run was left (the output tail ends with that line). A program under the sandbox a test applied to it (`sandbox-exec` on macOS) stays in the run's group and ends with it. A Mac that cannot apply the fence runs no received test at all. A device can turn test sharing off.

## What runs where

| step | where | what |
| --- | --- | --- |
| pick the devices | the Mac | the pool's other active members, from the local node; `all` or a name or a fingerprint |
| ask what they take | the Mac's node to each device | `shard_caps`: accepts or why not, platform (a WSL Linux says `wsl`), free slots |
| reuse | the Mac | a file that passed on that device with this content, platform and tier is not sent |
| pack and upload | the Mac to the device | the working tree as a gzip tar (uncommitted edits travel), 256 KiB at a time, over the node's TLS |
| run | the device | its node checks the digest, takes CPU slots from its lease service, starts the executor on the Python 3.13 and package folder of its installation, which unpacks the tree into a scratch checkout and runs `poolhouse test TIER --no-reuse` there in the environment above |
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
  The executor builds the only command it runs: `poolhouse test TIER --no-reuse --junitxml=OWN FILE...`.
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
- Cancel and time: the executor enforces `timeout_s` through its owned test process handle. The node asks the executor to cancel through its private channel; an executor that has not ended `KILL_AFTER` (15 s: what it allows itself, the runner's 10 s after SIGTERM and two 2 s output waits, and a second) after the request is ended through the process group the node owns (on Windows, the process tree it owns), and what the executor left in the group is ended with it. The executor's end is seen without reaping it (`waitid` with `WNOWAIT`), so its number, which is its group's, is held until the group has been swept and no other process's group can be signalled by mistake. The run is in a session of its own that the executor started, and says where it is in `run.group` in the job folder (`starting` first, then the group); a hung executor is ended by force after its run's group, which the node signals only if it is a session of its own and neither the node's nor the executor's, and a run whose group is not known to the node (`starting` and no group) is not called gone. A shard whose group and run are gone is `cancelled`: its slots are given back, its tree is deleted and it no longer counts toward `MOST_RUNNING`, so cancels and removed members never wedge the device. A shard whose group or run still holds a process after that (or whose run's group is not known) stays `unresolved`, with its slots, and is said so. A POSIX descendant that left the group on its own (`setsid`) is not in it: the executor ends the run's group before it exits and says in the output when something got away, and this device signals no process it cannot show is the run's own. The executor says `starting` before its run and deletes the file when the run is reaped and in a `finally` when it fails before the run begins; an executor that ended by itself leaves nothing to end, so a `starting` it left is read as "no run began" and the shard is resolved at once with the real result. When the run's leader is gone but its session still holds a process, that session is listed, ended and waited for before the shard is called gone; a group number no one leads and no process lists (0, a negative number, 1, an unused one) is not a run of this executor's and is never called gone. A process list that cannot be read is unknown, not empty: it is asked again with a back-off (0.5 s, doubling to 8 s) until `RETRY_FOR`, after which the slots are released and the shard is `failed` with the reason.
- What a run may spend (`shard_limits.py`, `shard/proc.rs`): time (`timeout_s`), 64 MiB of output, and, besides, `MOST_PROCESSES` (1024) processes at once, half of the device's memory and half of the free space of the disk the scratch folder is on. A run over a cap is ended and its output says which (exit 125). On Windows the Job object of the executor holds the process count and memory caps and the disk is watched; on POSIX the run's own process tree is read once a second (psutil): no per-run limit exists there (`RLIMIT_NPROC` counts every process of the user, macOS keeps no `RLIMIT_AS` or `RLIMIT_DATA`), so a burst between two readings is not caught, the scratch folder is walked in a thread of its own (a walk that is slow, or a run that leaves more than `MOST_FILES`, never delays the run's cancel or its time limit), the answer of `shard_caps` to the fence question is kept for a minute and until the fence's files change, and a process that left the tree (its parent ended, or `setsid`) is not counted. Linux and WSL receive tests unfenced as the device user, as stated above.
- Output and results: a runner that writes more than 64 MiB is cancelled (exit 124); a result is at most 900 KiB
  (3000 slowest tests, 200 failures); the executor's own output tail is 8000 characters.
- Environment: the executor starts without `PYTHONPATH`, `PYTHONHOME` and the variables that mark an agent's
  shell (`CLAUDECODE`, `AI_AGENT`, `POOLHOUSE_WORKSPACE_*`, `POOLHOUSE_SESSION_*`, ...); the runner also loses
  anything that looks like a credential, and gets its own `POOLHOUSE_HOME` inside the scratch folder.
- Per-device results: the reuse key holds the device's fingerprint, its platform (`wsl` included), Python and the
  tier besides the file's content key, so a pass on Windows never satisfies macOS or WSL. Only a run that ended
  with pytest's exit 0 or 1 records passes, and only for files with passes and no failures. The ledger is
  `remote-results.json` in the project's reuse folder; `poolhouse test devices` reads the last result from it.
- Retired: the member HTTP route (`/workspace/v1/test-shards`), `Settings.test_shards` and
  `fleet/shard_consent.py`. There is one remote path.

## Windows, WSL, Linux

Each of those is its own pool device with its own node, certificate and mode; WSL is not the Windows around
it. The Python used is the one that started the node, and it must be 3.13: otherwise the node says "Python 3.13 is needed and PATH is X" and the
sender sees it as a refusal. Files are written byte for byte and the scratch checkout is made with
`core.autocrlf=false`, so line endings are the sender's. Paths in the tree are POSIX relative names; the device
joins them with its own separators, and a name with a backslash or a drive is refused.

**Windows, Linux and WSL run a received test unfenced, as the device user.** There is no filesystem fence there (only macOS has one), so the code of
an invited member can read and write whatever the device's user can, credentials included. The owner decided to ship it so: membership is the only
rule, and only people trusted to run code on the device are invited. What the device does hold on those platforms is a clean environment, a scratch
checkout, home and state of the run, a time limit, a cap on output, processes, memory and scratch disk, and the process group it
ends by force. It is not a sandbox.

## What a received run can still do

Said plainly, because a fence is not a promise of more than it keeps.

- **On a Mac the run is fenced, and it can still:** read and write its own scratch folder and its own temporary folder (`$TMPDIR`, a folder in `/private/tmp` outside the scratch one, which the caps count too); open
  a TCP connection to `127.0.0.1`, so any local service that asks for no login is reachable from a received run; use the CPU of the device up to the caps below and its time limit.
- **The broker folder.** The account's folder of test-run locks (`~/.cache/dev-test-slots`, or `DEV_TEST_SLOTS_DIR`) is not handed to a received run. The run gets a folder of its own under its scratch
  folder (`DEV_TEST_SLOTS_DIR`), so it takes no lock of the account's and writes nothing of the account's; on Windows, Linux and WSL the same folder is set in its environment (those runs are not fenced, as below).
- **Escaped descendants.** A process that leaves the run's session (`setsid`, then fork or spin) is outside the group the executor ends and outside the tree that is counted for the caps: it outlives the run, and
  the node does not signal a process it cannot show is the run's own. It is the one thing left on a fenced Mac that a received run can use against the device (the process table's per-user limit, `kern.maxprocperuid`).
- **When the node ends.** The executor's control pipe ends with the node, and the end of that pipe cancels the run (it did not before: a node that crashed left a run going up to its time limit).
- **What is left behind.** The scratch folders of a run that was ended by force are removed by the node, and at start the node removes the ones that are older than the longest a run may last (`poolhouse-shard-<executor>-...` in the
  temporary folder). The folders of finished shards under the node's state are kept, as before, up to `MOST_KEPT`.
- **Who is told what.** `shard_caps` tells a member the platform, the cores, the name, the fingerprint and how busy the device is; a device nobody vouched for (one that joined under `open`) is told only that it is not taken, and why.

## Tests

`app/poolhouse-node/tests/shard_default.rs` (two real devices of a secure pool, then of an open one: members take and send with no
grant and no consent step, an open joiner and a removed member are refused, `off` stops the next upload and the next send, a device
that is off takes none) and `app/poolhouse-node/tests/shard.rs` (two real devices, TLS on loopback, a shell stub for the interpreter): the
modes, membership and revocation, a forged requester, every malformed request, ordering and size of an
upload, the lease, two at once, cancel killing a grandchild. `tests/test_testfarm.py` (the executor as the node
starts it, over a real git tree whose `poolhouse test` is a stub: hostile trees and jobs, the environment, the
ledger keys, the report, the command line) and `tests/test_testfarm_nodes.py` (two node processes on loopback
ports, no beacon, no multicast, with a real executor: consent, a run, reuse, a failure, the gate, an escaping
tree, cancel, the two-at-once cap, devices by name and fingerprint) cover the Python side.

## Not verified

Native Windows has not yet run this test-sharing path on an installed device. Neither has a speedup been measured on real machines.
