# Runtime deploy: attack-first pass

`poolhouse runtime ensure` of a published tip and `restart-host` run for any process of the user: a person, an installer,
a login unit, CI, an agent with no session. They are attributed in the activity log (`runtime.deploy`) and never
refused for lack of a person, a lead agent or a registered session. `rollback` runs for any process no agent started;
a process an agent started needs the node to authenticate its session as a live lead (revived from its native session
id first), and so does `ensure --allow-unmerged`. `pin` and `unpin` keep the `runtime.deploy` gate. This document is the
break-it pass for that change. The structure it protects is in [install.md](install.md), "Following the source checkout".

## Structure

```
runtime_cli                      the one boundary: attributes and audits the command, announces best-effort,
   |                              moves the node, builds the review check an unmerged deploy needs
   v
runtime_deploy  runtime_bridges  the local layer: a Plan in, an Outcome out; serialised by the OS lock
runtime_trust   runtime_source   `deploy.lock` alone; knows no session, board, authority or node
runtime_git     runtime_store
```

`tests/test_runtime_layering.py` fails when a module of the local layer imports `poolhouse.board`,
`poolhouse.authority`, `poolhouse.coordination` or a session module.

## What an unreviewed agent can now do

| Capability | Before | Now |
|---|---|---|
| `ensure` in the foreground | only a lead agent while `runtime.deploy` was delegated | any process of the user |
| `rollback` | the same, and a registered agent | a process no agent started; a process an agent started only as a live lead the node authenticates |
| `restart-host` | the same | any process of the user |
| record the first source repository on a machine with none (or whose recorded checkout is gone) | a person, or a lead while delegated | any process of the user: see "First use" |
| deploy a published commit as an agent whose session the node does not know | refused | built; a subagent the node knows is still refused (`a subagent starts no runtime deploy`) |
| force a rebuild after a failure | an agent with `--force-build` | every `ensure` retries; nothing is refused |

## Why admission and verification still stop it

The gate never decided which code is built from a recorded repository. These do, and they are unchanged; the one place the gate did
close a path to a build, the first source repository, is "First use" below:

| Attacker goal | What stops it |
|---|---|
| Get its own code selected | `runtime_source.admit`: only a commit that is an ancestor of the development branch published at `origin` in the recorded primary checkout is built. An agent can already push that branch, and a deploy of a published tip is what the product updater and an explicit `ensure` build. `ensure` adds no commit that a push does not. |
| Get an unpublished commit selected | `--allow-unmerged` needs an exact reviewed approval: the live lead, both gates delegated, an independent standing accept of that exact commit (`runtime_unmerged.validate`, rechecked at selection and node replacement). A process with no session cannot construct one. |
| Point the deploy at another repository | `runtime_trust.primary_for`: once a source is recorded (and its checkout is still there), a worktree of that repository is the only source a process an agent started may name; a process no agent started may name another repository. With no source recorded the first one named is taken: see "First use". |
| Select a tree that was tampered with or is not ours | `runtime.verify` (isolated import, stamped commit, platform), the `created.json` record, the node checksum in `verified.json`; a tree below the source's epoch floor is rejected. |
| Make a half-written launcher or bridge | launchers and bridges are snapshotted and written under `deploy.lock`; `runtime_bridges.install` refuses a file whose bytes or identity changed since the snapshot, and a failure before `selected.json` is published restores the originals. |
| Redirect the state root | `runtime_trust.ignore_redirects` drops `POOLHOUSE_HOME`, `POOLHOUSE_CACHE` and the per-name variables from an agent-started process, unless the home it names is the account's own. |
| Run a hostile ref or path | refs are resolved with `rev-parse --verify` and never begin with `-`; every process gets literal argv (`tests/test_redteam_runtime_deploy.py`). |

## The remaining cases

- **First use.** On a machine with no recorded source, or one whose recorded checkout is gone (`recorded_primary` is then
  empty), the first `ensure --checkout PATH` records PATH's repository, for anyone, and builds its development tip. The
  installer is that first call, and nothing is installed to protect before it. This is a capability the gate used to
  withhold: an agent that runs the command from a process the sandbox does not confine (`ensure` is excluded from it, because
  it writes `~/.poolhouse`) makes the build backend and the smoke of a repository of its choosing run outside the sandbox, and
  a held `runtime.deploy` gate (Prod) no longer closes that. Admission does not help, because the agent names the repository
  and its `origin/<branch>` ref. What remains: the record is audited with the caller, `runtime status` names the source, a
  person at a terminal can re-point it, and an agent can already run its own code in the sandbox's reach. Not closed here:
  it is a named row of `HANDOFF.md`.
- **Outside the sandbox.** The three commands are excluded from the agent sandbox because they write `~/.poolhouse`
  (docs/agent-sandbox.md). Once a source is recorded they build the commit pinned by `git archive` from the recorded
  repository, which a push already makes buildable for the product updater and an explicit `ensure`; admission is the
  control, not the sandbox. Accepted: a build runs that repository's build steps unsandboxed. Before a source is recorded the
  repository is the caller's choice ("First use").
- **Rollback.** A process no agent started can select an earlier verified tree (at most the newest three beside the
  selection) and hold the commit it left until the branch moves. A process an agent started can only as a live lead the node
  authenticates (`runtime_cli._rollback`; its session is revived from its native session id first, so a lead whose token is
  gone still rolls back, and a process that names only `POOLHOUSE_SUBAGENT` or whose session the node does not know is
  refused and audited as refused). The floor bounds it; the hold clears on the next commit; the record names the caller.
  Accepted: it delays an update, it installs no code that was not a reviewed tip once.
- **Denial.** A process can hold `deploy.lock` or the cutover boundary to delay a deploy. Unchanged; the refusal names
  the holder. A recorded failure no longer delays the next attempt, so a forced failure buys the attacker no pause.
- **A member advertising a build.** A pool member that advertises newer build numbers makes `build_update` fetch its own
  `origin` and run `ensure`; no member's code is ever fetched. After a failure the retry waits by cause for at most five
  minutes, so a member that changes its number cannot make the device rebuild in a loop.
- **Compromised without knowing.** An injected instruction to deploy can only select what a push already deployed.
- **Audit.** Every `ensure`, `rollback` and `restart-host`, refused ones included, writes a `runtime.deploy` record with
  the commit, the command, the agent the node authenticates for the process (a name `--agent` or the environment supplies is a label and never the actor: an agent whose session cannot be authenticated is `agent:unavailable`, a process no agent started is `system:runtime` or `person`) and who ran it: `person`, `agent` or `unattended`. The record is best-effort and never gates.
- **`pin` and `unpin`** keep the `runtime.deploy` gate: stopping a device's updates is a decision, not a deploy. The gate
  also stands in front of `--allow-unmerged` (with `runtime.deploy-unmerged`); it does not stand in front of `ensure` of a
  published tip, `restart-host` or the first-use record, so holding it back (Prod) does not stop an agent from those.
