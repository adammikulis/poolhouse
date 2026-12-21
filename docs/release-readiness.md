# Release readiness (0.3.0)

The bar for 0.3.0 is **core flows proven**: the steps below, in order. The state column is what was checked at `0.3dev`
commit `1276b63c8`. The work is listed in [HANDOFF.md](../HANDOFF.md), section 0. A row is done when the proof named in
it exists; a passing test alone is not live proof.

## The bar

| Step | Required | State | How checked |
| --- | --- | --- | --- |
| 1 | Ready work is merged | Open: #290 (updates), #318 (CI), #319 (leftover processes), #268 (draft, WSL pool check) | `gh pr list --base 0.3dev` |
| 2 | The one-job rename is finished ([design-job-rename.md](design-job-rename.md)) | Only step J0 is in. No `integration/jobs` branch; five classes named `Job`; 4,843 retired words | `git ls-remote --heads origin`; `grep -rn "class Job" src/poolhouse`; `budgets.json` |
| 3 | The core flows work live on Mac and Windows (the WSL runtime) | See [Core flows](#core-flows) | |
| 4 | The full suites and the installers pass, with an upgrade over v0.2.1 | See [Suites and installers](#suites-and-installers) | |
| 5 | The release signing key exists and GitHub protection is applied (owner approval) | `RELEASE_KEY` is empty. The server differs from the target in 12 places; the files in the tree in none | `src/poolhouse/fleet/signing.py`; `scripts/github-protection --check`, `--check --local` |
| 6 | `0.3dev` is promoted to `main` (owner approval) | Waits for steps 1 to 5 | [release.md](release.md), [person-delegation.md](person-delegation.md) |

## Core flows

| Flow | State | How checked |
| --- | --- | --- |
| Updates need nothing from a person | #290 is open; no live proof on Mac or Windows | `gh pr view 290` |
| The local model takes a task, runs its tests and delivers | Agents run without a sandbox; no live proof recorded | reading `src/poolhouse/guard/unboxed.py` |
| A session on one device uses a model on another | Not built: a harness refuses a model server that is not on a loopback address | `check_on` in `src/poolhouse/isolation/gate.py` |
| App chat from the phone against a pool model | The daemon's chat lists other members' models; not tried from a phone | reading `src/poolhouse/fleet/chat_routes.py` |
| Tests run across two devices | The code is merged (#191); no live run recorded | `gh pr view 191` |
| Daily checks answer, one fails when made to, a Cancel stays cancelled | Six checks are defined; no live answers recorded | reading `src/poolhouse/daily_checks.py` |
| An ordinary test run signals no process outside itself | Not proven: the daily helper check does not cover a test run | `kill_helper` in `src/poolhouse/schedule/checks.py` |

## Suites and installers

| Check | State | How checked |
| --- | --- | --- |
| Full suite on `0.3dev` | No run at this commit: a push runs `gates`, `gate-node`, `privacy` and `licenses`, which pass | `gh run view 48683144271` |
| Nightly full run (on `main`) | Fails: test shards, Windows installer, `gates`, real-model job | `gh run view 48634666323` |
| Release dry run and pool check (nightly, on `main`) | Fail | `gh run list --workflow release-dry-run.yml`, `--workflow pool-check.yml` |
| Upgrade over v0.2.1 | `release-dry-run.yml` installs v0.2.1 and upgrades it, headless (macOS, Windows) and app (macOS) pass; the Windows app fails for a reason that is not the upgrade (see HANDOFF.md, Windows app window) | `gh run view 50681511744` |

## Not in 0.3.0

Everything outside the bar above, including:

- founding a pool from the phone;
- the further governance slices (recovery, reissue and copy defence, many pools on a device, check words);
- the Android app;
- guest access;
- Tailscale;
- native Windows, without WSL;
- the macOS signing certificate.

Security limits of what ships are in [SECURITY.md](../SECURITY.md) and [security.md](security.md).
