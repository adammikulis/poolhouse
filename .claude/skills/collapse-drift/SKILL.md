---
name: collapse-drift
description: Find parallel systems (one concept implemented two or more times, values hard-coded across modules that belong in one setting, drifted constants, forwarding shims, duplicate entry points) and files over or near the line limit, then collapse each into one implementation with fundamental refactors, one pull request per concept. Use when the user asks to find duplication or drift, collapse parallel systems, cut lines or entry points, or burn down files over the line limit.
argument-hint: "[area ...]"
allowed-tools: Bash(python3 scripts/drift_scan.py:*)
---

# Collapse parallel systems

The scan, made just now:

!`python3 scripts/drift_scan.py --top 20`

It is a list of leads, not findings: `names` and `similar` count every copy (a helper written fifteen times is one
row of fifteen), and can include helpers that only share a shape; `shims` includes adapters kept on purpose.
`--json` gives every row; `--delta BASE` gives a branch's net lines.

`literals` and `constants` read the tree's inverted index: every name, and each place it is set (`X = 5`, `f(x=5)`,
`def f(x=5)`) with its value. Ask it directly with `--name REGEX` (`--name '^timeout$'` shows how many times a
timeout is set and to which numbers; `--name 'LOOPBACK|HOST'` shows one address defined many ways). A value set in
many places is a setting with no home: it moves to the project's one settings module and every place reads it there.

## 1 Survey

Split the tree into three or four areas that do not overlap (by package, or by the leads above) and send one read-only
Explore agent per area, in one message (Haiku or Sonnet at `medium`, by `docs/claude-subagents.md`). Brief each with:
the goal (two or more implementations of one concept to collapse into one), the area's paths, the scan's rows for it,
and the report shape: concept, each implementation with file and line, the real behavioural difference against plain
drift, caller counts from grep, the survivor, what is deleted, lines saved. For files at or over the limit, ask what
would shrink them for real (a shared fixture, a table, one wrapper for two operations that differ by one step, a parametrized test); a
split that only moves lines is not an answer. Ask for dead code and shims too.

## 2 Verify and decide

Check each claim that would delete code with one grep for its callers before you plan on it. Then sort what is left:

- **Drift**: one survivor is plainly right. Collapse it without asking.
- **Settings**: the same host, path, environment name or tuning number written in many modules. Give it one named
  home and make each place read it; group numbers by what they mean (a quick local call, a network fetch, a build),
  not by their value, and keep a place's own number only where it differs for a reason it can name.
- **Meaning**: the copies disagree on behaviour (which processes count as old, which statuses retry). Ask the owner
  with AskUserQuestion, one question per choice, recommended option first.
- **Large**: a whole generated layer nothing reads, or a second stack for one feature. Ask the owner whether it goes.

**One name survives, and nothing of the other.** A collapse leaves no thin pointer, forwarding script or function, stub
command that runs the survivor, alias (warning or silent), re-export or compatibility path. Pick the survivor, change every
reference in the same pull request (code, tests, docs, hooks, CI, briefs, messages) and delete the other name. If the
loser would only forward, it goes; if it does something of its own, that part moves into the survivor. The scan's
`shims` rows are this rule's leads.

Protections are merged, never weakened: when two copies of a check differ, the survivor keeps the stricter one, and the
pull request says which.

## 3 Slice

One pull request per concept, so each review reads one idea. Put slices into waves that touch no common file; a
slice that builds on another's primitive waits a wave. Primitives go first (processes, HTTP, locks, the test kit),
then the systems on them (serving, jobs, routes), then deletions and the gate. Give the files over the limit to the
slice whose collapse shrinks them; what is left is a slice of its own (tests by area, Rust by crate).

## 4 Run

Each slice is a `branch-worker` in its own worktree, with model and effort from `docs/claude-subagents.md` (protocol,
security or cross-module work at `xhigh`, with a second review for security). Every brief says: one implementation;
update every caller in the same pull request; no thin pointers, wrappers, forwarding scripts, aliases, re-exports or
compatibility paths, and the old name is deleted; delete the tests of deleted
code and keep those of kept behaviour; budgets only fall; affected tests through `poolhouse test`; report the net
from `scripts/drift_scan.py --delta origin/<development branch>`. Review each with `scripts/lead-review` and merge on
green; then rebase the next wave. After each wave, prove it live on the installed setup.

## 5 Lock it in

When the files over the limit are under it, widen `scripts/gates/deep_files.py` to the new roots in the same change
that brings the last one under, so the gate never lands red. End by running the scan again and report the before and
after: lines, files over and near the limit, console scripts, and the rows that remain with the reason each stays.
