# Claude Code instructions

[AGENTS.md](../AGENTS.md) routes to the repository policy; everything here applies in addition to it and only covers
Claude Code. [glossary.md](glossary.md) is the vocabulary and is binding: use its words, never the ones it bans.

## Session start and names

The `SessionStart` hook registers the lead, announces it and puts the inbox in its context; when the hook output is absent, the lead
runs `poolhouse-workspace inbox` before any other work.

## Hooks and settings

`.claude/settings.json` wires `scripts/hooks/claude-bash-guard` before the Bash and Monitor tools (both run a shell command),
`scripts/hooks/claude-edit-guard` before the edit tools and `scripts/hooks/claude-tool-guard` before every tool, which leaves
the first two their tools and reads the rest by the shape of their input (a path is checked as the Read tool's is, a `command` as
Bash's is, and a subagent's command in a tool other than Bash and Monitor is refused); and `claude-session-start`,
`claude-subagent-start` and `claude-subagent-stop` around sessions and subagents. `POOLHOUSE_GUARD=off` turns the soft rules of
the Bash and edit guards off; the hard rules and the tool guard stay.

- The Bash guard refuses the command-line forms of the rules in AGENTS.md: `git add -A`, `.` and `-u`, `git commit -a`, `llama-server`
  by hand, `poolhouse serve up` flags that skip the lease, a push to `main` without the person's approval (docs/agent-policy.md,
  section 1, "The owner's `main`"; `POOLHOUSE_PUSH_MAIN=yes` opens nothing), and a force push, a remote ref deletion, `--all` or `--tags`
  pushes, past any `NAME=value` written in front of the command.
- The edit guard reports, beside the edit as it is made, what docs/agent-policy.md, section 5, "The gates" lists, and lets the
  edit through. It reads the two limits from the checkers. It refuses a write of a protected path, of the person folder, and of a
  file on `main`, judged by the path as named and by the path a link resolves to.
- No hook changes the input of a tool call: a call is allowed as written or refused with the reason. Claude Code reviews the input
  the model wrote, so in the auto permission mode it can deny a call a hook changed and ask for the changed text to be sent
  instead ("PreToolUse `updatedInput` in auto mode" in its hook reference).
- A subagent's Bash and Monitor commands run as the subagent. The Bash hook records who issued each call, and one line that the
  `SessionStart` hook writes into `CLAUDE_ENV_FILE` runs `scripts/hooks/shell_identity.py` in the shell before the command: it sets
  the subagent's board name and native id there and removes the names by which the harness names the session that started it
  (`CLAUDE_CODE_SESSION_ID`, `POOLHOUSE_SESSION_ID`, `POOLHOUSE_SESSION_HARNESS`, `CODEX_THREAD_ID`), so a program that drops the
  subagent's own marker has no identity instead of the lead's. A shell whose caller cannot be told (two callers issued the same
  command in the same folder at once, the shell's text matches no record while a subagent's call waits, or a subagent's record
  is over an hour old) names nobody and says so: a workspace command in it is refused, and the same command sent again is judged
  afresh. A record holds a digest of the command, not its text. A call refused after the hook ran leaves a record no shell
  takes: where such a record would leave a caller in doubt, the result Claude Code wrote in the caller's transcript shows the
  call is over (an error at once, any other result after a minute) and the record is dropped. Shells take records one at a time.
- Each session start replaces that line and the session's exports, in every environment file of the session that holds them,
  so each holds one block. The line picks its interpreter
  when the shell runs from whole paths settled when it was written (the writer, the interpreter it was made from, else
  `/usr/bin/python3`; never the PATH), so an upgrade that removes the writer leaves every shell named. Only a run that
  succeeded and printed answers, and the program prints before it can take a record; where none answers, the shell names
  nobody and says so. A file an earlier version left
  with several blocks is rewritten by the session's next start; Claude Code reads it then, or, after a compaction, once a
  command of the session ends in another directory.
- A command of a subagent that sets one of those names to a value, another session's name or a token is refused (an empty value,
  and the name inside an argument such as a `grep` pattern, are not an assignment).
