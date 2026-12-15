# One card queue for the pool

Aim (owner): the backlog of session cards ([cards/README.md](cards/README.md)) feeds the local model on every member, not on one device. Today one
runner works one device: its release, its hold and each card's ledger entry sit in that device's state folder (`cards_ledger`), and nothing
replicates them, so two members given one release would run the same card twice. Nothing here needs a person: membership is the rule (as for test
shards, #191), and a member admitted as `open` holds no board, so it gets nothing.

## Decisions

1. The queue is the project's board. Devices of one project share a board (the project key is the normalised `origin` remote), and a board is
   shared only with invited members (`docs/sentinel-open-join.md`).
2. The lead's decisions, the release and the hold, are one `decision` note of the board, titled `session cards state`, whose body is JSON:
   `{release, hold, at}`. A new one supersedes the last. Every runner adopts the newest into its own ledger (`cards_pool.adopt`), so the rest of
   the runner reads the ledger as before. The note counts only when its author is a main session of the board: a helper's note (an agent job's) is
   ignored.
3. A card is claimed before its agent job starts, by a pool-wide `branch` claim named `cards/ID`. It is the one claim kind the node writes to the
   board for other devices (`lease/types.rs`), so the earliest claim from any device wins, with no change to the node.
4. A device that claimed a card keeps its claim for the card's whole life with it: while it runs, waits for a grade, is accepted and until it
   lands, or while it is sent back and waits for a lead. The work, its branch and its worktree are in that device's repository, so the same
   device lands it. The claim is let go when the card is ready again or gone. The runner makes claims mirror its ledger (`cards_pool.sync`),
   never the other way round.
5. A running card is never ended because of a claim. A lapsed or lost claim changes only who may start the card next.
6. Per card ledger entries stay on the device that holds the claim. Replicating them, so any lead grades from any device, is a later step.

## Runner, one look (`cards_run.step`)

1. `adopt`: read the newest state note; when it is newer than what the ledger last took (`pool_at`) take it, and when the ledger holds a release
   or a hold the board never saw (a release made before this), write it. Nothing to migrate: the first look of the new code publishes.
2. `sync`: renew the claims for the cards the ledger keeps (`running`, `review`, `accepted`, `returned`), take one that lapsed when it is free, and
   give up a claim for a card the ledger no longer keeps. When another device holds a card this device's ledger keeps, the card is left as it is:
   a running agent job finishes, and the runner says in its log that the card ran twice.
3. The existing order: watch the running card, land, held, ready cards.
4. Before a launch the runner claims the first ready card and starts it; a card another device holds is skipped, and when every ready card is held
   the runner waits: `every ready card is claimed on another device`.

## A claim ends when its runner is gone

The claim carries the runner's process id, so the owning device's node ends it at its next tick after that process is gone (a reused id does not count, the
start time is compared). The runner renews it at every look, 10 seconds, with a time to live of 15 minutes, which ends a claim only when the process
is alive and has not looked for that long: a hung or suspended runner. Even then nothing running is stopped (decision 5). A device that is off ends
no claim itself: its node ends them on its next tick, and its cards wait for it, which is right because their work is there. A claim a runner
lapsed while its card was still ledger-kept is taken again when it is free; if another device took it, both runs finish and the lead grades one.

## The model

A card runs where its runner runs, on that device's served job model (`cards_run._serving`, as now). So each member with the model works the
queue at once, one card at a time on it, and the GPU rule holds: the runner starts nothing while another job holds the device. The Mac's cards, ready
and none started, are then claimable once: whichever runner claims a card first runs it.

Not designed as working: a runner on one device using another member's server through pool compute (#163). #163 says an agent job or coding session
cannot use a server on another device (loopback only), and nobody has run it. When it is shown, `_serving` also offers a member's server that
serves the job model with room and a free slot, and the agent job reaches it through the lease and proxy of #163 (one compute job on that device;
the lease is the claim of the model, so a stop by the host ends the run). The sandbox and model devices may then differ; the agent job's own tools
still run where its runner runs.

## What a member can and cannot do

| Can | Cannot |
|---|---|
| Release, hold, retry from any member's lead session; every runner adopts it | A helper session, an agent job or an `open` member writes the state |
| Run cards its device can run, from the claim on | Run a card whose file is not on the device with the digest the release names, or landed on origin by reviewed pull request |
| Claim a card no member holds | Take a card a member's claim holds, or end another device's agent job |
| Read every device's claims | Grade or land another device's work (follow-up) |

A state note can only authorise a card already in the device's own checkout with exactly the digest recorded (`cards_run._state`), so a hostile
member's release starts nothing the repository does not hold. It can start or stop the queue everywhere, which is the cost of "membership is the
rule"; the attack pass is asked to try that, replay of an old note, a claim held to starve the queue, and a duplicate run from the claim gap.

## What stays on each device

The served model and its broker lease, the runner's own hold on the server, `seen.json` (who else used the model), the run lock, the agent job's
record, worktree and branch, the recheck, the landing of its own pull requests, and the listing of its page. Nothing needs a person.

## Slices

1. This note.
2. `cards_pool.py` (state note, claims), its sync in `cards_run.step`, publish from `cards release` and `cards hold`, with tests on an in-process
   board.
3. Later: ledger entries replicated, so any lead grades from any device; a member's server as the model (after the reach is shown); a sweep of the
   claims of a device the pool has lost (`board-replication.md`, "Recovery sweep").
