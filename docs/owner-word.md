# The owner's word

What the guards refuse, which refusals go, and how a guard learns that the owner asked for an action. The inventory and the
design were written before part (b) was built.

## Inventory

Classes: **a** remove (no named harm, or it only objects to a command's form); **b** allowed when the owner asked for it;
**c** kept always. "All" is every agent call, main session and subagent.

| Refusal | Harm it stops | Who | Form only | Class |
|---|---|---|---|---|
| `gh pr merge` unless one line `gh pr merge N --merge --match-head-commit SHA` | unreviewed merge into `main` (kept: the pull request's base decides). A moved head has no `lead-review` status, so GitHub refuses it | all | yes | a |
| a worktree under `.claude/worktrees/` | none: the folder is ignored and the harness makes worktrees there | all | yes | a |
| any file edit in a checkout on `main` | none: staging and committing there is refused on its own | all | no | a |
| `--no-gpg-sign` | none: the repository requires no signature | all | yes | a |
| `serve up --direct`, `--no-broker`, `--no-lease` and the like | none: `serve up` has no such flag | all | yes | a |
| running `claude-harness-bind`, importing `harness_ancestry` | the record of harness processes keeps 64, so an agent could push the real one out and be taken for a terminal | all | no | c |
| `CLAUDE_CONFIG_DIR=` naming the home folder | none: the harness uses that folder anyway | all | yes | a |
| push of a tag, a forced push, `--all`, `--mirror`; `gh release create`, `edit`, `upload`, `delete` | history or a release nobody asked for | all, git | no | b (a release or tag also needs a review accept) |
| deleting a remote branch (`push --delete`, `:branch`, `gh api -X DELETE .../git/refs`) | another session's work is lost | all, git | no | b |
| writing or removing guards, hook settings, git hooks and config, scheduled jobs; `GIT_CONFIG_*`, `git -c core.hooksPath` | the checks stop running | all | no | b |
| writing remote-tracking refs by hand | the release check reads them | all | no | b |
| `--no-verify`, `commit -n`, `SKIP_BUDGETS`, `SKIP_NAME_CHECK` | a commit that was not checked | all | no | b |
| `git add -A`, `commit -a`; `git stash` other than `list` and `show` | another session's files are committed or moved | all | no | b |
| `llama-server` by hand, `pkill llama`, `POOLHOUSE_BROKER_LOCAL=` | two jobs on one GPU; a lease left behind | all | no | b |
| changing the primary checkout's tree; a commit on `main` or, in a linked tree, on the development branch | others' uncommitted work; work that skips review | all, git | no | b |
| `gh` or `curl` writes to protection, secrets, settings, workflows, merge API; `gh pr merge --admin`; `gh workflow run` of a publisher | the repository's protection; a publication | all | no | b |
| the owner's browser tools, the editor kernel | the owner's signed-in pages; code no rule reads | all | no | b |
| `push` or merge into `main` without a review accept | an unreviewed release | all, git | no | unchanged: the review is a check, not an approval |
| reading, copying or writing the stores of keys, tokens and sign-in secrets; searching a tree that holds them; `gh auth token` | a credential leaks | all | no | c |
| `workspace mint`, `delegate`, `chat`; a subagent naming another agent, its token or its review verdict | an agent poses as a person or another agent | all | no | c |
| writing session transcripts, using the harness's session socket, writing the audit log | a forged owner's word | all | no | c (new for the first two) |
| the user's global git, harness and GitHub settings (`~/.gitconfig`, `gh auth login`, `gh config set`) | the owner's whole machine changes | all | no | c (hard rule in AGENTS.md) |
| a command too long or nested to read | a rule is skipped | all | no | stays: the message says to split it |

## How the owner's word is known

The hook input cannot tell. `UserPromptSubmit` fires for typed messages, other sessions' messages, subagent reports and
scheduled prompts, and no input field says which. The session transcript does: Claude Code writes it, and every hook gets
its path (`transcript_path`). Fields read on this Mac from 2.1.353 to 2.1.358:

| Who wrote the row | `origin.kind` | `promptSource` | `turnOrigin` | Counts |
|---|---|---|---|---|
| a person, typing | `human` | `typed` or `queued` | `human` | yes |
| a person, typing while a turn ran (`queued_command` attachment) | `human` | none | none | yes |
| a person, answering an `AskUserQuestion` dialog (`toolUseResult.answers`) | | | | yes |
| another session or agent | `peer` | `system` | `peer` | no |
| a subagent or background job reporting | `task-notification` | `system` | `task_notification` | no |
| a scheduled prompt | none | `system` | `scheduled` | no |
| a headless or SDK run | none | `sdk` | `sdk` | no |
| tool results, files, web pages | none | none | none | no |

A guard reads the transcript when it is about to refuse, so there is no second hook, store or race. An unknown row shape
gives no grant, and the refusal stands.

The session must be attended: not marked unattended or SDK, and its harness process not started with an agent marker
(`CLAUDECODE` in its own starting environment means an agent launched that session). Boxed and job runs never qualify.

## The grant

- **Narrow.** The guard derives the action and target from the command or edit itself. The owner's words cover it when one
  message names both (branch, file or its kind such as "the hooks", pull request, tag), not negated, not quoted or pasted,
  and not a question unless it opens "can you". Or it is a yes to a question that named both: typed, or a "Yes" option in
  the dialog. A later "no" or "stop" ends it.
- **Short-lived, used once.** It lasts 60 minutes. A push, deletion, merge or release is spent by the call it allows, and
  given back if that call fails. A file grant covers that file's edits until it expires.
- **Recorded.** Each use is a row in the audit log (`authority-audit.jsonl`) with the owner's words, the action, the
  target and who acted. There is no other store, and no second approval system.
- **Git hooks** see no transcript: they accept the audit row the guard wrote for the same target in the last few minutes.
- **Subagents** use it only when the lead's brief to them holds `owner-grant: ACTION TARGET`, and the owner's words are
  still checked in the main transcript. A subagent's own transcript never counts.
- **A refusal says what works**: the exact question to ask the owner.

## What this does not stop

It separates the owner from agents as the harness reports them. It is not a sandbox: an agent's shell runs as the owner,
so code written to get around the guards can edit a transcript or the audit log, or start a terminal session with its
markers removed and type into it. That is the limit every guard here already has. The guards refuse the plain forms, and
the audit log shows each use. The transcript format is internal to Claude Code. Not verified: how a frame written straight
to the session socket is marked, how a phone message through Remote Control is marked, and a question dialog with
`askUserQuestionTimeout` set (its documentation says only options already selected are submitted). Other harnesses (Codex,
local models) give no grant until they record who typed.