- **A session whose shells hold no such line** (it began before the line was added, or the harness offered no environment file)
  runs a subagent's commands as the session that started it: what they write, claim or commit is recorded under that session,
  and the hook says so beside a command that acts as a session, with the `--agent` flag that makes a `poolhouse-workspace`
  command the subagent's own. Only a review verdict is refused, and the refusal prints the text that names the subagent's
  shell: the command with that in front runs at once, with nothing asked of the session. A session's shells read the line when
  it starts, resumes or is cleared. Compacting is not counted: a line added then counts only once a shell has run it.
- **A session already running when the line arrives** is given it without a restart: the `SubagentStart` hook appends it to the
  session's environment file when no file holds it. Claude Code 2.1.332 gives that hook no `CLAUDE_ENV_FILE` and caches what it
  read, so the line cannot reach a shell at once: it reads the files again after a `SessionStart`, `Setup`, `CwdChanged` or
  `FileChanged` hook, a change of session, or a command of the session's own shell that ends in another directory (read from the
  program's code, not tried live). No hook can cause one of these without changing a command, so the Bash hook tells the session
  once that `cd docs` names its helpers' shells from then on; no helper waits for it.
- The file's exports of the session's name and id apply only where `POOLHOUSE_SUBAGENT` is unset, so a file that holds two
  different lines cannot hand them back to a helper's shell.
- A review verdict is refused to a subagent there in two places. The hook reads the command's text
  (`scripts/hooks/review_verdicts.py`) for `scripts/lead-review`, `land-review`, `job-review`, `poolhouse job grade`,
  `gh pr review --approve` or `--request-changes` and a status or review written with `gh api`, also as handed to a shell,
  `env -S`, `find -exec`, `git` or a pipe into a shell. Poolhouse's own recorders then ask who runs them, whatever form the
  command took (a script file, a program, the Python library): a board session refuses `land_review` and `job_review`, and
  `poolhouse job grade` refuses, when the text of a shell above the process matches a record the Bash hook kept for a
  subagent whose call that shell may be (`poolhouse.shellcalls`). A session that runs the identical command while a subagent's
  call of it is unfinished is refused too; changing the command's text lifts that.
- The recorders find those records whatever the command's environment says. The hooks keep them in the account's own temporary
  folder as the system names it (macOS, Windows; elsewhere `.cache` in the password database's home), never in `TMPDIR`,
  which a sandbox or a command sets, unless the harness's environment names another with `POOLHOUSE_HOOK_STATE`. A recorder always reads the account's folder, and also the one its own
  environment names; a record counts on a node whose client has held a token on the record's board. So a harness started with
  `POOLHOUSE_HOOK_STATE` (the tests do; no launcher sets it) is covered only while the command leaves that variable alone.
- Past both: a verdict written with `gh` from text the hook cannot read (a script file, a program, a GraphQL mutation in a
  file); a process that takes the harness's shell out from above it (`exec` in place of the shell, or one left running after the
  shell ended) while also hiding the verdict from the text; and a program that reads the session's token and calls the node
  itself. An MCP tool runs as the session whoever calls it, so the tool guard refuses a subagent the one that records a verdict
  (`workspace_job_review`) in every session. A subagent the board named, in a session whose shells name it, is told to record the
  verdict itself with `poolhouse-workspace job-review` in a Bash call; any other is told to hand the review to the session.
- The guards and the line each shell runs load under the Python macOS ships (`/usr/bin/python3`). The hooks that register sessions
  and speak to the board need the package's dependencies, which the `python3` the harness's PATH finds may lack (a newly installed
  Python on Windows has none): `scripts/hooks/find_python.py` runs such a hook again under the first interpreter that has them: the project's own (the checkout's
  `.venv` or `venv`, that of the main checkout for a linked worktree, then the pyenv version `.python-version` names), then the
  installed runtime's (the one `poolhouse.runtime.available()` verifies, asked of the runtime's own interpreter, since a selection is
  kept per Python version). The scripts under `scripts/` that import the package ask the same finder first (`find_python.rerun`), so
  a `python3` without the dependencies runs `poolhouse test` and `scripts/lead-review` as any other does; a script with no
  interpreter to move to fails with its own message. A hook with none says in one line what is missing, records it for
  `claude-hook-failures` and ends with status 0; it installs nothing. The session start hook appends the line before it imports the package,
  so helpers are named even where the rest of that hook fails.
