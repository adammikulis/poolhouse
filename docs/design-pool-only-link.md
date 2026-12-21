# Pool membership is the only link

Design only; nothing here is built. Words follow [glossary.md](glossary.md). `person` and `access` join the glossary when slice 2 lands.

Two devices are linked when they are members of one pool, and in no other way. A person's phone and computer are linked because both joined the person's pool; a friend's computer is linked because it joined. Every other way one device trusts another (a phone link with its own port and token, a guest list, per-device trust files, a pinned-key list) is a second trust list and is deleted or becomes a view of the member table. What a member may see is scoped by project (section 5).

## 1. Inventory

Paths are under `app/poolhouse-node/src` (Rust), `app/android` (Kotlin) and `src/poolhouse` (Python) unless stated. Counts are lines now.

### 1.1 The node's phone side (Rust)

| Mechanism | Where | Verdict |
|---|---|---|
| Phone record, state, token hash, `MOST_PHONES`, `by_token` | `phone/mod.rs:34-150`; fields `node.rs:101-112`, init `node.rs:261-262` | deleted: a phone is a member row |
| One-time offer, `make_offer*`, `enrol`, `add_bytes`, `spend_offer` | `phone/enrol.rs:60-250` | deleted: the join code replaces the offer; the SPAKE2 exchange replaces `spend_offer` |
| `poolhouse://add-phone` link with `pin`, `secret`, `endpoints`, `admit` | `phone/calls.rs:36-45` | deleted; replaced by the QR of 2.1 |
| Phone endpoint: HTTPS on 7449, bearer token, `/phone/v1/*` | `phone/http.rs:178-354`, started `main.rs:123-135,200-205` | deleted: members use the peer listener |
| Endpoint certificate the QR pins | `phone/cert.rs` (71) | deleted |
| `phone_info`, `phone_offer`, `phones`, `phone_remove` local calls | `phone/calls.rs:11-92`, `api.rs:39,255,316` | deleted; `pool_status` lists members |
| Phone add and remove as approval kinds | `approvals/mod.rs:47-48`, `approvals/content.rs:32-35,57,77-78,239-270`, `approvals/decide.rs:68,138,178,190,226-230`, `phone/enrol.rs:252-318` | deleted: a join is a join, a removal is `member_remove` |
| Listing the phone as an admin key at add (`admit.rs`: `draft`, `check_decision`, `submit`) | `phone/admit.rs` (99) | deleted; the admin key is listed by the pool's own `admin_add` act with the key bound to a member (2.3) |
| `phones.json`, `phone.json`, `device_trust.json` state | `node.rs:261-262`, `main.rs:129` | deleted |
| Hardware attestation of a phone key | `phone/attest.rs` (146 and submodules); `tests/test_phone_attestation.py` | deleted: no member can verify it today (`docs/design-pool-keys-and-custody.md` 3.9); returns with an evidence kind |
| Sealed notification (RFC 8291) and delivery | `phone/push.rs` (294) | kept, moved to `notify/push.rs`; registered through a peer op (2.4) |
| `words` (check words of a fingerprint) | `phone/mod.rs:160`, used `nearby.rs:42`, `window.rs:87` | kept, moved beside `cert.rs` |
| Phone as a person key: `add_phone_key`, `has_computer_key`, claim `phone-keystore` for enrolled rows | `grants/person.rs:135-138,203-212` and tests | rewired: only this device's own keys stay in `persons.json` |
| "A pool's grants come from an approval on a phone" | `grants/authority.rs:33`, `grants/calls.rs:110`, `approvals/request.rs:41,92` | reworded: from an approval by a member that holds an admin key |
| Phone-owned governance verifier (binding, checkpoint, clock, request, request text) | `gov/phone_verify/*` (926 with tests) | rewired: the request check and the request-text renderer (`request.rs` and the 150-line renderer beside it, 229) stay as the review any key-holding member runs before it signs; `mod.rs`, `checkpoint.rs`, `clock.rs` (344) go, because a member's own pool copy is the proof |
| First owner claim by the founding device's person session | `gov/owner_claim.rs` (84) | kept: it enrols a key held by a member device |

