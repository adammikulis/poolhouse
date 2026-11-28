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

Being in a secure pool is what turns it on. There is nothing to enable on either end: a device takes tests from, and its
sessions send tests to, **the members a person vouched for** in a pool whose joins need a person. A member is vouched for
when it is an active member of a governed pool whose policy is `secure` and it founded the pool or came in through a join
code, a tap, a delegate's window or a handoff (`Pool::vouched`, from the pool's own roster, `by` of each device). A device
that joined under policy `open` (nobody signed for it), a member the pool removed or that left, and every device of a pool
that is not governed are not vouched for. The rule needs both ends: this device must itself be vouched for, so a device
that joined a pool under `open` takes nobody's tests by default, whoever founded that pool.

This replaces the experimental feature `remote-tests` and the typed yes at each device. Each device has one mode, kept in
`<state>/shards.json` (absent means the default) and changed at the device by its person, or by its agent on the person's
order, with `python -m poolhouse.testfarm.consent` (audited on the pool board, and the next upload obeys it):

| mode | takes tests from | a session sends tests |
| --- | --- | --- |
| `on` (the default) | every vouched member, and any device a person allowed | to a vouched member with no grant |
| `gated` | only the devices a person allowed, one by one: `allow DEVICE`, or `gated --from DEVICE` | with the standing `shard_call` grant (docs/node.md, "Standing grants") |
| `off` | nobody | with the standing `shard_call` grant |

```
python -m poolhouse.testfarm.consent status [--json]          the mode, and the members whose tests this device takes now
python -m poolhouse.testfarm.consent gated --from "MAC NAME"  ask first: only the devices named (a typed yes for each)
python -m poolhouse.testfarm.consent allow DEVICE... | deny DEVICE... | off | on [--python PATH] [--repo PATH]
```

A DEVICE is a name from `poolhouse test-devices` or a fingerprint. `allow` is the typed approval `gated` uses (it is the
`shard_consent` grant, a person's own command); `deny` refuses a device in every mode, and `allow` takes it back. `off`
and `deny` stop the next upload at once and end that device's runs that are going; putting a member out of the pool
(`member_remove`) takes it off both lists, ends its runs and refuses it at the connection. A device that is not taken
can ask whether tests are taken (`shard_caps`) and nothing else: `shard_put`, `shard_start`, `shard_status` and
`shard_cancel` are refused with `denied`, and the refusal is an audit entry on the pool board (at most one a minute for
each device). A change is an audit entry naming the session and the device. A `shards.json` the node cannot read counts as
`off`, never as the default.

The Python and checkout that run a shard are the interpreter and checkout of the process that started the node
(`--shard-python`, `--shard-repo`, from the supervisor; the Python must be 3.13). A person who wants others passes
`--python` and `--repo` to `consent on`. The node tells the sender when either cannot be used.

What a vouched member can do under the default, so it can be judged: any member of the pool who is not the owner, but was
let in by a person with a join code or a tap, can ask every other vouched member to run a tree's tests there as that
device's user (`shard_start`: a tier, up to 200 files named `tests/NAME.py`, a tree it uploads; the argument list is built on
the device, never taken from the sender) and a session of that member's device needs no grant to do it. Any process that
runs as that user on a vouched device and registers a session with its node can do the same, so a device's trust in the pool
is the trust in each person it let in and each account on those devices. The limits are the ones below (two runs at a time,
24 MiB, 256 MiB unpacked, the lease, the time limit); an `open` joiner, a removed member and a stranger get none of this.
A session that sends with no grant leaves a `shard_send` audit entry at each `shard_start`, beside the receiving device's own
`shard_start` and `shard_done`. A person who does not want it sets `gated` or `off` on that device.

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
`op` and `by`, the session behind the token, as a label for the audit trail; it needs the standing `shard_call` grant only in `gated` or `off`, or to a member that is not vouched for) and `shard_consent` (the mode, a grant, a person's own command).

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
it. The Python used is the one that started the node, or the one the person named with `consent on --python`, and it must be 3.13: otherwise the node says "Python 3.13 is needed and PATH is X" and the
sender sees it as a refusal. Files are written byte for byte and the scratch checkout is made with
`core.autocrlf=false`, so line endings are the sender's. Paths in the tree are POSIX relative names; the device
joins them with its own separators, and a name with a backslash or a drive is refused.

## Tests

`app/poolhouse-node/tests/shard_default.rs` (two real devices of a secure pool, then of an open one: the default takes and
sends with no grant and no consent step, an open joiner and a removed member are refused, `off`, `gated` and `deny` stop the
next upload) and `app/poolhouse-node/tests/shard.rs` (two real devices, TLS on loopback, a shell stub for the interpreter): the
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
