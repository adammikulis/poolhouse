# Next lead: start here

State on 2026-11-29, written by the previous lead for whoever takes over, of any model. The backlog stays [HANDOFF.md](../HANDOFF.md); delete this file once it is acted on.

## Owner's rules from this session

- A protection never blocks a core feature; the owner's own agents run unsandboxed.
- Reports are short. Local model tasks run one at a time.
- Delivery ends installed: `git pull --ff-only` in the primary checkout, `poolhouse runtime ensure`, restart the app's service (`launchctl kickstart -k gui/$(id -u)/com.poolhouse.traind`), check the change live.
- No fixed step, time or retry cutoffs. No approval prompts. The owner types no commands.

## Merged and installed

Merge guard (#198, #202), job sharing (#163), delegate sandbox removed (#204), fence credential reads (#200), message box, lead handover and one task per model slot (#209), agents list with history and model names (#210), milestones and heartbeat removed (#205). A message sent with `poolhouse-delegate steer` reached a running task and was acknowledged; the app's box is not clicked through live.

Merged, not yet in effect: larger prompt cache and prompt wording (#212). Install it, then restart the model server through the broker when no task holds it (a running server keeps its old flags).

## Owner's priorities, in order

1. App. Draft #211 (branch `app/chat-work`): editable task panel on the right and chat steering. Its 7 failing tests (`test_studio_training_ui`, `test_vocabulary_browser`) also fail without its change; development unchecked. Needs review. Still open: merge Direct messages into the agents list and fold the Work and Tasks pages in, fewer controls, agents taking work from that list by themselves (the card runner ignores it), then picking any repository by clicking (no typed path), proven on a repository without this project's conventions. Unused partial work: `delegate/claude-15bfba`.
2. Local model speed: the queued tasks below.
3. Every agent finishes with nobody to ask; any model can lead.

## Fix first

`poolhouse-delegate steer` labels its message as the owner's whoever runs it, so any agent can speak as the owner (the previous lead did once by mistake and corrected it). Label by the caller: only the signed-in app page marks a message as the owner's; an agent's command marks it as that agent's.

## Local model queue

`poolhouse-delegate status` (they run one at a time): `claude-52fdc0` faster tests, `claude-a2b97f` fewer wasted steps and benchmark tasks, `claude-e3fe78` splitting tasks, `claude-35d90e` draft measurements. They are Qwen runs despite the names. A finished run leaves `delegate/NAME` to review and merge. The session-card queue is held (`poolhouse-delegate cards release`); several finished card branches await review.

## Open pull requests

- #193 grant-refusal removal: rejected; the fix is half done in the worktree of `fix/delete-grant-person-refusals`, with a merge in progress.
- #191 test sharing (Windows session, offline): one blocker, a nested sandbox process outlives a run; then rebase.
- #192 member-work monitoring: rejected, parked. Older ones are untouched.

## Landing

Review the exact commit, `scripts/lead-review N FULLSHA --verdict accept --note "..."`, then `gh pr merge N --merge --delete-branch --match-head-commit FULLSHA` once `gates`, `privacy` and `licenses` pass. Authors do not merge their own. The `gates` job judges guard files from development.

## Also open

The Windows computer's session is offline and its card queue stays held until the owner resumes it. This Mac's disk was cleared to about 700 GB free. Local model changes are lost only if a run changed nothing: stopped runs keep work on their branch.
