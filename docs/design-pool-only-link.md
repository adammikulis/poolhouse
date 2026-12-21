# Pool membership is the only link

Design only; nothing here is built. Words follow [glossary.md](glossary.md). `person` and `access` join the glossary in slice 6.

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
| Per-device HMAC trust file | `fleet/onboard/devices.py` (117). `Devices.add_accepter` has no caller outside tests (`tests/test_onboard_devices.py`, `test_onboard_tailnet.py`, `test_onboard_sharing.py`); production reads are `fleet/daemon.py:264`, `fleet/callers.py:66-73`, `onboard/transfer.py:~105-130`, and the address resolution of `onboard/cli.py:138` (`resolve`) and `onboard/ssh_cli.py:56` (`ssh_address`) | deleted; `resolve` and `ssh_address` read member addresses from the roster. The file is empty in every real install, so it is a copy of nothing; a member is identified by its certificate (`callers.py:32-46`), and `Access.mine` becomes "the member is a device of this person" |
| Pinned signing keys | `fleet/onboard/trusted.py:47-67` reads `members.json` (no writer), `trust.json` (written by `onboard/cli.py:154,168`) and `signing.json`; used by `serve/guarded.py:14,138` | becomes a view: the keys of the owner's person and the admin keys the charter lists; any member may serve bytes, none but those sign what is true about them; removal ends a key |
| Bootstrap offer with its own pin, key and `device_secret` | `onboard/bootstrap.py` (248), `onboard/cli.py:125-178`, `onboard/transfer.py` `mac_gate`, `callers.py:72-73` | `device_secret` and the offer's pin go; program bytes between members are served on member certificate and verified under the signer set |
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

The node's own phone endpoint serves `hello`, `add`, `decide`, `status`, `list`, `get`, `block_lift*`, `phones`, `push`, `remove` and `offer` (`phone/http.rs:134-172`); that path works and is used by `phone_check.py` and the Python harness, and slices 3 and 4 replace it. The node serves none of the REST operations the app calls (`me`, `devices`, `jobs`, `sessions`, `inbox`, `link`): the app has run only against `SampleComputer`, so deleting its client removes no working path of the app.

### 1.5 Documents

