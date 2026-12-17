# Proposal: a self-hosted runner for the required checks (not applied)

Status: proposed, for the owner's decision. Nothing here is applied, and an agent does not apply it: a runner that executes a pull request's
code is a security decision of the owner's (docs/agent-policy.md, section 1), and registering one needs the repository's administration.

## Why

The required checks (`gates`, `gate-node`, `privacy`, `licenses`) run on GitHub-hosted `ubuntu-latest` and queue and run slower than the
owner's own machines: `gates` has a ten-minute limit that the glossary scan nearly fills, and `gate-node` builds the Rust node from a cold cache. A
runner on the owner's Mac would run them in a warm checkout.

## What it risks

A self-hosted runner executes the workflow file and the code of the pull request it runs. On a public repository that means:

- **Pull request code from branches.** `ci.yml` runs on `pull_request` with the pull request's own workflow and tests (docs/github-protection.md,
  "Workflow rules"). On a GitHub-hosted runner that code runs in a fresh virtual machine that is thrown away; on a self-hosted one it runs as the
  runner's user, on the owner's machine, with the owner's disk, network and credentials within reach. Anyone who can open a pull request can run
  code there unless runs from outside collaborators wait for approval (the repository's `fork-pr-contributor-approval` is set to
  `all_external_contributors`, which holds fork pull requests, not branches of the repository an agent can push).
- **Secrets.** The repository holds no secret outside the `release` environment, so a runner job gets none from GitHub. The risk is the machine's
  own: the keychain, `~/.poolhouse`, `~/.ssh`, the `gh` login. A job that reads them is the owner's data gone.
- **Isolation.** Runner jobs share the machine and, unless the runner is ephemeral, each other's files: a job can plant a file the next job's
  checkout or cache reads (the cargo cache of `gate-node` is such a place). The runner does not isolate tests from the real home; `AGENTS.md` asks
  that tests never reach the real home or keystore.
- **A persistent compromise.** A runner that is not ephemeral keeps what a hostile job left.

## What would make it acceptable

1. A dedicated operating-system account that owns nothing else (no `gh` login, no keychain items, no `~/.poolhouse`, no ssh key), or a virtual machine
   restored to a snapshot after every job.
2. An ephemeral runner (`--ephemeral`, one job, then re-registered), so no job sees another's files.
3. Jobs from the repository's own branches only: the runner group is restricted to this repository and the `0.3dev` pull requests, and a pull request
   from a fork never selects it.
4. No `GITHUB_TOKEN` write permission on these jobs (`permissions: contents: read`, already the workflow default) and no `pull_request_target`.
5. Release, signing and the `release` environment stay on GitHub-hosted runners.

## The workflow change the owner could approve

This changes only where the four required jobs run. Labels are the owner's to choose at registration; the example uses `poolhouse-ci`.

```diff
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ gates:
-    runs-on: ubuntu-latest
+    runs-on: [self-hosted, macOS, poolhouse-ci]
     timeout-minutes: 10
@@ gate-node:
-    runs-on: ubuntu-latest
+    runs-on: [self-hosted, macOS, poolhouse-ci]
     timeout-minutes: 45
@@ privacy:
-    runs-on: ubuntu-latest
+    runs-on: [self-hosted, macOS, poolhouse-ci]
@@ licenses:
-    runs-on: ubuntu-latest
+    runs-on: [self-hosted, macOS, poolhouse-ci]
```

The steps need no other change: they install their tools with `pip` and `actions/setup-python`, which a macOS runner supports. The owner would
also have to (the commands are his, run at his terminal; none is run by an agent):

```sh
# register an ephemeral runner for this repository, as the dedicated account
gh api -X POST repos/OWNER/REPO/actions/runners/generate-jitconfig   # with name, runner_group_id and labels: a just-in-time configuration, one job
```

and allow the label in the repository's runner group (Settings, Actions, Runners). `scripts/github-protection` reads no runner setting today, so it
would report nothing; a check that the four jobs, and no other, name the label belongs with the change. Registration and the workflow edit are the
two things this proposal does not do.

## Decision

Needs the owner: whether to run any required check on a self-hosted runner, the account or virtual machine it runs in, its registration, and the
workflow diff above. Until then every required check stays on `ubuntu-latest`.
