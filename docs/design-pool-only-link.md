# Pool membership is the only link

Design only; nothing here is built. Words follow [glossary.md](glossary.md). `role`, `owner`, `guest`, `person` and `access` join the glossary in slice 9.

Two devices are linked when they are members of one pool, and in no other way. There is one way to become a member, a **join code**, shown as a QR code or typed. The person who makes the code chooses a **role**: the joiner is one of their own devices, or a guest. Joining is the whole of signing on: there is no second account, app or link. A member list, a role and a per-project list, all signed acts of the pool, decide what a device may do.

Away from home: Tailscale is built into Poolhouse, with no separate program or app, and a Tailscale account sign-in is accepted; pool membership and role still decide what a device may do. That is designed separately, and the join link carries what it needs.

## 1. Every way of becoming linked today

Paths are under `app/poolhouse-node/src` (Rust), `app/android` (Kotlin) and `src/poolhouse` (Python).

| Way | Where | Verdict |
|---|---|---|
| Join code | `add_device` (`net.rs:505`), `join_pool` (`net.rs:526`), SPAKE2 `join_code.rs`, `join_exchange`/`join_confirm` (`net.rs:463`); `pool add-device`, `pool join`; `/ui/pool/add-device`, `/ui/pool/join` | **the one way** (2.1) |
| Chosen passphrase | the `passphrase` argument of `add_device` (6 to 200 characters, `net.rs:506`) | deleted: a code is always generated |
| `open` policy: join with no code from the same network | `join_open` (`peer.rs:117`, `net.rs:419`), `Policy` (`membership.rs:46`), the segment admit (`gov/pool.rs:440`), `UNVOUCHED` (`sharing.rs:22`), `found --policy`, `join --fingerprint`, the policy and fingerprint fields of `fleet/pool_routes.py` and `pool-actions.html` | deleted. The nearby list (`nearby.rs`) stays to fill in an address for a typed code |
| Phone link: HTTPS on 7449, bearer token, offer QR | `phone/` (`http.rs`, `enrol.rs`, `cert.rs`, `calls.rs`, `admit.rs`, `attest.rs`), `main.rs:123-135,196-205`; `core/link/`, `core/net/`, `LinkStore`, `poolhouse://link` | deleted: the phone is a node and joins by code. `phone/push.rs` moves to `notify/` |
| Guest access | `guest/` (1,452 lines), listener on 7453, `serve/private.py`, the check in `harnessing.py:630` | deleted by PR #587: a guest is a role |
| Onboard device and trust files | `fleet/onboard/devices.py` (HMAC secrets; `add_accepter` has no caller outside tests), `transfer.py` `mac_gate` (tests only), `pool fetch` (`onboard/cli.py:128`: needs a `trust.json` certificate and `device_secret` that nothing writes), `members.json` (no writer) | deleted; `resolve` and `ssh_address` read member addresses from the roster; `pinned_keys` (`trusted.py`) reads the owner's admin keys |
| Per-device trust lists | `device_trust.rs` (which members' `job` entries count), `sharing.rs` (`sharing.json`, which boards a member gets) | replaced by the role and the project list (section 3) |
| SSH bootstrap | `fleet/onboard/ssh.py`, `remote_install.txt` | kept: it installs and joins nothing; the device then joins by code |
| Install offer | `fleet/onboard/bootstrap.py` | kept: it gives program files to a machine with nothing installed, which then joins by code |

`/ui` on the local network (`--ui-from-lan`) signs in only with a launch ticket from this computer's own window, so it links no other device.

## 2. Target

### 2.1 One join

A member that can admit makes a code (`can_admit`, `gov/ops.rs:327`): a device of the owner's holding an admin key or a live admission signer, or inside the window the person's yes opened. The code is six digits, lasts at most ten minutes, admits one device and closes after three wrong tries.

- The **role is chosen when the code is made** and kept in the issuer's window. The joiner never states it, and the QR code grants nothing by itself. The app shows two buttons, **Add my device** and **Invite a guest**; the CLI is `poolhouse pool add-device [--role guest|owner]`, `guest` by default.
- Making an `owner` code takes the person's yes (`window.rs`); an agent session asking without it is refused at once with the reason. A `guest` code is made as `add_device` is today.
- **QR or typed.** The QR code is the join link the Pool page draws in PR #527, `poolhouse://join?address=A&code=C`, plus `pool=<pool id>` and every further address. Typed, it is the address and the same code. The joiner refuses a pool id other than the link's and shows the pool's name before it sends anything. Unknown fields are ignored, so the away-from-home design adds its own.
- The join is complete when the exchange is: nobody confirms afterwards. The issuing screen shows at once who joined, with its check words and role, and the action that removes it.

The phone runs the node (PR #527), so it joins with the same call as any computer and reads the QR code with its camera. It is a member like any other: it holds what its person's role allows, and it can lend its model once its person turns that on.

### 2.2 Role

There are two roles, and a role is not a stored field: it is **which person the device belongs to**.

- The founding act mints the pool's **owner person** id. A device whose person is that id has role `owner`; every other member is a `guest`.
- The admit body (`gov/body.rs:24`) gains `person`. An `owner` code admits with the owner person; a `guest` code admits with a fresh random id. Only an admin key or a device of the owner person signs an admit, so a guest admits nobody.
- A role belongs to no key type. `gov::keys::Role` (`Admin`, `Recovery`; `gov/keys.rs:195`) says what an admin **key** signs and stays as it is. A charter lists an admin key only for the owner person, and a key counts only while the device that holds it has that role.

| May | `owner` | `guest` |
|---|---|---|
| Call a model the pool offers | yes | yes, and by default nothing else: list, chat, messages, responses, token count; no slot, cache or adapter request fields or paths |
| See a project's board | every project | none until given; then `read` |
| Post notes, messages, files | yes | only on a project given `write` |
| The board `pool` | read and post | read (roster and audit rows, which name board ids); no posting |
| Run jobs on other devices | yes | only on a project given `run`, in a box; a job, file or fetch naming no such project is refused |
| Send and receive test shards | yes | only on a project given `run`, and only where the receiver has a fence |
| Have work run on its own computer by the pool | yes | only for a project it has `run` on |
| Offer its own model to the pool | switch, off on a phone | switch, off |
| Files | project files, the owner's `shared` folder, licensed files | files of a project it can read |
| Add or remove devices | yes, with the key, signer or prompt `can_admit` asks | no; it can leave |
| Change roles, give or take projects | yes, the person's own session | no |
| Approvals and admin keys | sees and decides, holding a key | never |

## 3. One list, one check

```
may(member, need, project) =
    member is active
    and (member.person == owner person  or  access[project][member.person] >= need)
```

`need` is `read`, `write` or `run`. `manage` is what the owner role is, and no list row grants it. Model calls need only active membership. The pool's act chain holds everything: `admit` and `member_remove` (membership), the person on the admit (role) and one new act, `access` (`person`, board id, level or none). It replicates, is signed and is folded with the roster, so there is no second file or fold. Between two concurrent `access` acts the lower level wins. A board id carries no project name.

The node is the only place `may` is computed. `Node::shares` (`sharing.rs:81`) calls it for `boards`, `vector`, `pull` and `push` and in `netsync.rs`; the shard receiver calls it for the request's project (the shard spec gains `project`); the Python daemon asks the node, through the role on the service binding, for jobs, files and model paths. Grants say what a session may do; `may` says what a member device may do.

A change of role or access, and a removal, is signed as a window act is: by an admin key, or by the owner device's key under the person's yes.

### 3.1 Change and remove: one action each

| Action | CLI | App |
|---|---|---|
| Change a device's role | `poolhouse pool role DEVICE owner\|guest` | member row: **Make this my device** / **Make this a guest** |
| Remove a device | `poolhouse pool remove DEVICE` | member row: **Remove** |
| Give a guest a project (in its folder) | `poolhouse project share DEVICE [--level read\|write\|run]` | project screen |
| Take it back | `poolhouse project unshare DEVICE` | project screen |

`project share` and `unshare` are the commands PR #593 adds. All but `remove` are new acts or gain the role rule, and each is the person's own session's: an agent is refused at once, audited with who asked.

A role change is one act (`reassign`: fingerprint, person). To `guest`: a fresh person with no project; the device's admin keys and admission signer stop counting; it is refused when no owner computer with a counting key would be left. To `owner`: the confirmation names the device's check words.

Taking access away acts on every device that has folded it: the member's open connections for the board are cut (`drop_removed`, `net.rs:697`, extended), its shards stopped, its leases released and its streams closed. A job already running continues unless stopped. Copies on the member's disk stay there. A device cut off from the one that made the change serves as before until it hears of it.

## 4. Slices for 0.3.0, in landing order

Test ids are new or changed tests; each fails on the base before the change.

| # | Slice | Release | Lands after; parallel with | Fails first |
|---|---|---|---|---|
| A | PR #593: a board is not shared by default; `project share/unshare` | needed | first; with B | its tests |
| B | PR #527: the phone is a node; joins by code; QR shown and read | needed | first; with A | its tests |
| 1 | Delete `open` and the chosen passphrase; the join link's `fingerprint` form goes with them | needed | A, B; with 6 | `tests/test_pool_join_code.py::there_is_no_join_without_a_code` |
| 2 | Role: `person` on the admit, `add-device --role`, `may`, the guest column of 2.2 (model paths only, no shards, jobs or files, no posting on the board `pool`). Owner devices are shared every board, which narrows A's default to guests; sharing with a guest is person-only | needed | 1; with 6, 8 | `tests/roles.rs::a_guest_sees_no_project_board`, `::a_guest_admits_nobody`, `::an_owner_device_sees_every_board`, `::an_agent_cannot_make_an_owner_code`; `tests/test_member_scope.py::a_guest_gets_model_calls_only` |
| 3 | **PR #587: guest access deleted** | needed | **2**; with 4, 6, 7, 8 | #587's tests |
| 4 | `pool role` and the member row's action | needed | 2; with 3, 6, 7, 8 | `tests/roles.rs::demoting_cuts_boards_shards_and_key_in_one_act` |
| 5 | `access` acts by person replace `sharing.json` and `device_trust`; level `run` opens shards and boxed jobs for that project | needed | 4; with 7, 8 | `tests/access.rs::give_then_take_stops_the_next_pull`, `::a_lower_level_beats_a_concurrent_grant`, `::a_shard_is_refused_without_run_on_its_project`, `::a_shard_is_refused_where_there_is_no_fence` |
| 6 | Join link gains pool id and all addresses; the issuing screen shows who joined | needed | B; with 1, 2 | a `join` test that refuses another pool's id |
| 7 | Delete the phone link: `phone/` but push, port 7449, the Android link client, `phone_check.py`'s link step | needed | B, 6; with 3, 4, 5, 8 | the node has no `--phone` listener; the app has no `poolhouse://link` |
| 8 | Delete the onboard trust files and `pool fetch` | needed (small) | 2; with 3 to 7 | `tests/test_onboard_trusted.py::pinned_keys_are_the_owners` |
| 9 | Documents and glossary: `design-phone-free-pools.md`, `phone-approval.md`, `design-multi-pool-devices.md` (D9), `sentinel-open-join.md`, `node.md`, `android/README.md` | needed | last | `tests/test_glossary.py` |
| 10 | Approve from a member phone: an admin key names its holding device; peer ops `approval_get`, `approval_decide`; push to key holders (`push_register`) | later | 7 | `tests/approvals.rs::a_decision_from_another_members_certificate_is_refused` |

**Why #587 waits for slice 2.** Without roles, a friend who joins by code is a full member, which is more than guest access gave. A release never has guest access deleted and the guest role missing (`v0.2.1` and `main` have no `guest/`, so no release has shipped it).

Slices 1, 2 and 5 change the signed formats; a pool is founded again, not converted, so they are installed together and the pool founded once.

## 5. Attack surface

| Deleted | Protection it gave | What replaces it |
|---|---|---|
| Phone listener, token, pinned certificate in the QR | a separate port and secret; the QR could not be swapped | one listener; TLS 1.3 with member certificates and SPAKE2, which binds both certificates; the joiner sees the pool's name first and offers nothing until turned on |
| Guest listener, pinned guest certificate, private server | model calls only, nothing on disk, limits and 30-day expiry per guest | the `guest` role: model paths and fields only, removed in one action. Not covered: served like any member, so no private server, per-guest limit or expiry, and a shared server's cache timing |
| `open` policy | none (it admitted a stranger) | gone |
| Chosen passphrase | none | a generated code |
| `devices.json`, `trust.json`, `members.json` | per-file secrets and pinned keys | the member certificate and the owner's admin keys |
| `device_trust.json`, `sharing.json` | each device's own say over entries and boards | the owner's signed list, the same on every device; a guest starts with nothing |

Network listeners, authentication, membership and unattended agents reading outside content keep their protections. Widening access is the person's own act, so an agent that read hostile content cannot make an owner code, promote a guest or share a project with one.

Not covered: a leaked `owner` code, used before the person's own device uses it, admits a device with full access until it is removed (the code is single-use, ten minutes, shown on the issuer the moment it is used); a removed or demoted device keeps what its disk holds; a guest reads board ids in the board `pool` and the act chain; each guest device is its own person, so a friend with two devices takes two rows; a key held on a phone is only as strong as that phone's Keystore.
