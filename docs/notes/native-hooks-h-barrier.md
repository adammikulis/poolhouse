# Native hook prerequisite evidence

H remains unfinished. A child completion handler is a cleanup checkpoint, not proof of native caller provenance.
The Windows/Linux plan's architecture work waits for the reviewed, published, installed H proof.

## Source and installed observations

The inspected development tip is `90c120c389cfdeaac3423bf11f7a7f23e85217a7`.
The installed Linux daemon package manifest reports Codex `0.164.0`, target
`x86_64-unknown-linux-musl`, and entrypoint `bin/codex`. The matching public source tag is
[`rust-v0.164.0`](https://github.com/openai/codex/tree/rust-v0.164.0), whose peeled commit is
`6aaac694803004a63c6f393d153c96d22521a6b9`. A matching version is not a verified binary/source binding.

The maintained source is available; these are the relevant boundaries:

- `codex-rs/hooks/src/registry.rs`: `Hooks::new` receives the actual thread and snapshots the process environment.
- `codex-rs/hooks/src/engine/command_runner.rs`: the command runtime receives the thread but does not inject it
  into command execution after configured environment values.
- `codex-rs/core/src/session/session.rs`: `thread_id()` identifies the actor; `session_id()` is shared with its root.
- `codex-rs/core/src/hook_runtime.rs`: `SessionSource::SubAgent(ThreadSpawn)` supplies the direct parent.
  Child turns dispatch `SubagentStop` instead of `Stop`.
- `scripts/build_codex_package.py`: source package build entrypoint.
- `codex-rs/app-server-daemon/src/prepare_install.rs`: `update --from-cli --yes` selects a complete package and
  stops/restarts a running backend. Installation is a coordinated cutover, not an in-place producer repair.

The resolved workspace PATH wrapper returns success for `codex-stop` without invoking the maintained command.
Replacement must use supported runtime installation and must verify the resolved command afterwards.
The installed `scripts/agent-identity check` reports that no repository App identity is configured.
Recovery of the existing App belongs to the macOS plan; no duplicate App or personal credential is authorized.

## Independent attack-first pass

A non-author reviewer reproduced unrelated explicit child selection for `PostToolUse`, `Stop`, and
`SubagentStop` with ambient context equal to the event root. Missing ambient context plus an explicit child also
reaches credential selection. `SubagentStop` skips lineage verification. Named credentials precede native context
in `board.session.connect`, and `CODEX_THREAD_ID` is absent from its native-session sources.

Transcript ownership proves filesystem ownership, not the emitting actor. The node's existing
`lineage::shares()` accepts any common ancestor, and parented registrations skip the existing lineage admission.
Descendants of one app-server can therefore share the same broad lineage without being the same actor.
The Windows lineage path does not currently enforce peer process identity.

The reviewed target boundary is:

1. An explicitly admitted native producer instance, bound to installation, exact PID/start and executable identity.
2. Node-bound native actor/root/parent and session generation, derived from native session state.
3. The exact producer-created hook child, bound by process identity or a dedicated inherited channel.
4. A verified event receipt before actor-specific registration, notification, retirement or cleanup.

An environment-only repair is insufficient. A receipt must bind payload digest, event/turn, node epoch,
producer/session generation and the intended consumer. Repeated delivery attaches only for that authenticated
consumer; retirement cannot reopen a generation. A public verification operation must not return another session's token.
Producer keys need actual OS protection against same-user memory reads, core dumps and inherited handles.

## Required attack evidence

| Attack | Required refusal or invariant |
|---|---|
| Copied pool, device or transcript | Copied labels and local files establish no producer or session authority. |
| Replay or PID reuse | Current epoch, generation, process start and atomic consumption remain bound. |
| Forged or below-threshold signature | Hook plumbing creates no person approval, membership or stronger authority. |
| Malicious member | Board text cannot register or select a local native actor. |
| Stolen phone or key | Existing presence and removal checks remain effective. |
| Injected agent | Foreign names, children, parent substitutions, headers and environment values confer no identity. |
| Downgrade | No root fallback, success-only completion wrapper or missing-platform-check fallback. |
| Approval fatigue | One supported native trust review; no fabricated hashes or repeated consent requests. |
| Mere presence | UID, shared ancestry, a discoverable UUID or a trusted binary launched by a tool is insufficient. |

Regression evidence must cover unrelated/nested sessions, missing/conflicting actor context, producer/payload/parent
disagreement, tool-launched trusted binaries, unauthorized resume, retired sessions, repeated completion, dirty child
with clean root, dirty root with clean child, and unrelated dirty worktrees. Run new regressions against the parent,
mutate binding checks, independently review committed changes, and record actual installed root/child completed turns.
No installed H proof, native platform proof or architecture cutover is claimed by this record.
