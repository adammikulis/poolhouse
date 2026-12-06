---
name: close-work
description: Close your own work or clean up a finished worktree. Run it last, before the final report, in any task that edited a worktree, and when the user asks for worktrees or branches to be cleaned up.
---

# Close work

Run this from the worktree you worked in, after your commit is pushed and its pull request is open:

```sh
scripts/close-work
```

For another finished worktree, name it: `scripts/close-work PATH`.

The command does the whole close: affected tests and the gate, what is still open, test processes and build output, claims,
the tree and its landed branches. Do none of that by hand. Fix what it reports as failed or open, run it again, and put its
`open:` lines in your final report. Exit 0: nothing is open. 1: a check failed. 3: something is open. docs/worktrees.md says
what it removes and when.