`docs/phone-approval.md` (595; its first section already says no command reaches the node's phone side), `docs/design-phone-free-pools.md` (544), `docs/guest.md`, `app/android/README.md` "Linking", `docs/node.md` phone sections. Rewritten or deleted in slice 6.

## 2. Target

### 2.1 How a phone joins

Only a member that can admit issues a join code: one holding an admin key, a live admission signer, or the window the person's yes opened at that computer's own prompt (`can_admit`, `gov/ops.rs:327-340`). A phone or a friend's computer, holding none of these, issues none; a person with only a phone adds a computer first.

The issuing computer shows a QR whose text is `poolhouse://join?v=2&pool=<pool id>&name=<pool name>&pass=<passphrase>&at=<address>&at=<address>`:

- `pass` is a random 128-bit passphrase (the 6 to 200 character path of `add_device`, `net.rs:500`), never the six-digit code. A typed code stays six digits for a person who types; a QR does not need to be short.
- `pool` is the pool id. It is not secret. `at` names addresses of the issuer on the person's own networks; whoever sees the QR sees them, and the QR is shown for at most ten minutes.
- No pin, token, offer or certificate hash. The exchange binds both certificates (`join_code.rs:1-9`), so a machine in the middle fails it.

The phone scans (`ScanScreen.kt`), then for each address until one answers:

1. opens TLS 1.3 to the member's peer listener with its own device certificate and checks that `hello` reports the QR's pool id;
2. runs `join_exchange` and `join_confirm` (`peer.rs:222`, `net.rs:455-491`);
3. folds the pool with `acts`, `members` and `boards` (`gov/wire.rs`), and checks the sealed record's pool id and name against the QR before anything is stored or sent.

**What binds the admit to the joiner.** The window admits one certificate: the first that proves `pass`; the session is kept for that fingerprint only (`net.rs:471`). The admit is held until the issuing person confirms on the issuing device the joiner's check words (of its certificate) and its class (`computer` or `phone`), and, for a device of the person's own, "for me". The joiner's name is shown quoted and is never used as an identity. A leaked QR therefore admits a device only if the person confirms it, and the confirmation names that device. Where the joiner's certificate is known first (the new device shows its check words or fingerprint, the person types them in), the issuer signs the admit for that fingerprint before the window opens, by the existing `presigned` path (`net.rs:497`, `peer.rs` comment at the join ops), and the window admits nothing else.

**A QR over the real QR.** A sticker makes a phone scan a QR for another pool. The app shows "Join pool NAME" with the check words of the pool id before it sends anything, and the person confirms. After the join the phone has no model on offer (2.5) and registers no push endpoint (2.4) until the person turns each on for this pool. What the sticker gets is a phone that holds no project and offers nothing; it does not get the person's pool.

**Keys on the phone.** Two Keystore keys, both created at install and never exported:

| Key | Use | Prompt |
|---|---|---|
| Device key (Ed25519, in a Keystore-wrapped file where the platform has no Ed25519 key) | the device certificate and the board-origin signatures, as every member | none; the wrapping key is usable after the first unlock since boot and unusable before it |
| Approval key (P-256, hardware, StrongBox where present) | signs approvals, access rows and, when listed, admin acts | fingerprint or device credential for each use |

**Client code.** The join exchange, certificate, peer framing and pool fold are the node's own (`join_code.rs`, `cert.rs`, `tls.rs`, `peer.rs` client half, `gov/`). The `poolhouse-node` library is split so a `poolhouse-peer` crate holds them and builds for `arm64-v8a`, called through a JNI layer (about 250 lines of Kotlin and Rust glue). A second Kotlin implementation of SPAKE2, framing and the governance fold is the parallel system this design avoids (open question 1).

### 2.2 Persons, and what limits a phone

There is one member row (`membership.rs:133`) and one trust list: the pool's.

**A person is a random id.** The admit body (`gov/body.rs:24`) gains `person` (a random 128-bit id), `new` (whether the admit mints it), `class` (`computer` or `phone`) and `key` (the person's approval key, public half). The fold applies these rules and no others:

- `new: true`: the id must not exist; any admit signer may mint one. The founding device's person is minted by the founding act; `owner_claim_draft` (`gov/owner_claim.rs:35`) takes that id from the charter and no longer takes a free `person` argument.
- `new: false`: the id must exist, and the admit is valid only when signed by an admin key whose `person` equals it, or by an active device of that person. An admission signer (`gov/ops.rs:416`) or a window holder may mint new persons or add devices to its own person, never to another.
- `AdminKey.person` (`gov/keys.rs:248`) and the admit `person` are one id space; the `unit: person` threshold (`gov/charter.rs:116`) counts it; a key may be listed only for an active member whose person equals the key's.
- A name is a label, shown quoted next to the check words of the id, and decides nothing.

A person is the set of active member devices that carry one id. A pool is founded with persons, so the live pool is founded again before slice 1 merges (section 6).

A member with less capacity is expressed by what it does, never by what it is trusted with:

- **Facts, not roles.** A device announces its capacity (`hello`, `facts.rs`: memory, accelerator, free slots). The broker places work by those facts.
- **Class.** `class` is a limit on the device itself: access rows may exclude a class (5.2), so a person's phone sees only the projects the person marks for phones. A computer cannot gain by calling itself a phone.
- **Boards by interest.** A member holds the pool board and pulls a project's board only when the device opens it (`boards`, `vector`, `pull` work per board, `peer.rs:227-229`).
- **Reachability by `attach`.** A phone is not dialed. It opens the connection and sends `attach` (`peer.rs:244-249`, `Net::register_reverse`), and members send it requests over that connection.
- **Limits are limits.** `limits.rs` and the listener caps apply to every member alike. Model serving is pool-wide and carries no per-person quota; a friend uses the owner's accelerator within the same caps as any member.

### 2.3 Approvals and admin keys

An admin key is held by a member device and listed in the charter: `AdminKey` gains `device`, the fingerprint of the active member that holds it, and `acceptance_message` includes it (`"v": 4`; a fresh pool lists no key without a `device`, so nothing is converted). A computer's key (`keystore-prompt`) and a phone's key (`phone-keystore`) are the same kind of row. A device is never an admin; the key it holds is.

`Authority` (`grants/authority.rs:1-30`) stops requiring that this device enrolled the key (`UNKNOWN_KEY`): a decision counts when the charter in force lists the key, its `device` is an active member, and the decision arrived on a connection authenticated by that member's certificate. `persons.json` keeps only this device's own keys.

Rules that follow:

- **A friend never holds an admin key by default.** `admin_add` names a person; for a person other than the founding person the approval text says how many persons the pool then counts and what that does to the thresholds (`sensitive: 0` means two once two persons hold keys, `gov/charter.rs:116,137`), so a friend admin able to stall the owner's sensitive acts is the owner's explicit choice.
- **A phone is never the only counting admin key.** `admin_add` of a `phone-keystore` key is refused when it would leave the charter with no counting key held on a computer, so removing a lost phone never needs the phone.
- **Attestation.** Without `phone/attest.rs`, a key's claim is self-asserted at `admin_add`; the existing admins' approval of that act is the only check, and a phone key counts as `computer`, as today.

Every use of the phone side today, and where it goes:

| Use today | Target |
|---|---|
| Approval list `approvals`/`get` over the bearer token (`phone/http.rs:71-136`) | peer op `approval_get`, members holding a listed admin key only; filtered by project access: a request made on a board is shown to a key holder whose person has `read` on it, a request on the pool board to every key holder |
| `decide` with a signature over the challenge (`approvals/decide.rs`, `challenge.rs`) | peer op `approval_decide`; challenge, plain-words text and one-time nonce unchanged; the check adds "the caller's certificate is the key's `device`" |
| Second signature for a phone listed at add (`admit.rs`) | deleted; a key is listed by `admin_add` signed by the existing admins and the new key's acceptance, as for any key |
| Phone verifies the chain before signing (`gov/phone_verify`) | the member's own pool copy; the request check and renderer run before any admin act is signed, on a computer or a phone |
| `phone_add`, `phone_remove` approvals | gone: `add_device` and `member_remove` with their existing approvals |
| `block_lift`, `blocks` (`approvals/answered.rs`) | unchanged; keyed by the deciding key |
| `owner_claim` | unchanged apart from taking the person id from the charter |
| Announcements to phones (`phone/mod.rs:166-184`) | `notify::announce`, to the members that registered an endpoint (2.4) |

An approval stays a person's act, never a pool-feature gate: a join-code member uses the pool's features with no approval step (AGENTS.md); the approvals above are the ones that exist today for admin acts and chosen actions.

### 2.4 Push

A phone registers `{endpoint, p256dh, auth}` with a member through the peer op `push_register`, after the person turns notifications on for the pool. It is kept in that node's local facts under the phone's member fingerprint, never on a board. The node seals each notification to the registered key (`push.rs`, unchanged) and sends only to members holding an admin key that the pool lists. The push service sees ciphertext and an opaque id. A phone that never registered, or is off, reads the same list on `attach` when the app opens.

### 2.5 The phone lends its model

The phone offers its model as any member does (`offer`, `service_binding`, `services.rs`), over its `attach` connection, once the person turns the switch on for the pool (off by default). The long-poll `model/next` protocol in `PoolProtocol.kt` and `PoolWorker.kt` (417 lines) is replaced by the member service call.

## 3. A friend is a full member

A friend's computer joins with a passphrase from a computer of the owner's, and the owner confirms its check words once. It is a member like any other: its certificate is in the roster, its board logs verify, it can serve models and take jobs it is given. It is a new person (`new: true`) of class `computer`. It holds no admin key, no shard right and no project: it sees the pool board and nothing else until a project is shared with it (section 5). It is removed with `member_remove`, one action, and the removal cuts its logs (`roster.log_cuts`).

`guest/` gave model calls only, through a private server that kept nothing on disk and a listener that answered nothing else. A member's model call is an ordinary pool call served through the broker, and the private server is deleted with the listener. That is the cost of "full member"; the host's protection is that the member has no access to any project it was not given, can run nothing on the owner's machines without `run` on a project (5.2), and is removed in one action.

## 4. What moves from where

| Today | Target |
|---|---|
| phone token, push key, key fingerprint in `Phone` | member certificate, `push_register`, `AdminKey.device` |
| guest certificate pin list (`guest/store.py`) | roster |
| `device_trust.json`, `devices.json`, `members.json`, `trust.json`, `phones.json`, `sharing.json` | roster and the access list |
| one QR with `pin` and `secret` | one QR with a long passphrase, the pool id and addresses |

## 5. Scoped access

Membership links devices; it does not open projects. A member sees project or job data (board entries, jobs, runs, logs, notes, files, messages) only for projects its person has access to.

### 5.1 Today

Scoping exists in one place and is the wrong shape.

- `sharing.rs:81`: `Node::shares(board, member)` answers every `boards`, `vector`, `pull`, `push` (`peer.rs:227-229`, `hosted` at `peer.rs:148`) and `netsync.rs:45`. A member that joined by a join code is shared **every** board unless this device says otherwise; only a member that joined `open` is shared none (`sharing.rs:5-7,82-85`). The choices are per serving device, in `sharing.json`, never replicated.
- `board_share` (`grants/spec.rs:12`, `sharing.rs:105-123`) changes one choice on one device, needs the person's own session (`person_only`) and is a sensitive approval class (`approvals/content.rs:25`). A project held on three devices needs three edits.
- Test shards: `shard::consent` is `on` by default and is vouched both ways (`shard/consent.rs:95`, `membership.rs:260`); `shard_start` runs `tests/NAME.py` of the sender's tree (`shard/host.rs:300,535`). The fence is macOS-only: elsewhere the test runs as the device user with a cleaned environment (`fleet/shard_box.py:1-3,66-68`; `shard/runtime.rs:93` returns Ok off macOS). A friend who joined by code could run Python on the owner's Windows PC. The shard request has a closed field list with no project (`shard/spec.rs` `FIELDS`), so a receiver has nothing to check.
- The Python daemon scopes a member's own submissions by submitter: its jobs, files and fetches are visible to it alone (`fleet/api.py:251-258,360,434,448,778`, `member_view.py`). It is scoped to the member, not to a project; a member's job runs in a box and reads no project data. `member_view.SHARED` is readable by every member.
- Roles and grants (`grants/spec.rs`) name sessions, classes and accounts, never members. The activity log is per user and local; the local API is the owner's socket. The pool board carries audit rows (`poolops.rs:62`) that name boards and devices.
- Model serving is pool-wide by design and stays so.

### 5.2 Target: one access list per project, on the project's board

**Levels.** A person holds on a project one of `read` (receive the board), `write` (also post notes, messages and files), `run` (also have jobs counted and executed, and send and receive shards) or `manage` (also change the list). A row may exclude a device class; a phone is excluded unless the row says otherwise.

**The list.** A fold of signed `access` rows on the project's board. A row names a person, a level or a revocation, `extends` (the hash of the list head the signer saw) and the signer's person. It is signed with the signer's approval key (the key in the admit body, or the admin key the charter lists for that person), never the device key. A row is valid only if its signer's person held `manage` in the head it extends. Concurrent rows (two extending one head) resolve by lowering first: a revocation or downgrade beats a grant, and a row signed by a person revoked in the same or an earlier row is dropped whatever its clock. Rows are per-origin signed logs, so a member cannot forge another's row; the fold does not use the HLC to order rows.

**The root.** A project's genesis row names the creator person and is signed with that person's key. The pool board records `H(pool id, board id)` with the genesis hash, first record wins, and carries no project name. A list is valid only if its genesis equals the pool board's record for that hash; a same-named board with another genesis is not served or pulled and shows as taken. The creator keeps `manage` and no other person can revoke it; the owner's admin key can always reset a list with an `access_reset` row. A project's list is read from the board's own log, so each device that holds the board derives the same list.

**Enforcement** is the existing `shares` check with a new source: `Node::shares(board, member)` is true when the member's person holds at least `read` on the board and the member's class is not excluded. `sharing.json` and `board_share` are deleted. `shares` keeps its callers (`peer.rs`, `netsync.rs`) and gains these:

- a serving device checks its list against the pool board's latest recorded head for the project, and refuses to serve a project whose list it cannot show current;
- the shard receiver, which checks `run` of the sender's person on the request's project; the shard spec gains `project`, a friend has no shard right by default, and a device without a fence on its platform refuses every shard (the Windows fence is built in the same slice or Windows refuses);
- a `job` entry counts and runs only when its writer's person holds `run`; `read` and `write` entries are kept and never count as jobs or grants; `device_trust::writers` goes (1.2);
- `file_get` for another member is a new peer op, authorized by `read` on the board that names the blob.

A person's access applies to every device of that person within its class exclusions, so a laptop and a desktop see the same projects with one row.

What "part of a project" means:

| Thing | Rule |
|---|---|
| Messages, notes, entries of any kind, `job` rows (jobs and their runs), leases mirrored to the board | on the project's board; a member receives them only with `read` |
| Job logs and outputs | in the job chain of the same board (`docs/design-job-log.md`), so the same rule; bytes of a log stay on the device that ran it and are fetched only by a member with `read` |
| Files (`files.rs`) | a message on the board names the blob; the peer op `file_get` answers only a member with `read` |
| Source tree and shards | sent and accepted only with `run` |
| Approvals | an approval of a board's action is shown only to key holders with `read` on it |
| A member's own submitted jobs on another device (`member_view`, `member_box`) | unchanged: scoped to the submitter; the daemon refuses a submission that names a project the submitter's person has no `run` on (the daemon learns the person from the service binding, `fleet/service_pool.py`, which gains `person`) |
| The owner's `shared` folder (`member_view.SHARED`) | pool-wide and named so in the app: what the owner puts there every member reads |
| Owner-licensed files (`Access.mine`) | go to devices of the person that accepted the licence |
| Model serving, capacity, the pool board (roster, acts, project hashes) | pool-wide; every member |

### 5.3 Give and revoke

One action each way, from the app and the CLI:

```
poolhouse project share  PROJECT PERSON [--level read|write|run|manage] [--phone]   # give access
poolhouse project unshare PROJECT PERSON                                            # revoke
```

Both are grant actions (`project_share`, `project_unshare`) behind `person_only` and the sensitive approval class, as `board_share` is: the person's own session runs them, under the same `ticket` flow, and the row is signed with the person's approval key. An agent session that asks gets the existing refusal ("Only the person's own session does this, because it changes which people receive a project; an agent asks the person to run it in a terminal of their own."), audited with who asked. The app has the same two actions on a project's screen, listing each person by its quoted label and the check words of its id.

**Revoke in progress.** An unshare row, once folded on a device, does these there, each with a test:

- closes the person's open peer connections on that board and answers none of its next requests (the connection drop `drop_removed`, `net.rs:695`, is extended to access changes);
- stops shards of that person for that project (`shard_stop`) and releases leases its devices hold on the board;
- closes streams the daemon serves that person for the project, which re-check at each block;
- leaves jobs the person started as rows; a run in progress on another device continues unless a `manage` person stops it (`job stop`).

A device that has not yet folded the unshare is bounded by the pool-board head: it refuses to serve a project whose recorded head it has not reached, and fetches the rows first. Copies the person's devices already hold stay on those devices; revocation ends new data and cannot unsend a disk. A member that must lose its data is removed (`member_remove`, which cuts its logs), and a member removed loses all access at once.

**A friend.** A friend's computer joins and shows in the member list with no project. The owner runs `project share PROJECT FRIEND --level run`. The friend's computer starts pulling that board and runs the jobs and shards posted there; `project unshare` ends it. Joining does not let a person in; access does.

### 5.4 One mechanism

Access is one list per board, read by one function (`shares`). The list replaces `sharing.json`, `board_share`, `device_trust.json`, the shard target list and the default of "every board" for a code member. It is not a second mechanism beside grants: grants say what a session may do, access says which person's devices receive a board and may run on it.

## 6. Slices, in landing order

Test ids are the new or changed test; each fails on the base before the change.

| # | Slice | Files | Fails first | Lines out / in |
|---|---|---|---|---|
| 1 | **Persons and project access.** Admit gains `person`, `new`, `class`, `key`; the fold rules of 2.2; `access` rows, genesis and head record on the pool board; `shares` reads the list; default is no board for a member; `project share/unshare` behind `person_only`; shard `project` field, receive-side check and fence refusal; peer op `file_get`; daemon binding gains `person`; cut paths on unshare; `device_trust` goes | `gov/body.rs`, `gov/roster.rs`, `gov/ops.rs`, `gov/keys.rs`, `gov/owner_claim.rs`, `sharing.rs`, `device_trust.rs`, `peer.rs`, `net.rs`, `netsync.rs`, `shard/{spec,consent,host,runtime}.rs`, `files.rs`, `landing.rs`, `grants/{spec,book}.rs`, `jobs/fold.rs`, `approvals/content.rs`, a new `access.rs`, `src/poolhouse/fleet/{service_pool,callers,api,member_view}.py`, `src/poolhouse/workspace/` project command | `tests/access.rs::a_member_joined_by_code_sees_no_board`, `::give_then_revoke_stops_the_next_pull`, `::a_revoke_beats_a_concurrent_grant_and_a_revoked_signers_later_row`, `::a_second_board_of_the_same_name_with_another_genesis_is_not_served`, `::a_stale_device_refuses_a_project_it_cannot_show_current`, `::unshare_stops_a_running_shard_and_releases_its_lease`, `::a_shard_is_refused_without_run_on_its_project`, `::a_shard_is_refused_on_a_platform_with_no_fence`, `::an_agent_session_cannot_share_a_project`; `tests/persons.rs::an_admit_naming_an_existing_person_needs_that_persons_signer`, `::an_admission_signer_mints_only_new_persons`, `::a_name_never_decides_a_person`; `tests/test_member_scope.py::the_daemon_refuses_a_submission_for_a_project_without_run`; `device_trust.rs` tests removed | about 520 out, 900 in |
| 2 | **Guest deletion.** Delete `guest/`, `docs/guest.md`, its tests, the `harnessing.py` check | `src/poolhouse/guest/`, `harnessing.py`, `tests/test_guest*.py`, `docs/guest.md`, `serve/private.py` if unused | `tests/test_pool_member_serves.py::a_member_with_no_project_access_gets_model_calls_only` (a full member reaches models and no board, and no shard); an import test that `poolhouse.guest` is gone | about 2,100 out, 60 in |
| 3 | **Node phone side out; member approvers in.** Delete `phone/` but `push`; `AdminKey.device`, `"v": 4`; `Authority` reads the charter; the rules of 2.3; peer ops `approval_get`, `approval_decide`, `push_register`; move `words`; trim `phone_verify` | `phone/`, `approvals/*`, `gov/keys.rs`, `gov/charter.rs`, `grants/authority.rs`, `grants/person.rs`, `peer.rs`, `node.rs`, `main.rs`, `api.rs`, `gov/phone_verify/`, tests `phone_*.rs`, `kit/phone.rs`, `grants_authority_phones.rs`, `tests/test_phone_*.py` | `tests/approvals.rs::a_member_device_key_decides_over_the_peer_link`, `::a_decision_from_another_members_certificate_is_refused`, `::a_key_listed_for_a_removed_member_decides_nothing`, `::approval_get_hides_a_request_on_a_board_the_holder_cannot_read`, `::a_phone_key_is_refused_as_the_only_counting_key`, `::a_friends_admin_key_approval_text_names_the_threshold`; the existing endpoint and enrolment tests are deleted | about 3,350 out, 550 in |
| 4 | **Android join client and QR.** `poolhouse-peer` crate and JNI; join with the confirmation of 2.1, member client, `attach`, `push_register`, approval screens; remove REST client | `app/poolhouse-node/` (crate split), `app/android/core`, `app/android/app`, `app/android/llm/pool`, `phone_check.py` | `app/android/core/src/test/.../JoinTest` (join against a real node in a test process; refuses a QR whose pool id differs from the node's; admits nothing before the issuer confirms), `ApprovalTest` (decision verified by a node), `tests/test_android_phone_check.py` rewritten to the join QR | about 2,400 out, 1,500 in |
| 5 | **Onboard trust files become views.** Delete `devices.py`, the `members.json`/`trust.json` reads, `device_secret`, `mac_gate`'s device branch; `resolve` and `ssh_address` read member addresses from the roster; `pinned_keys` reads the signer set of 7 | `fleet/onboard/{devices,trusted,transfer,bootstrap,cli,ssh_cli}.py`, `fleet/callers.py`, `fleet/daemon.py:264`, `serve/guarded.py` | `tests/test_onboard_trusted.py::pinned_keys_are_the_owners_person_and_listed_admin_keys`, `::a_member_key_outside_that_set_signs_nothing`, `::a_removed_device_stops_counting`; `tests/test_onboard_cli.py::fetch_resolves_a_member_address_from_the_roster`; `tests/test_onboard_devices.py` deleted | about 900 out, 250 in |
| 6 | **Documents.** Rewrite `phone-approval.md`, `design-phone-free-pools.md`, `android/README.md`; add `person` and `access` to the glossary; delete `guest.md` links | `docs/` | `tests/test_glossary.py`; a link check | about 700 out, 300 in |

Order and why:

- Slice 1 lands before 2: guest deletion leaves a friend as a member, and members must see no board and run no shard until given access.
- Slice 1 changes the admit, charter and fold formats, so the owner's pool is founded again with persons, the PC joins `for=me`, and slice 1 is not merged before that is done; there is no conversion of an existing pool.
- Slice 3 lands before 4. The app has no approval screens today and the node's phone endpoint has no caller, so nothing that approves is lost between them; before slice 3 merges, a check of the live charters confirms that no pool's only counting admin key is a `phone-keystore` key.
- Slices 5 and 3 touch none of the same files and run in parallel with each other once 1 is merged.

Total about 9,970 lines out, 3,560 in.

## 7. Attack surface

| Deleted | Protection it gave | What replaces it |
|---|---|---|
| Phone endpoint on 7449 | a separate listener, bearer token, one-time code spent once, ten wrong codes per address | one listener, TLS 1.3 with pinned member certificates, SPAKE2 join with three tries per window (`join_code.rs`); one fewer open port |
| Phone token | reads approvals; useless alone | member certificate; the same data is read only by a member that holds an admin key and has `read` on the request's board |
| Pinned endpoint certificate in the QR | the QR could not be swapped for another computer's | a 128-bit passphrase that a swapped QR does not carry for the real computer; the pool id and name checked and confirmed by the person; nothing offered or registered until the person turns it on |
| One-time code spent once, on the phone side only | a leaked code added one phone | a leaked passphrase admits a device only after the issuing person confirms its check words; one use; ten minutes |
| Check words of the phone key shown on both screens | a person compared the key before approving | the issuing device shows the joiner's check words and class and asks once |
| Phone approval of a further phone (`PHONE_ADD`) | a key already held approved each new key | `add_device` needs an admin key, a live admission signer or the person's yes window on the issuing computer (`can_admit`); a key becomes an admin key only by `admin_add` signed by the existing admins and the new key's acceptance |
| `gov/phone_verify` checkpoint, binding, clock | a phone refused a chain that rolled back or a clock set back | the member's own pool fold; the request check and renderer are kept, so a key signs only an act its holder's copy of the chain shows |
| Guest list and pinned guest certificate | a stranger got model calls only, and nothing on disk | the friend is a member: no project without access, no shard without `run`, no admin key, one-action removal. Not covered: a friend's model call is served like any member's, with no private server |
| `device_trust.json` | a member's entries counted only if this device said so | a `job` entry counts when its writer's person holds `run`; the default is no board, stricter than the default of "every board" for a code member today |
| Local fence for shards on macOS only, receive on by default | a shard ran in a fence on the one platform that had one | the receiver checks `run` of the sender's person on the project, and refuses where no fence exists |
| `devices.json` HMAC secrets | per-device secret for file requests | the member certificate, already checked by `identify`; the file holds no row in any install |
| `sharing.json` | per device, per board choice | the access list; it ends a gap (a code member got every board) |
| `members.json`, `trust.json` pinned keys | which keys signed accepted file lists | the owner's person and listed admin keys sign; every member may serve bytes and none but those sign what is true about them |

What stays: network listeners, authentication, pool membership and unattended agents reading outside content keep every protection they have, and giving access is the person's own act (`person_only`), so an agent that read hostile content cannot share a project. A member invited by join code or founding uses the pool's features with no approval step; a stranger admitted by `open` still gets nothing, because `open` does not vouch and access is a person's act. A protection of this document is decided automatically and audited with who asked; no tap overrides it.

Not covered: a removed member keeps what its disk held; a phone with no hardware attestation counts as `computer`, as today, and a listed key's claim is checked only by the admins' approval; an admin key held in software on a phone without StrongBox is as strong as the platform's Keystore; a device key stolen from an unlocked phone is a device of the person within the classes its rows allow; a QR seen by a camera shows the issuer's addresses; a sticker QR can make a phone join another pool, which then holds no project and has no model or push from the phone.

## 8. Open questions

1. **Phone client code.** The design shares Rust through JNI (2.1). It adds `cargo-ndk` to `android/build.py` (fetched and pinned like the SDK) and a split of `poolhouse-node` into a library; a Kotlin port needs SPAKE2, the peer framing and the governance fold written a second time. Default: JNI.
2. **Device certificate algorithm on Android.** The node's certificate is Ed25519 only (`cert.rs:11`, `tls.rs:69`). Android Keystore has no Ed25519 on Android 12, which the app supports. Default: the key is software in a file wrapped by a Keystore key (as the push key is today), so `tls.rs` is unchanged; the alternative is raising the minimum to Android 13 for a hardware key.
3. **A person with only a phone.** A phone cannot issue a join code (it holds no admin signer, window or node key), so such a person cannot add a device until a computer is a member. Default: accept; the first computer is the person's first device.
4. **Live chat latency.** The app's conversations stream today (`PhoneApi.stream`). Peer ops are request and reply. Default: the app long-polls `pull` over `attach`; a push op is added only if that measures too slow.
5. **Manifest signer.** The signer set of slice 5 is the owner's person and listed admin keys. `onboard/signing.py` signs with its own `signing.json`; whether the device key signs through the node instead, and `signing.py` goes, is decided in slice 5 once the set is in place. Default: `signing.json` stays until then.