- A shell that finds the line's program gone, or has no Claude Code session id, prints that it runs as the session. On Windows,
  an environment file holding this line gives PowerShell commands none of the file's variables; Bash commands receive them.
- In the primary checkout the Bash guard lets named files be put back (`git restore -- FILE`, `git checkout -- FILE`, and `git clean -f --
  FILE` for an untracked one) when a commit holds exactly what each holds: HEAD, `origin/<dev>` or a local branch. So a stray change is
  saved first (commit a copy on a branch of a sibling worktree) and then put back, by the agent, with nothing lost. `--source` names only HEAD
  or the development branch, and a restore is refused where a file or a link stands where a folder of the name was, or the index holds files
  below the name: git would drop them. A file or link in the way is saved and removed first.
- The guards leave alone what harms nothing outside the worktree: `git checkout` and `git restore` there, `git apply --check`, a
  subagent stopping a task, `gh workflow run` of a workflow that only checks, and a command that only names a protected path:
  `echo` that prints it to no file, pipe, substitution or function, a search pattern, text posted with `gh`, `git`,
  `scripts/lead-review` or the workspace, and `sh`, `bash`, `zsh`, `dash`, `ksh` or `python` code that mentions git's hooks or the
  person folder without reading or writing them (comments, `print` to the terminal, comparisons). Shell code that hands such a
  name on (a loop, `read`, `xargs`, a substitution, a here-string or heredoc), code in another language or another shell and a
  sourced file that names one are still refused, since what they open cannot be told.
- The guards read the text of a command, so they stop the forms their tests list and no more: expansions, `eval`, base64, heredocs
  and a program an agent writes and runs are past them, and the lead's session id can be read from the process environment and the
  harness's files. The closure is the isolated launcher's sandbox (`docs/design-isolated-launcher.md`, L1 to L5; the agent
  sandbox of `docs/agent-sandbox.md` for a harness launched without it). A command or an input too long or too nested to read in
  bounded work is refused.
- Claude Code sets `CLAUDECODE` for every command it runs. `--allow-increase` on the budgets and the `pre-push` hook's agent
  restrictions key on it; a terminal sets nothing.

## Hook failures

Claude Code shows a hook's crash, timeout or bad output to the person only. `claude-hook-failures` (SessionStart,
UserPromptSubmit and PostToolUse) puts them in the context of the agent: the lead hears of all of its session's, a subagent of its
own; `scripts/status` lists the last day's. A hook added to `.claude/settings.json` also gets a case in `tests/test_hook_entries.py`,
which runs it end to end.

## Commit attribution

End git commit messages with the attribution trailer the session's system reminder gives, and end pull request descriptions with the
line it gives.

## Subagents and the Agent tool

The Agent tool's worktree isolation provides the worktree half of a subagent brief; the brief still names the branch. The SubagentStart
hook registers the subagent as its own identity under a board-assigned name and delivers it in the brief; SubagentStop records its done on the board
for the sessions subscribed to it (its parent is, by default) and retires it. A subagent prompt carries the workspace line from AGENTS.md and needs no invite or token. The
`.claude/agents/branch-worker.md` agent is the one-branch worker: it reads AGENTS.md and this file, announces, works in its worktree,
commits named files and reports. The harness confines it to that fresh tree, so `.claude/agents/branch-finisher.md` (no isolation) is
the one for a branch that already has a claimed sibling worktree.

A worker that has delivered its report is stopped at once with TaskStop, and the same goes for a worker that sends a report again. The
lead does not wait for it to exit and does not read a repeat report as new work. The branch and worktree stay; only the agent ends.

## Browsers

Never drive the owner's own browser through the `claude-in-chrome` tools to test this project's pages.
