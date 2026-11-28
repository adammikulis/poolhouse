# Session cards

A card is one session of one row of [HANDOFF.md](../../HANDOFF.md), written for the local model (Qwen3.8-Flash-Next, run by `poolhouse-delegate`).
HANDOFF.md stays the only backlog: a card has no priority and no state of its own. Its place is its row's (tier, row, `step`), and the change that
lands it deletes it. Where each run stands is kept under Poolhouse's state, and the app shows it under Delegates.

## A card file, `docs/cards/ID.toml`

| Field | Holds |
|---|---|
| `title`, `task` | What is to be done |
| `row` | The first words of its HANDOFF.md row |
| `read` | Files to read, or `path:first-last` lines of one |
| `write` | Files it may change. Work that changes anything else, beside the edits that land the card, is sent back |
| `check` | The acceptance check: `scripts/test all SELECTORS` or `test [!] -e PATH`, joined by `&&`. Its `scripts/test` is run outside the delegate's sandbox, fenced, on a copy of its work |
| `creates` | Files and test selectors the work itself makes |
| `step`, `after` | Order within the row, and cards that must land first |
| `closes` | Landing it finishes the row |
| `memory` | Whether its delegate has the project's memory (default true); set false to compare runs |

## Size

The budget is worked out from the tree each time: 30,000 tokens for the harness and its tools, what the card reads (3.5 characters a token, times
1.5 for rereads; a changed file not listed under `read` counts whole), 2,000 a changed file, 20,000 for the check's output and 20,000 for the model's
own work. The most is 110,000: half of the 222,822 tokens at which a 262,144 window is compacted. A run that comes within a tenth of that point is
sent back to be split.

## What is not a card

Security work (attack passes, access and trust rules, keys, guard code, confinement, runtime verification), checks and rules, the test runner and
its configuration, the code that judges a card, pull request work (review, accept, merge, branches other than the delegate's own), anything that needs
a phone or a Windows computer, work that lives on an unmerged branch, and rows that still need a decision. Those are the lead's. `cards check`
refuses a card that changes one of those files (`poolhouse.cards.GUARD_CODE`, any `conftest.py`); the rest is the lead's judgement. A check may
name any test: the delegate's `scripts/test` is run by its launcher outside the sandbox, fenced, on a copy of its working copy (`poolhouse.isolation.test_run`).

## Working them

```
poolhouse-delegate cards check                      # every card against the tree
poolhouse-delegate cards list                       # state, budget, what waits for the lead
poolhouse-delegate cards release --why TEXT         # the releasing session becomes every card's lead
poolhouse-delegate cards release --why TEXT --tier 5    # also work a paused tier
poolhouse-delegate cards run --detach               # one card at a time, when the model is free
poolhouse-delegate cards wait                       # run in the background: returns when a card needs the lead
poolhouse-delegate result NAME                      # the report, and every fact it proposed with their digest
poolhouse-delegate grade NAME correct --critique TEXT --check "RUN => SAW" [--facts DIGEST|drop]
poolhouse-delegate cards split ID | retry ID | hold --why TEXT
```

The runner is held until a lead releases it, and again when `docs/cards/hold.txt` states a new reason. A release records each card as it stands: one
added or changed since is `unreleased` and waits for the next release. The runner works only on a computer that can sandbox its delegate, and only
for a lead that is live. It starts a card only when the model is already served with room for it and nothing else holds, claims, asks or waits for it
or the device: at once, with no wait after its own cards. After someone else was seen with the model it leaves it to them until it has been unused for
a minute (`cards run --idle-minutes N`), whether the runner, `cards wait` or a grade saw them, and after the runner is started again. A card's delegate takes a server already up and never starts one, and the runner stops it when someone else
comes for the model: a process outside the delegate's own that holds a server, claims the device, waits for either or asks the card's server through
Poolhouse, which the stopped run's result names. Poolhouse's own canary check counts as nobody's use. The server's count of waiting requests names
nobody, so it stops no delegate; a program that asks the server directly, with no lease, is served between the delegate's requests. Where no model
broker answers, as after one was replaced, the runner starts one, which loads no model.

The runner starts each delegate from the project's own folder and names none, which is the default reach: it asks for no widening, so `--detach`
works from an agent's session, although the node places the detached process in no session. What admits the start is what admits an attached one: the
release, the lead being live, the sandbox and a registered project.

When a run ends, whoever looks first (the runner, `cards wait` or the grade) settles it: the commit has to change only the files the card writes or
creates and the edits that land it, and the runner runs the card's check again, itself, on that commit in a sandbox of its own. Nothing the
delegate's record says of a check counts. Anything else is sent back, and no grade accepts it. Finished work waits on the delegate's own branch: the
lead reviews it, grades it from its own session, opens the pull request and merges. A grade below `correct` rejects it, and the next run is given the
reasons.

A delegate's first message carries the card, how to reach its lead and the project's rules, quoted from `AGENTS.md` and `docs/agent-policy.md`.
With memory it also carries what the project remembers about the files. Facts it proposes are saved only when the lead's checked grade accepts the
work and names the digest of the facts it was shown (`--facts DIGEST`; `--facts drop` saves none).