### 1.2 Other trust lists (Rust and Python)

| Mechanism | Where | Verdict |
|---|---|---|
| Counted-devices list for `job` and `grant` entries | `device_trust.rs` (112), `landing.rs:20,198`, `grants/book.rs:179`, `jobs/fold.rs:331` | deleted. Entries count when the writer is an active member and the person's access to the board allows it (section 5). `device_trust` leaves `grants/spec.rs:12` and `approvals/content.rs:27,71,130` |
| Per-board sharing choices per device | `sharing.rs` (127), `peer.rs:148-159,227-229`, `netsync.rs:45` | replaced by the access list (section 5) |
| Per-device HMAC trust file | `fleet/onboard/devices.py` (117). `Devices.add_accepter` has no caller outside tests (`tests/test_onboard_devices.py`, `test_onboard_tailnet.py`, `test_onboard_sharing.py`); production reads only `fleet/daemon.py:264`, `fleet/callers.py:66-73`, `onboard/transfer.py:~105-130` | deleted. The file is empty in every real install, so it is a copy of nothing; a member is identified by its certificate (`callers.py:32-46`), and `Access.mine` becomes "the member is a device of this person" |
| Pinned signing keys | `fleet/onboard/trusted.py:47-67` reads `members.json` (no writer), `trust.json` (written by `onboard/cli.py:154,168`) and `signing.json`; used by `serve/guarded.py:14,138` | becomes a view: the Ed25519 public keys of active member certificates plus this device's own key; revocation is member removal |
| Bootstrap offer with its own pin, key and `device_secret` | `onboard/bootstrap.py` (248), `onboard/cli.py:125-178`, `onboard/transfer.py` `mac_gate`, `callers.py:72-73` | `device_secret` and the offer's pin go; program transfer between members authenticates by member certificate |
| SSH bootstrap | `onboard/ssh.py` (243), `ssh_cli.py` (82) | kept as transport only; it ends by running `poolhouse pool add-device` on the target, which waits for a join code (2.1) |

### 1.3 Guest access (Python)

`guest/` (1,452 lines: `gateway.py`, `joining.py`, `store.py`, `control.py`, `local.py`, `wire.py`, `engine.py`, `disclosure.py`, `requests.py`, `__main__.py`), `docs/guest.md` (77), `tests/test_guest*.py` (512), `harnessing.py:46,629`. All deleted. `serve/private.py` (55) and the `private` field of `serve/backend.py:354` are deleted unless a reader other than `guest/` is found when the slice is cut.

### 1.4 Android

| Mechanism | Where | Verdict |
|---|---|---|
| Link offer (`poolhouse://link`, `pin`, `code`, `at`) | `core/link/LinkOffer.kt` (79) | replaced by the join QR |
| `linkPhone`, code proof, `Protocol.kt` (73) | `core/link/Linking.kt` (91) | replaced by the join exchange |
| Pinned-certificate HTTPS and REST client against `/phone/v1/*` | `core/net/PinnedTls.kt`, `PhoneClient.kt`, `PhoneApi.kt`, `Http.kt`, `PhoneError.kt` (536) | replaced by a member client (2.1) |
| Link record and key | `core/net/PhoneClient.kt:24-32` (`PhoneKey`, `Link`), store `PoolStore.kt` | replaced by a pool record and two Keystore keys |
| Screens | `ui/ScanScreen.kt:85`, `LinkScreens.kt`, `Unlinked.kt`, `ui/PoolScreens.kt:72,109`, `PhoneViewModel.kt` linking | rewired to "Join a pool" |
| Lending the on-device model "to a linked computer's pool" | `llm/pool/PoolProtocol.kt:42`, `PoolWorker.kt:132-198` (long-poll `model/next`) | rewired: the phone is a member that offers a model (2.5) |
| Host-side harness | `phone_check.py` (467), `tests/test_android_phone_check.py`, `test_android_phone_api.py`, `core/src/testFixtures/.../SampleComputer.kt:69` | deleted with the REST client |

