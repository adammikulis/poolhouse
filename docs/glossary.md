# Glossary

The words Poolhouse uses, and the words it does not. This file is the single source of truth: code, commands,
interface text, error messages, documents and the public API use these words, and `tests/test_glossary.py`
fails when a banned word appears where a person or an agent reads it. The only places a banned word may stay
are listed, each with its reason, in `contracts/glossary-allowlist.toml`; `scripts/nomenclature.py` rewrites a
tree to this vocabulary and `scripts/nomenclature.py --dry-run` lists what it would change by category.

Poolhouse pools devices. Devices join a pool, the pool's compute is pooled, and each project has one board.

## The words

| Word | Means |
|---|---|
| **pool** | The set of devices that work together. A device alone is a pool of one, and a device may belong to several pools. There is no other kind of pool: no home, dev or prod pool, and no "cluster" or "fleet" for it. |
| **device** | A machine running the node. |
| **member** | A device in the pool. Every member is a device; a device is a member of the pool it joined. |
| **node** | The daemon that runs on a device (the `poolhouse-node` program). The node is software; it is never the machine. Say device for the machine. |
| **join** | What a device does to enter a pool. Its person asks for it; no device joins by itself. The pool's join policy decides how: `open` takes a device on the same network without a code, chosen by its fingerprint words; `secure` needs a short join code. |
| **join code** | The short code a person reads from a member to a new device to approve a join under `secure`. It is checked by a password-authenticated exchange (SPAKE2). |
| **add a device** | What a person does to bring a device into a `secure` pool: ask a member for a join code and give it to the new device. |
| **remove** | Take a member out of the pool. A removed device is refused at its next request. `revoke` stays only as a verb on keys, tokens and grants (a key is revoked), and `revoked` stays as the recorded state of a removed member; `left` is the recorded state of a member that left by its own act. |
| **board** | One per project: the replicated, signed entries each member that holds the board and is shared it keeps a copy of. |
| **entry** | One signed record on a board. A device keeps its own entries in its log and a verbatim copy of every other member's. |
| **log** | A device's signed, append-only run of entries. |
| **session**, **agent** | A running coding agent. A session or an agent **registers** its identity on a board; register is used for that and nothing else. A main session registers from any process and the node keeps its name: it moves to the process that registers it when the one it had has ended, a live sibling gets a token of its own, and a session the node retired comes back under its name. A client whose token the node does not know registers again by itself; nobody is asked to run a command, tap a phone or start a new session. |
| **project** | A repository's work, with its own board. |
| **job** | One unit of work Poolhouse runs and keeps a record of, told apart from every other job only by its **kind**. A job has a place to run (a device), a log, a **check** and its **runs**, and may be posted to a board, where it has a requester and a claimant (`jobs.submit`, `claim`, `heartbeat`, `checkpoint`, `finish`); there is one record, one store (`~/.poolhouse/jobs`), one runner and one command (`poolhouse job`). Kinds are not nouns of their own: say "a job of kind `test`", never "a test job". *Target vocabulary: the code still uses the old names (test job, scheduled job, the board's tasks) until the rename steps J1 to J10 of docs/design-job-rename.md land.* |
| **run** | One execution of a job. A run ends with an outcome: `done`, `failed` or `stopped`. A retry, a review round and a resume are each a new run of the same job; a job is not "retried", it has more runs. *Code today: a job's states `cancelled`, `cancelling`, `interrupted` and `missed` and a separate record per retry; the outcomes land in J1 and J9. `missed` (a scheduled start that did not happen) is not an outcome but a run's reason, with outcome `failed`.* |
| **kind** | The one field that tells jobs apart. The kinds are `command`, `bench`, `ingest`, `train`, `agent`, `test`, `setup`, `check`, `sequence` and `studio`. A schedule, a device or a model is a property of a job, never a kind. *Target list. Code today: a record type of its own for each of them, until J4 to J8 land.* |
| **step** | One part of a job of kind `sequence`, or one execution of a node in a job of kind `studio`. A step has the same outcomes as a run (`done`, `failed`, `stopped`) and is not a job. *Code today: a setup's stages, a sequence's commands and a Studio run's node executions are steps of a run (J7, J8).* |
| **process group** | What the node stops as one unit: a job's runner starts the work in one process group (on Windows, the process tree the runner owns) and stopping a run stops that group and nothing outside it. Say process group; the Windows API's own name for it is used only where the code calls that API (the caps on a test farm executor, the launcher's confinement). The one runner is `poolhouse.jobs.launch` (start) and `stop_group` (stop); the fleet daemon, the test farm and `scripts/detach` start their work through it. |
| **build threads** | How many threads a compile uses in parallel. Never "jobs" and never `-j` in prose: a compile is one job and its parallelism is its build threads. *Code today: `llamacpp_compile` and the Strata preparation name the compile's parallelism "jobs"; it changes in J4.* |
| **check** | Of a job: what must hold for a run to be `done`: a command that exits 0, a file that exists, a test that passes. A run that ends without it holding is `failed`. A job of kind `check` is a job whose whole work is a check. *Code today: each kind keeps its own success test; one check lands in J1 (`check words`, below, is another thing).* |
| **lead**, **helper** | A lead is a main session; a helper is a session started under one (a subagent, an agent a launcher started). Both are agents the node places by the process tree a command runs in, and both may launch coding agents and jobs of kind `agent`, widen a launch and register or remove a project. A marked process the node places in no session may not widen a launch or register or remove a project; it may still start an agent that asks for no more than the default. |
| **unattended agent** | An agent that runs with nobody at it and reads outside content: an agent `poolhouse job` starts, or a local agent of a board. Neither it nor what the process table shows below its runner starts an agent, widens a launch or changes a project's record. |
| **agent job** | A job of kind `agent`: work a lead hands to a local coding agent. `poolhouse job ask` gets one answer in the foreground, `add` queues one and `start` runs it in the background; `status`, `follow`, `wait`, `result` and `stop` read and end it. Its record keeps apart the model it was asked for, the model that ran it and its harness. It is a job of its own folder under `~/.poolhouse/jobs/NAME`, whose runner is a run of it; the app lists it under **Agent jobs**. |
| **lease** | Permission to use a limited resource (the GPU, a test slot, a port) for a time. |
| **scheduled job** | One or more of Poolhouse's own commands set to run later on one device, with a start time and a latest start, once the model broker finds the device free ([scheduled-jobs.md](scheduled-jobs.md)). It ends `done`, `failed`, `missed` or `cancelled`. |
| **daily check** | A check of one core flow that the device runs itself every day, as a step of a scheduled job it installs (`daily-core-checks`, `daily-card-checks`); each answers pass, fail or skipped with the reason, and the Scheduled page lists them. On until `poolhouse features disable daily-checks` ([scheduled-jobs.md](scheduled-jobs.md)). |
| **reservation** | The broker's hold of a device for one scheduled job (`gpu-job`): while it lasts, only that job's processes start or lease a model there or claim the GPU. |
| **capacity** | What a device can offer the pool: memory, accelerator, free slots. |
| **sentinel**, **flags** | The open-join safety: what the sentinel watches and the flags it raises when a pool takes devices without a code. |
| **enrol** | Used only inside membership and audit records ("enrolled", the recorded way a member entered). A person never enrols a device; they add one. |
| **source** | A place a model file or release can be fetched from: a member, the Hub, a URL. |
| **peer** | Only in network-protocol text: the other end of a connection, which may not yet be a member. Everywhere else, say member or device. |
| **admin** | A person key that governs a pool: it is named in the pool's charter, with its own acceptance, and signs the acts that change the pool. A device is never an admin. |
| **charter** | The signed document that names a pool's admins, thresholds, holds and join policy, or a shared board's pools. The pool id is the hash of the first one. |
| **claim** | How an admin key is held, in a closed vocabulary: `phone-keystore`, `helper`, `keystore-prompt` (made through the computer's own prompt), `keystore-typed` (a typed yes) or `file`, with the operating system and what each use asks the person. The device that lists the key derives it from how the key was enrolled; a charter records it and a caller never names one. |
| **level** | What a key counts at, computed by every member from its claim and stored nowhere: `weak` (`keystore-typed`, `file`: counts toward nothing but ending an admission signer) or `computer` (the rest). No member can verify a phone's attestation or a helper's identity, so a phone's claim counts as a computer's. |
| **ticket** | The node's answer to the person's yes at the computer's own prompt for one change it drafted: a secret handed once to the session that asked, good for two minutes from the yes, naming the SHA-256 of each payload a key may sign, each once. The computer's key signs only under a ticket. |
| **floor** | The lowest level at which a key counts for a class of act (routine, sensitive or governance); the charter names the three, and a floor is `weak` only in a pool founded where no key above `weak` can exist (a pool **approved by a typed yes**), and is never lowered to `weak` later. A key below the floor is listed and counts for nothing. Raising a floor takes effect at once; lowering one is held and needs keys at the old floor. |
| **person's own session** | The one session of the app or a terminal that the node knows is the person's: registered with the secret the node keeps for the person, which a process an agent started cannot read. It holds no grant; each thing it does without one is one answer at the computer's prompt for exactly that thing. |
| **governance act** | An act that changes who governs a pool: its admins, thresholds, holds, floors, admission signer or recovery key. It is held seven days when only `computer` keys signed it. |
| **weak key** | A person key at level `weak`: one a process of the account can use with no prompt of the computer's own (a typed yes). It counts toward nothing but ending an admission signer, except in a pool approved by a typed yes, where it counts at the floors the pool names. |
| **check words** | Three words made from a fingerprint or a key exchange, for a person to compare on two screens. |
| **hold** | The delay before a risky act takes effect, counted on each device from the first moment it had the whole act, in which any admin key at the floor cancels it. |
| **dispute** | The pause of the acts that change who runs a pool when two admins' acts conflict. |
| **admission signer** | A device that signs `admit` for the pool, at a limited rate, and nothing else. In a pool a person founded an admin lets it for 30 days (then renewed); in a pool an agent founded the device itself is the signer from the founding act and stays one until an authorized act ends it, or the device is removed. It exists only where its key is held by the keystore, except in a device-founded pool, which may use a key file. Opening a join window without the person is the main session's: a subagent or a job's worker cannot. The signed act kinds `delegate` and `delegate_end` keep the old word, because a pool's identity is the hash of its signed bytes; "delegate" otherwise means an agent `poolhouse-delegate` runs, so the word is not banned. |
| **backup** | A second admin key, so that losing one phone does not lock the pool. |
| **reissue** | Make a new pool with another policy and carry the kept members to it; a pool's join policy never changes in place. |
| **handoff** | The signed act that reissues a pool. |
| **offer** | A device lets a pool's members use a named model. |
| **share** | A person-signed charter by which pools hold one board. |
| **update**, **updating**, **updated** | Move the build or runtime a device runs to a newer one (`poolhouse runtime ensure`), and the finished state of it. A fix is done when it is landed and the owner's setup is updated to it, and the update owner is the agent responsible until then. |
| **roll** | The devices of one pool that hold a shared board for the other pools. |

## The banned words

These words do not appear in command names, flags, help, output, interface strings, error messages, the README,
the public API, documents, identifiers or file names. The allowlist names every exception and why.

| Banned | Say instead |
|---|---|
| pair, pairing, paired, unpair, re-pair, pairing code | join, joining, joined or member (the thing), join code (the code), add a device (the act of a person) |
| cluster | pool |
| journal (of a board) | log |
| mesh | board replication; the replica a device keeps of a board |
| host board, remote board | the board (a board is the same on every member that holds it) |
| project board, as a kind of board | board (every board belongs to a project) |
| home pool, Dev pool or Prod pool, Dev cluster or Prod cluster | the pool |
| seat | session |
| peer, where a member or device is meant | member, device |
| revoke, in text a person reads | remove (a member), or "revoke" only for a key, token or grant |
| node, where a device is meant | device |
| activate, activation, activating, activated, for moving the installed build or runtime to a newer one (an "activation owner", "activation steps", "Activating a fix") | update, updating, updated, update owner |
| card, cards (the board's work item, and the `cards_*` modules) | job (a job posted to the board); a card's backlog file is a job file in `docs/jobs/*.toml`, and the modules are `backlog_*`. The graphics card, a model's card, the approval card, a card of a page and a payment card keep the word |
| task, tasks, where a unit of work is meant (the board's `tasks.*` entries: create, claim, heartbeat, checkpoint, submit) | job; the operations are `jobs.submit`, `claim`, `heartbeat`, `checkpoint`, `finish` |
| delegate, delegates (an agent that runs work for a lead) | job of kind `agent`, or the lead that started it; the signed acts `delegate` and `delegate_end` keep their name |
| agent task, `poolhouse-agent` | job of kind `agent`; `poolhouse job` |
| `poolhouse-jobs` | `poolhouse job` |
| the Studio's own run record (`studio.run:`, `studio.child:`, `studio.submission:`, `StudioRunActive`) | a job of kind `studio`: the run is its run, a node's execution a step of it |
| scheduled job, test job, member job, setup job | job of kind X ("a job of kind `setup`"); a schedule is a property of a job, not a kind |
| cancelled, cancelling, interrupted, missed, as the state of a job | a run's outcome is `done`, `failed` or `stopped` (`stopping` while it ends); an interruption is a failed run with its reason, and `missed` is the reason of a failed run whose scheduled start did not happen |
| "Windows Job object", in text about stopping work | process group |
| "jobs" or `-j` for a compile's parallelism | build threads |

The retired job words are counted, not yet refused: `scripts/budgets` counts each use the allowlist does not name (the `retired-words` metric), the count may only fall, and the rename step in docs/design-job-rename.md that removes a word sets `landed = true` in `contracts/glossary-rules.toml`, after which one use fails the vocabulary check.

Two pieces of design text may name the cryptographic handshake: "the join-code handshake (SPAKE2)". It is never
called pairing.

## Where the words are not enforced

Not scanned: `CHANGELOG.md` (it keeps the names a release had), this file, history and dated notes
(`HANDOFF.md`, `docs/notes/`, reports and measurements, which record what was true when they were written),
vendored and third-party files, and the names a cryptographic library gives its own types (the `spake2` crate).
Ordinary English is not banned: "a pair of values" in code that has nothing to do with membership is allowed,
and those files are named in the allowlist.
