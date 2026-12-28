# The owner's word

What the guards refuse, which refusals went, and how a guard learns that the owner asked for an action.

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
| `CLAUDE_CONFIG_DIR=` naming the home folder | none: the harness uses that folder anyway | all | yes | a |
| push of a tag, a forced push, `--all`, `--mirror`; `gh release create`, `edit`, `upload`, `delete` | history or a release nobody asked for | all, git | no | b (a release or tag also needs a review accept) |
| deleting a remote branch (`push --delete`, `:branch`, `gh api -X DELETE .../git/refs`) | another session's work is lost | all, git | no | b |
| writing or removing guards, hook settings, git hooks and config, schedules; `GIT_CONFIG_*`, `git -c core.hooksPath` | the checks stop running | all | no | b |
| writing remote-tracking refs by hand | the release check reads them | all | no | b |
| `--no-verify`, `commit -n`, `SKIP_BUDGETS`, `SKIP_NAME_CHECK` | a commit that was not checked | all | no | b |
| `git add -A`, `commit -a`; `git stash` other than `list` and `show` | another session's files are committed or moved | all | no | b |
| `llama-server` by hand, `pkill llama`, `POOLHOUSE_BROKER_LOCAL=` | two jobs on one GPU; a lease left behind | all | no | b |
| changing the primary checkout's tree; a commit on `main` or, in a linked tree, on the development branch | others' uncommitted work; work that skips review | all, git | no | b |
| `gh` or `curl` writes to protection, secrets, settings, workflows, merge API; `gh pr merge --admin`; `gh workflow run` of a publisher | the repository's protection; a publication | all | no | b |
| the owner's browser tools, the editor kernel | the owner's signed-in pages; code no rule reads | all | no | b |
| `push` or merge into `main` without a review accept | an unreviewed release | all, git | no | unchanged: the review is a check, not an approval |
| reading, copying or writing the stores of keys, tokens and sign-in secrets; searching a tree that holds them; `gh auth token` | a credential leaks | all | no | c |
| `workspace mint`, `chat` and the like; a subagent naming another agent, its token or its review verdict | an agent poses as a person or another agent | all | no | c |
| running `claude-harness-bind`, importing `harness_ancestry` or `owneraudit` | the record of harness processes keeps 64, so an agent could push the real one out; a forged owner's word | all | no | c |
| writing session transcripts, naming the harness's session socket, writing the audit log | a forged owner's word | all | no | c (new for the first two) |
| the user's global git, harness and GitHub settings (`~/.gitconfig`, `gh auth login`, `gh config set`) | the owner's whole machine changes | all | no | c (hard rule in AGENTS.md) |
| a command too long or nested to read | a rule is skipped | all | no | stays: the message says to split it |

## What an owner can ask for

The call must be that action alone on its line (a leading `cd` inside the same repository and output redirects may stand beside
it). The guard reads the action and target from the call, never from a description of it.

| Action | The call | The owner says, for example |
|---|---|---|
| `delete-branch` | `git push origin --delete NAME`, `:NAME`; `gh api -X DELETE .../git/refs/heads/NAME` | "delete the NAME branch" |
| `force-push` | `git push --force origin NAME` | "force-push NAME" |
| `push-tag` | `git push origin refs/tags/NAME` (also needs the review a push of `main` needs) | "push the tag NAME" |
| `publish-release` | `gh release create`, `edit`, `upload` (also needs that review) | "publish the release NAME" |
| `delete-release` | `gh release delete NAME` | "delete the release NAME" |
| `change-guard` | Edit, Write, `rm`, `cp`, `mv`, `chmod` of a file in `.git/hooks` or `.git/config` | "replace the hooks" |
| `stage-all` | `git add -A`, `git commit -a` | "stage everything" |
| `stash` | `git stash` other than `list` and `show` | "run git stash" |
| `skip-hooks` | `git commit --no-verify`, `git push --no-verify` | "commit with --no-verify" |

Never `main` or `master`, never another repository or remote than this one's `origin`, never a file of a secret store or a user's
global settings. The other **b** rows are not built and stay refused: `llama-server` by hand, changes to the primary checkout,
commits on `main` or in a linked tree on the development branch, writes to GitHub's settings, `gh pr merge --admin`, publisher
workflows, the owner's browser tools and editor kernel, remote-tracking refs, `SKIP_BUDGETS`, `SKIP_NAME_CHECK`, `GIT_CONFIG_*`.

## How the owner's word is known

The hook input cannot tell. `UserPromptSubmit` fires for typed messages, other sessions' messages, subagent reports and
scheduled prompts, and no input field says which. The session transcript does: Claude Code writes it, and every hook gets
its path (`transcript_path`). Fields read on one Mac from 2.1.353 to 2.1.358:

| Who wrote the row | `origin.kind` | `promptSource` | Counts |
|---|---|---|---|
| a person, typing | `human` | `typed` or `queued` | yes |
| a person, typing while a turn ran (a `queued_command` attachment) | `human` | none | yes |
| a person, answering an `AskUserQuestion` dialog (the result of that tool alone) | | | yes |
| another session, a subagent or background job reporting, a schedule, a headless or SDK run | not `human` | `system` or `sdk` | no |
| tool results, files, web pages | none | none | no |

Inside a person's message, tagged blocks (pasted content, an editor's selection, a command's output), fenced blocks, quoted lines
and long quotations are dropped, and a message of more than 12 lines grants nothing by itself. A guard reads the transcript when
a call is grantable, so there is no second hook or store. A row of an unknown shape grants nothing.

The session must be one a person is at: the harness process that the session hook (`claude-harness-bind`) recorded at the owner's
prompt is above the guard, and was not started with an agent marker (`CLAUDECODE` in its own starting environment means an agent
launched that session). A confined process never qualifies.

## The grant

- **Narrow.** One action on one target. A message asks for it when a clause tells the reader to do it and names the target; a
  question (unless it opens "can you"), a negation or a condition does not. A yes to a question that named both counts, typed or
  picked in the dialog; a hedged yes does not. A later "no" or "stop" ends it.
- **Short-lived, used once.** It lasts 60 minutes. Each request is spent by the call it allows, and given back if that call
  fails. A hook or git config file stays open to edits until it expires.
- **Recorded.** Each use is an `owner-grant` row in the audit log with the owner's words, the action, the target and who acted.
  There is no other store, and no second approval system.
- **The push hook** sees no transcript: it accepts the row a guard wrote for the same target in the last five minutes.
- **Subagents** use it only when the lead's brief to them holds a line `owner-grant: ACTION TARGET`, and the owner's words are
  still found in the main transcript. A subagent of a subagent gets none.
- **A refusal says what works**: the question to ask the owner, then the same command after their yes.

## What this does not stop

It separates the owner from agents as the harness reports them. It is not a sandbox: an agent's shell runs as the owner, so code
written to get around the guards can edit a transcript, write the audit log through the library (which opens the push hook, not
the guards), or start a session with its markers removed and type into it. That is the limit every guard here already has. The
guards refuse the plain forms. The transcript format is internal to Claude Code. Not verified: how a frame written straight to the
session socket is marked, how a phone message through Remote Control is marked, a question dialog with `askUserQuestionTimeout`
set (its documentation says only options already selected are submitted), and no live session has used a grant yet. Other
harnesses (Codex, local models) give no grant until they record who typed.