The node serves none of the REST operations the app calls (`me`, `devices`, `jobs`, `sessions`, `inbox`, `link`): the app has run only against `SampleComputer`. Deleting the client removes no working path.

### 1.5 Documents

`docs/phone-approval.md` (595; its first section already says no command reaches the node's phone side), `docs/design-phone-free-pools.md` (544), `docs/guest.md`, `app/android/README.md` "Linking", `docs/node.md` phone sections. Rewritten or deleted in slice 5.

## 2. Target

### 2.1 How a phone joins

A member of the pool shows a join code (the existing `add_device` window, `net.rs:496`). The code has two forms of one thing:

- typed or spoken, as today;
- a QR whose text is `poolhouse://join?v=1&code=<join code>&at=<address>&at=<address>` and nothing else. No pin, token, offer or certificate hash: the exchange itself binds both certificates (`join_code.rs:1-9`, SPAKE2 over the two fingerprints), so a machine in the middle fails the exchange.

The phone scans (`ScanScreen.kt`), then, for each address until one answers:

1. opens TLS 1.3 to the member's peer listener with its own device certificate (the member records the certificate it saw);
2. `join_exchange`, `join_confirm` (`peer.rs:222`, `net.rs:455-491`): the phone proves the code and receives the sealed record of the pool, as any device does;
3. `acts`, `members`, `boards` to fold the pool (`gov/wire.rs`).

A person adds the phone to the person's own pool from a member the person holds; the code says so (`for=me`) and the admit act carries the person (2.2). A phone that is another person's joins as a new person.

**Keys on the phone.** Two Keystore keys, both created at install and never exported:

| Key | Use | Prompt |
|---|---|---|
| Device key (Ed25519, in a Keystore-wrapped file where the platform has no Ed25519 key) | the device certificate and the board-origin signatures, as every member | none; it must work with the screen locked |
| Approval key (P-256, hardware, StrongBox where present) | signs approvals and, when listed, admin acts | fingerprint or device credential for each use |

**Client code.** The join exchange, certificate, peer framing and pool fold are the node's own (`join_code.rs`, `cert.rs`, `tls.rs`, `peer.rs` client half, `gov/`). The phone uses that code: the `poolhouse-node` library is split so a `poolhouse-peer` crate holds them and builds for `arm64-v8a`, called through a JNI layer (about 250 lines of Kotlin and Rust glue). A second Kotlin implementation of SPAKE2, framing and the governance fold is the parallel system this design avoids (open question 1).

### 2.2 What a member is, and what limits a phone

There is one member row (`membership.rs:133`) and one trust list: the pool's. A row gains a `person` field in the admit body (`gov/body.rs:24`): the member that makes the join code states whether the joiner is the person's own device or a new person, and every member folds the same answer. A person is the set of member devices that carry one `person`.

A member with less capacity is expressed by what it does, never by what it is trusted with:

- **Facts, not roles.** A device announces its capacity (`hello`, `facts.rs`: memory, accelerator, free slots, `capacity` in the glossary). The broker places work by those facts; a phone with 8 GB and no accelerator is offered no 70 GB model.
- **Boards by interest.** A member holds the pool's own board (governance acts, roster) and pulls a project's board only when the device opens it (`boards`, `vector`, `pull` already work per board, `peer.rs:227-229`). A computer opens every board it has access to; a phone opens the boards the person reads. No board sync is switched off; the phone does not ask for what it does not show.
- **Reachability by `attach`.** A phone is not dialed. It opens the connection and sends `attach` (`peer.rs:244-249`, `Net::register_reverse`), and members send it requests over that connection.
- **Limits are limits.** `limits.rs` and the listener caps apply to every member alike; a phone's lower numbers are its own settings.

### 2.3 Approvals and admin keys

An admin key is held by a member device and listed in the charter: `AdminKey` (`gov/keys.rs:248`) gains `device`, the fingerprint of the active member that holds it, and `acceptance_message` includes it. A key may be listed only for an active member whose admitted `person` equals the key's `person`. A computer's key (`keystore-prompt`) and a phone's key (`phone-keystore`) are the same kind of row. A device is never an admin; the key it holds is.

`Authority` (`grants/authority.rs:1-30`) stops requiring that this device enrolled the key (`UNKNOWN_KEY`): a decision counts when the charter in force lists the key, its `device` is an active member, and the decision arrived on a connection authenticated by that member's certificate. `persons.json` keeps only this device's own keys.

Every use of the phone side today, and where it goes:

| Use today | Target |
|---|---|
| Approval list `approvals`/`get` over the bearer token (`phone/http.rs:71-136`) | peer op `approval_get`, members only; a member holding no admin key gets "no key here" |
| `decide` with a signature over the challenge (`approvals/decide.rs`, `challenge.rs`) | peer op `approval_decide`; the challenge, the plain-words text and the one-time nonce are unchanged; the check adds "the caller's certificate is the key's `device`" |
| Second signature for a phone listed at add (`admit.rs`) | deleted; a key is listed by `admin_add` signed by the existing admins and the new key's acceptance, as for any key |
| Phone verifies the chain before signing (`gov/phone_verify`) | the member's own pool copy; the request check and renderer run before any admin act is signed, on a computer or a phone |
| `phone_add`, `phone_remove` approvals | gone: `add_device` and `member_remove` with their existing approvals |
| `block_lift`, `blocks` (`approvals/answered.rs`) | unchanged; keyed by the deciding key |
| `owner_claim` | unchanged |
| Announcements to phones (`phone/mod.rs:166-184`) | `notify::announce`, to the members that registered an endpoint (2.4) |

An approval stays a person's act, never a pool-feature gate: a join-code member uses the pool's features with no approval step (AGENTS.md), and the approvals above are only the ones that exist today for admin acts and chosen actions.

### 2.4 Push

A phone registers `{endpoint, p256dh, auth}` with a member through the peer op `push_register`, kept in that node's local facts under the phone's member fingerprint, never on a board. The node seals each notification to the registered key (`push.rs`, unchanged) and sends only to members holding an admin key that the pool lists. The push service sees ciphertext and an opaque id. A phone that never registered, or is off, reads the same list on `attach` when the app opens.

### 2.5 The phone lends its model

The phone offers its model as any member does (`offer`, `service_binding`, `services.rs`), over its `attach` connection. The long-poll `model/next` protocol in `PoolProtocol.kt` and `PoolWorker.kt` (417 lines) is replaced by the member service call; "to a linked computer's pool" becomes "to the pool". The phone's switch stays, off by default.

## 3. A friend is a full member

A friend's computer joins with a join code from a member and is a member like any other: its certificate is in the roster, its board logs verify, it can serve models, take jobs and be given access to projects. It is a new `person`. It sees only the pool board and projects it was given access to (section 5). It is removed with `member_remove`, one action, and the removal cuts its logs (`roster.log_cuts`).

`guest/` gave model calls only, through a private server that kept nothing on disk and a listener that answered nothing else. A member's model call is an ordinary pool call served through the broker, and the private server is deleted with the listener. That is the cost of "full member"; the host's protection is that the member has no access to any project it was not given, and removal is one action.

## 4. What moves from where

| Today | Target |
|---|---|
| phone token, push key, key fingerprint in `Phone` | member certificate, `push_register`, `AdminKey.device` |
| guest certificate pin list (`guest/store.py`) | roster |
| `device_trust.json`, `devices.json`, `members.json`, `trust.json`, `phones.json`, `sharing.json` | roster and the access list |
| one QR with `pin` and `secret` | one QR with `code` and addresses |

## 5. Scoped access

Membership links devices; it does not open projects. A member sees project or job data (board entries, jobs, runs, logs, notes, files, messages) only for projects its person has access to.

### 5.1 Today

Scoping exists in one place and is the wrong shape.

- `sharing.rs:81`: `Node::shares(board, member)` answers every `boards`, `vector`, `pull`, `push` (`peer.rs:227-229`, `hosted` at `peer.rs:148`) and `netsync.rs:45`. A member that joined by a join code is shared **every** board unless this device says otherwise; only a member that joined `open` is shared none (`sharing.rs:5-7,82-85`). The choices are per serving device, in `sharing.json`, never replicated.
- `board_share` (`grants/spec.rs:12`, `sharing.rs:105`) changes one choice on one device and needs the person's own session. A project held on three devices needs three edits.
- Test shards: `shard::consent` is `on` by default and sends a tree to every vouched member (`shard/mod.rs:1-9`, `peer.rs:231-237`). A friend's computer receives repository snapshots for tests.
- The Python daemon scopes a member's own submissions only by submitter: its jobs, files and fetches are visible to it alone (`fleet/api.py:251-258,360,434,448,778`, `member_view.py`). It is scoped to the member, not to a project; a member's job runs in a box and reads no project data.
- Roles and grants (`grants/spec.rs`) name sessions, classes and accounts, never members. The activity log is per user and local; the local API is the owner's socket.
- Model serving is pool-wide by design and stays so.

### 5.2 Target: one access list per project, on the project's board

An access list is a fold of signed `access` rows on the project's board, the board whose entries a project already has. A row names a person and a level, `member` (read and write the board) or `manage` (also change the list), or revokes one. The board's creator holds `manage`. A row counts when a member device of a person holding `manage` signed it with its device key (the key that signs the device's own log). It needs no admin act and no hold: giving access takes effect when the row replicates.

Enforcement is the existing `shares` check, with a different source: `Node::shares(board, member)` is true when the member's `person` has access in that board's folded list. `sharing.json` and `board_share` are deleted; `shares` keeps its callers (`peer.rs`, `netsync.rs`). Two further callers use it:

- shard targets: a tree goes only to members whose person has access to the project;
- `device_trust::writers` goes (1.2): a `job` or `grant` entry counts when its writer's person has access to the board.

A person's access applies to every device of that person, so a person's phone, laptop and desktop see the same projects with one row.

What "part of a project" means:

| Thing | Rule |
|---|---|
| Messages, notes, entries of any kind, `job` rows (jobs and their runs), leases mirrored to the board | on the project's board; a member receives them only with access |
| Job logs and outputs | in the job chain of the same board (`docs/design-job-log.md`), so the same rule; bytes of a log stay on the device that ran it and are fetched only by a member with access |
| Files (`files.rs`, `file_get`) | a message on the board names the blob; `file_get` answers only a member with access to that board |
| Source tree and shards | sent only to members with access |
| A member's own submitted jobs on another device (`member_view`, `member_box`) | unchanged: scoped to the submitter; the daemon refuses a submission that names a project the submitter has no access to |
| Model serving, capacity, the pool board (roster, acts) | pool-wide; every member |

### 5.3 Give and revoke

One action each way, from the app and the CLI:

```
poolhouse project share  PROJECT PERSON [--manage]      # give access
poolhouse project unshare PROJECT PERSON                # revoke
```

Both write one `access` row on the project's board and return. The app has the same two actions on a project's screen, listing people with their devices. The list shows a person by name (the name its member row carries) and its device count.

**Revoke in progress.**

- A serving device stops answering that person's devices for the board at its next request, and a connection already open is cut (as for a removed member, `membership.rs` header).
- Jobs the person started stay as rows on the board; runs in progress on the person's own devices are the person's; runs in progress on other devices continue to their end unless the board's `manage` person stops them (`job stop`). The person's agents stop receiving the board.
- Copies the person's devices already hold stay on those devices. Revocation ends new data; it cannot unsend what a member's disk holds. A member that must lose its data is removed (`member_remove`, which cuts its logs), and a member removed loses all access at once.

**A friend.** A friend's computer joins, shows in the member list, and sees no project. A `manage` person runs `project share PROJECT FRIEND`. The friend's computer starts pulling that board and runs jobs posted there; `project unshare` ends it. Joining is not what lets a person in; access is.

### 5.4 One mechanism

Access is one list per board, read by one function (`shares`). The list replaces `sharing.json`, `board_share`, `device_trust.json`, the shard target list and the default of "every board" for a code member. It is not a second mechanism beside grants: grants say what a session may do, access says which person's devices receive a board.

## 6. Slices, in landing order

Test ids are the new or changed test; each fails on the base before the change.

| # | Slice | Files | Fails first | Lines out / in |
|---|---|---|---|---|
| 1 | **Project access.** `access` rows and fold; `shares` reads it; default is no board for a member; `project share/unshare`; shard targets and `file_get` check it; `device_trust` goes | `sharing.rs`, `device_trust.rs`, `peer.rs`, `netsync.rs`, `shard/*`, `files.rs`, `landing.rs`, `grants/book.rs`, `jobs/fold.rs`, a new `access.rs`, `gov/body.rs` (`person` on admit), `src/poolhouse/workspace/` project command | `tests/access.rs::a_member_joined_by_code_sees_no_board`, `::give_then_revoke_stops_the_next_pull`, `::a_second_device_of_the_person_sees_the_same_projects`, `::a_shard_goes_only_to_a_member_with_access`; `device_trust.rs` tests removed | about 520 out, 420 in |
| 2 | **Guest deletion.** Delete `guest/`, `docs/guest.md`, its tests, the `harnessing.py` check | `src/poolhouse/guest/`, `harnessing.py`, `tests/test_guest*.py`, `docs/guest.md`, `serve/private.py` if unused | `tests/test_pool_member_serves.py::a_member_with_no_project_access_gets_model_calls_only` (a full member reaches models and no board); an import test that `poolhouse.guest` is gone | about 2,100 out, 60 in |
| 3 | **Node phone side out; member approvers in.** Delete `phone/` but `push`; `AdminKey.device`; `Authority` reads the charter; peer ops `approval_get`, `approval_decide`, `push_register`; move `words`; trim `phone_verify` | `phone/`, `approvals/*`, `gov/keys.rs`, `gov/charter.rs`, `grants/authority.rs`, `grants/person.rs`, `peer.rs`, `node.rs`, `main.rs`, `api.rs`, `gov/phone_verify/`, tests `phone_*.rs`, `kit/phone.rs`, `grants_authority_phones.rs`, `tests/test_phone_*.py` | `tests/approvals.rs::a_member_device_key_decides_over_the_peer_link`, `::a_decision_from_another_members_certificate_is_refused`, `::a_key_listed_for_a_removed_member_decides_nothing`; the existing endpoint and enrolment tests are deleted | about 3,350 out, 450 in |
| 4 | **Android join client and QR.** `poolhouse-peer` crate and JNI; join, member client, `attach`, `push_register`, approval screens; remove REST client | `app/poolhouse-node/` (crate split), `app/android/core`, `app/android/app`, `app/android/llm/pool`, `phone_check.py` | `app/android/core/src/test/.../JoinTest` (join against a real node in a test process, using the node's own join code), `ApprovalTest` (decision verified by a node), and `tests/test_android_phone_check.py` rewritten to the join QR | about 2,400 out, 1,500 in |
| 5 | **Onboard trust files become views.** Delete `devices.py`, `members.json`/`trust.json` reads, `device_secret`, `mac_gate`'s device branch; `pinned_keys` reads the roster; program transfer authenticates by member certificate | `fleet/onboard/{devices,trusted,transfer,bootstrap,cli}.py`, `fleet/callers.py`, `fleet/daemon.py:264`, `serve/guarded.py` | `tests/test_onboard_trusted.py::pinned_keys_are_the_active_members_keys`, `::a_removed_member_stops_counting`; `tests/test_onboard_devices.py` deleted | about 900 out, 200 in |
| 6 | **Documents.** Rewrite `phone-approval.md`, `design-phone-free-pools.md`, `android/README.md`; add `person` and `access` to the glossary; delete `guest.md` links | `docs/` | `tests/test_glossary.py`; a link check | about 700 out, 300 in |

Slice 1 lands before 2, because guest deletion leaves a friend as a member and members see no board until given access. Slice 3 lands before 4, because the app's approvals call the new peer ops. Slices 1 and 5 touch none of the same files and run in parallel with 3. Total about 9,970 lines out, 2,930 in.

## 7. Attack surface

| Deleted | Protection it gave | What replaces it |
|---|---|---|
| Phone endpoint on 7449 | a separate listener, bearer token, one-time code spent once, ten wrong codes per address | one listener, TLS 1.3 with pinned member certificates, SPAKE2 join with three tries per window (`join_code.rs`); one fewer open port |
| Phone token | reads approvals; useless alone | member certificate; the same data is read only by a member that holds an admin key |
| Pinned endpoint certificate in the QR | the QR could not be swapped for another computer's | SPAKE2 binds both certificate fingerprints; a swapped QR carries a code another computer does not know |
| Check words of the phone key shown on both screens | a person compared the key before approving | the join shows the check words of the joiner's certificate on the member, as any join does |
| Phone approval of a further phone (`PHONE_ADD`) | a key already held approved each new key | `add_device` needs a member to open the window; a key becomes an admin key only by `admin_add` signed by the existing admins and by the new key's acceptance, held as the charter says |
| `gov/phone_verify` checkpoint, binding, clock | a phone refused a chain that rolled back or a clock set back | the member's own pool fold; the request check and renderer are kept, so a key signs only an act its holder's copy of the chain shows |
| Guest list and pinned guest certificate | a stranger got model calls only, and nothing on disk | the friend is a member: it does not get a stranger's reduced reach, it gets a member's, and projects only by access (section 5); the host's protection is access and one-action removal. Not covered: a friend's model call is served like any member's, with no private server |
| `device_trust.json` | a member's entries counted only if this device said so | the writer's person has access to the board; the default is no board, which is stricter than the default of "every board" for a code member today |
| `devices.json` HMAC secrets | per-device secret for file requests | the member certificate, already checked by `identify` |
| `sharing.json` | per device, per board choice | the access list; it ends a gap (a code member got every board) |
| `members.json`, `trust.json` pinned keys | which keys signed accepted file lists | active member keys; removal ends them |

What stays: network listeners, authentication, pool membership and unattended agents reading outside content keep every protection they have. A member invited by join code or founding uses the pool's features with no approval step; a stranger admitted by `open` still gets nothing, because `open` does not vouch and access is a person's act. A protection of this document is decided automatically and audited with who asked; no tap overrides it.

Not covered: a removed member keeps what its disk held; a phone with no hardware attestation counts as `computer`, as today; an admin key held in software on a phone without StrongBox is as strong as the platform's Keystore.

## 8. Open questions

1. **Phone client code.** The design shares Rust through JNI (2.1). It adds `cargo-ndk` to `android/build.py` (fetched and pinned like the SDK) and a split of `poolhouse-node` into a library; a Kotlin port needs SPAKE2, the peer framing and the governance fold written a second time. Default: JNI.
2. **Device certificate algorithm on Android.** The node's certificate is Ed25519 only (`cert.rs:11`, `tls.rs:69`). Android Keystore has no Ed25519 on Android 12, which the app supports. Default: the key is software in a file wrapped by a Keystore key (as the push key is today), so `tls.rs` is unchanged; the alternative is raising the minimum to Android 13 for a hardware key.
3. **Person at join.** `person` is chosen by the member that makes the join code. A member that says "for me" makes the joiner part of its person. That assigns devices to people on the word of the member that made the code. Default: accept, since that member could equally have added the device as its own.
4. **Live chat latency.** The app's conversations stream today (`PhoneApi.stream`). Peer ops are request and reply. Default: the app long-polls `pull` over `attach`; a push op is added only if that measures too slow.
5. **Manifest signer.** `trusted.py` keys come from the roster in this design, which makes member keys the manifest signers. `onboard/signing.py` signs with its own `signing.json`. Default: signing goes through the node with the device key, `signing.py` is deleted, and the member key is the signer. This touches the release path and is its own commit inside slice 5.
