# Installing

One script per platform, four modes. Re-running any of them upgrades in place.

**From ml-stack 0.2.1** (the earlier name of Poolhouse): run the script, or download the app and open it. The old install is removed
with no command from you: its start at login, daemon, commands, app, program folders and pool state. Models, measurements, training
outputs, files pushed to the machine and a source checkout stay. A headless install that started at login still does. While the old
install runs a job or a model server nothing is removed and no work is ended; the next start of Poolhouse removes it. On Windows it is
removed once the WSL runtime Poolhouse needs ([windows-runtime.md](windows-runtime.md)) is ready. Nothing is converted: found a new
pool. The old app's own update check cannot install Poolhouse.

**macOS and Linux:**

```
curl -fsSL https://raw.githubusercontent.com/adammikulis/poolhouse/main/packaging/install.sh | sh
curl -fsSL https://raw.githubusercontent.com/adammikulis/poolhouse/main/packaging/install.sh | sh -s -- --headless
curl -fsSL https://raw.githubusercontent.com/adammikulis/poolhouse/main/packaging/install.sh | sh -s -- --dev
curl -fsSL https://raw.githubusercontent.com/adammikulis/poolhouse/main/packaging/install.sh | sudo sh -s -- --system
```

**Windows**, in PowerShell. `iex` runs a piped script with no arguments, so the mode is an
environment variable rather than a scriptblock incantation:

```
irm https://raw.githubusercontent.com/adammikulis/poolhouse/main/packaging/install.ps1 | iex
$env:POOLHOUSE_MODE="headless"; irm https://raw.githubusercontent.com/adammikulis/poolhouse/main/packaging/install.ps1 | iex
$env:POOLHOUSE_MODE="dev";      irm https://raw.githubusercontent.com/adammikulis/poolhouse/main/packaging/install.ps1 | iex
$env:POOLHOUSE_MODE="system";   irm https://raw.githubusercontent.com/adammikulis/poolhouse/main/packaging/install.ps1 | iex   # as administrator
```

| | what it installs | what it downloads | how it updates itself |
|---|---|---|---|
| **the app** (default) | the release zip for this machine, and a window | nothing, until you click: the first-run screen shows the models that fit, gemma-4-E2B suggested (2.6G, ~1.5s a question) beside E4B (4.4G, ~3s) and Flash-Next (104G, ~27s), the ones too big for the room greyed out | the newest published release, replacing the whole install — daemon, CLI and window — then restarting |
| `--headless` | a venv under `~/.poolhouse` (Windows: `%LOCALAPPDATA%\poolhouse`), console scripts on PATH, no window | `--models auto`: the best measured model this machine has room for, unless `POOLHOUSE_MODELS=none` | releases, the same way — or `main`, if you installed from `main` |
| `--dev` | a git checkout with `pip install -e .` | the same as headless | follows `main`: pulls, reinstalls if the packaging moved, restarts |
| `--system` | `--headless`, plus a service that starts at boot with nobody logged in. Needs `sudo` / an administrator | the same as headless | the same as headless |

**Per user or per machine.** The first three need no administrator and the daemon runs
while you are logged in; the fourth is per machine:

| | per user (app, headless, dev) | per machine (`--system`) |
|---|---|---|
| rights | none | `sudo`, or PowerShell as administrator |
| runs | while you are logged in | at boot, before anyone logs in |
| as | you | still you — see below |
| the Windows firewall | one approval prompt, once | the same, in the same step |
| the macOS firewall and Local Network prompts | name "Poolhouse" (never python3.13), asked once; the answer belongs to Poolhouse alone | the same |
| the macOS wired limit | `sudo` once, offered by the app's first run and by `poolhouse-setup` | applied in the same step, since it already has the rights |
| the model cache | yours, `~/.cache/huggingface` | **the same one.** One cache per machine, shared, never duplicated |

That last row is why `--system` installs the service to run **as the account that ran it**
(a LaunchDaemon with `UserName`, a systemd unit with `User=`, a Scheduled Task with `/RU`)
rather than as root or SYSTEM. A service under another account would have its own empty
`~/.cache/huggingface` and download every model a second time; running as you, it opens the
one that is already there, in place, and nothing is copied, linked or fetched twice. If you
do point it at another account, the installer lists the models you have with their sizes and
says they would be downloaded again; `--adopt-cache` *moves* the cache to the shared path and
leaves a symlink behind, so your own tools keep working and every file still exists once.
Declining leaves your cache alone. It never copies.

That cache is also where Poolhouse puts what it downloads. `poolhouse-models pull`, `fetch`, `snapshot`
and serving an `hf:` reference write the layout `huggingface_hub` writes (`models--owner--repo/blobs`,
`snapshots/<commit>`, `refs`) into whichever folder `HF_HUB_CACHE`, `HF_HOME` or `XDG_CACHE_HOME` names,
so `hf`, transformers and Poolhouse share one copy.

Everything Poolhouse keeps for itself is under `~/.poolhouse`: the measured records, the runs
store, the llama.cpp builds it made, the record of which model servers are running, and how
much of this machine it may take. `POOLHOUSE_HOME` moves the lot somewhere else -- a second
disk, a shared volume -- and each of `POOLHOUSE_BENCH_HOME`, `POOLHOUSE_INGEST_HOME`,
`POOLHOUSE_JOBS_HOME`, `POOLHOUSE_TRAIN_HOME`, `POOLHOUSE_FIT_FILE`, `POOLHOUSE_PROFILES_FILE` and
`POOLHOUSE_LIMITS_FILE` moves one corner of it on its own. What can be fetched or rebuilt --
downloads, one directory per long command's logs -- lives under `~/.cache/poolhouse`, which
`POOLHOUSE_CACHE` moves and which is safe to delete.

Unattended, for a machine you are setting up from a script: `POOLHOUSE_NAME`,
`POOLHOUSE_MODE`, `POOLHOUSE_MODELS`,
`POOLHOUSE_ADOPT_CACHE`, `POOLHOUSE_REF` answer every prompt, and a machine with no terminal
is never prompted at all. `POOLHOUSE_OFFLINE_ZIP` and `POOLHOUSE_OFFLINE_MODELS` install from
local files and skip every network step; `POOLHOUSE_OFFLINE_WHEELS` names the directory the
extras are installed from -- `python packaging/build.py --wheelhouse` fills one, and a
`wheels` directory beside the zip is taken without being named. Without it the machine
gets Poolhouse and none of its extras, and the install says which parts those are. `--uninstall` takes it off and leaves the model
cache where it is.

For an owned local telemetry source checkout, build its wheel explicitly:

```sh
python packaging/build.py --metal-smi-source /path/to/metal-smi --wheelhouse
```

The builder snapshots the source into a temporary directory, builds without dependency
wheels, and validates that its metadata provides `metal-smi>=1.1.0`. The source checkout,
including uncommitted changes, stays untouched. The validated wheel lands beside the
Poolhouse wheel in `dist/` and is included in a standalone bundle. Dependency wheelhouse
resolution searches both `dist/` and `dist/wheels/`; rebuilding Poolhouse preserves owned
and dependency wheels. A source option is explicit, with no machine-specific path or
unpublished remote reference embedded in Poolhouse's dependency metadata.

Until `metal-smi>=1.1.0` is published on the public package index, a macOS
`python packaging/build.py --bundle` with no such wheel in `dist/` builds an app that reads no
GPU telemetry and says so, and a generic macOS `pip install 'poolhouse[all]'` cannot resolve
telemetry from that index alone. Use the
validated local wheel or a bundle containing it, for example
`python -m pip install --find-links dist '.[telemetry]'` from the source checkout. This
build option creates local install artifacts; it does not publish or commit either project.

Past the install, every step is a Poolhouse command rather than shell -- `poolhouse-setup`
(what this machine can do), `poolhouse-serve build` (llama.cpp), `poolhouse-models fetch`
(into the one cache, every download checked against its sha256), `poolhouse-traind
--persist`, and `poolhouse-doctor` at the end, whose lines it prints.

**Or download it yourself** from the [latest release](https://github.com/adammikulis/poolhouse/releases/latest):

| | |
|---|---|
| macOS | `poolhouse-macos-arm64-<version>.zip` — Apple silicon (M1 or later) |
| Windows | `poolhouse-windows-x86_64-<version>.zip` |
| Linux | `poolhouse-linux-x86_64-<version>.zip` |

Each download holds the app and `poolhouse-headless`, for a machine with no screen — the
same daemon, serving the interface to a browser on your network.

On macOS the graph store needs **macOS 15 or newer**: its engine publishes wheels from that
release on, so an older Mac has none to install and tries to compile it instead.
`python -m poolhouse.installed` names it, and so does the installer's own `what came with it`
step. The graph engine is a base dependency, so a standard installation needs macOS 15
or newer.

![Setting up a machine](images/setup.jpg)

Do the same on every machine you want to train with, then join each to the pool with its join code
(docs/fleet.md, "Joining a pool").

**On Windows** the same daemon runs, with the handful of things Windows does differently
decided in one place (`poolhouse/platform.py`): a job gets its own process group and is
stopped with a `CTRL_BREAK_EVENT` it can catch as `SIGBREAK`, the one-runner lock is
`msvcrt.locking` where POSIX has `flock`, the daemon token is made private with `icacls`
where `chmod 600` would only flip the read-only bit, and `poolhouse-traind --persist`
registers a Scheduled Task at logon (`com.poolhouse.traind.login`) the way `poolhouse-serve
build --persist` registers its weekly refresh. `--system` registers a second one
(`com.poolhouse.traind.system`) at `ONSTART` instead, so the machine is a device before anyone
logs in -- with `/RU <you>` rather than `/RU SYSTEM`, because SYSTEM has its own profile and
would download every model again into an empty cache. It is a Scheduled Task rather than a
real service because a service needs a wrapper to hold a long-lived Python process, while a
startup task is one line and survives a reboot either way. Two things a Windows machine needs that the
others do not: llama.cpp comes from `poolhouse-serve build --from release` (a release zip,
since most Windows installs have no compiler), and **Windows Defender Firewall blocks the
daemon's TCP 8770 inbound by default**, so `poolhouse-pool members` on
another machine sees nothing until, in a prompt opened as administrator:

```
netsh advfirewall firewall add rule name="Poolhouse" dir=in action=allow profile=private protocol=TCP localport=8770
```

`poolhouse-setup` prints that line as a finding until the rule exists. The first time on a
new Windows machine, in this order, each of which should say what follows it:
`pip install -e .` (an editable install, so `poolhouse-traind` is on PATH);
`poolhouse-setup` (the firewall finding, `!` until the rule is added, then `ok`);
`poolhouse-doctor` (the checkout and hooks);
`poolhouse-serve build --from release` ("current -> ...\builds\bNNNN" after "verifying");
`poolhouse-traind --persist` ("installed to start at login", then a `traind.log` under
`~\.poolhouse` that begins `poolhouse traind on http://0.0.0.0:8770`);
`poolhouse-pool members` from another machine (the Windows box listed with its GPU). `ci.yml`'s
`windows` job runs `install.ps1 -Headless` end to end on a Windows runner -- a venv under a
scratch prefix, the console scripts on its own PATH, then `-Uninstall` taking the venv away
again -- against a wheel built in the same job, with no model and no network.

**If you write Python**, on 3.12 and later (developed and tested on 3.13):

```
pip install git+https://github.com/adammikulis/poolhouse
pip install "poolhouse[train] @ git+https://github.com/adammikulis/poolhouse"
pip install "poolhouse[all] @ git+https://github.com/adammikulis/poolhouse"
```

The base install includes cryptography, Ladybug (the native graph engine), packaging,
and psutil, plus pywin32 on Windows. `[train]` adds numpy and safetensors.
`[all]` installs a curated set of features; it does not include every optional extra.
The installers and every installed runtime ask for the full-install extras in
`poolhouse.installed.STANDARD`, among them `claude`: the Claude Agent SDK, which bundles the
Claude Code binary (about 170 MB per platform wheel, MIT for the SDK, the binary under
Anthropic's terms) that `poolhouse job` and `poolhouse.harness.session` drive, so a
local agent job needs no install step. If an install lacks it, the command reports a
defective install and names no `pip install` to run.
See [the dependency list](../pyproject.toml) for the extras each feature needs. Every
[release](https://github.com/adammikulis/poolhouse/releases/latest) carries the same wheel,
for a machine with no git: `pip install ./poolhouse-<version>-py3-none-any.whl`.

Building from source needs `pip install build`, then:

```
python packaging/build.py            # wheels into dist/
python packaging/build.py --bundle   # and the app for this platform (needs Rust, node)
```

## Starting at login and keeping the runtime current

Units that start Poolhouse for you are prepared by a command anyone (or any agent) can run and
installed with one command it prints. Nothing writes to `~/Library/LaunchAgents`,
`~/.config/systemd/user` or a system directory until that command runs.

```
python -m poolhouse.fleet.autostart prepare --launchers <launcher directory> --role pool-daemon --role runtime-ensure
python -m poolhouse.fleet.autostart install --manifest <the path prepare printed>
```

`prepare` takes `--launchers DIR`, the directory `poolhouse runtime ensure --launchers` keeps
its stable launchers in, and `--system` to stage the system-wide location instead of your own. It writes the unit files and a
`manifest.json` under `~/.poolhouse/autostart/staging/`. The manifest holds the Poolhouse version, the role, platform, destination path (one of a fixed set of locations), the
sha256 of each unit, the exec argv (the launcher's absolute path and its options, never a shell
string), a path-only environment, the working directory, the restart policy, the log paths, who
prepared it, the device it is for and a 24-hour expiry.

`install` is decided at once by the `autostart.install` gate (nothing is typed or confirmed),
shows what it will do, then refuses unless the
manifest has not expired, was prepared for this device, names a launcher the runtime tooling
wrote (not a checkout, not an editable install), and every staged unit still has the recorded
hash and is what `prepare` would write today. It backs up each file it replaces, writes the unit,
loads it, checks that it is loaded and that the daemon answers its health probe, records the
install in the authority audit log, and prints the command that undoes it:

```
python -m poolhouse.fleet.autostart rollback
```

`--system` installs to `/Library/LaunchDaemons` or `/etc/systemd/system` through the operating
system's own administrator prompt. Poolhouse never sees the password and never writes a `sudoers`
rule. The unit still runs as you.

`python -m poolhouse.fleet.autostart status` (also `verify`, which exits 1 unless current) prints
`autostart: current | stale | missing | drifted | not-prepared`. `poolhouse-workspace status` and
the device report carry the same word. *stale* means a newer preparation differs from what is
installed; *drifted* means a unit was edited or removed, the launcher is missing or no longer
a runtime launcher, or the service manager does not hold the unit.

| Role | Runs | Restart |
|---|---|---|
| `pool-daemon` | the daemon, at login | restart on failure, 30 s apart, at most five starts in five minutes (systemd), a throttle interval (launchd), a retry count (Windows) |
| `runtime-ensure` | `poolhouse runtime ensure` at load and hourly, with no agent identity in its environment | a schedule, not a resident process |
| `llama-cpp-ensure` | `poolhouse-serve llama-cpp ensure` at load and daily (optional; see [llama-cpp-tracking.md](llama-cpp-tracking.md)) | a schedule, not a resident process |

The daemon holds a per-root lock, so a second start exits instead of competing, and rotates the
log files under `~/.poolhouse/autostart/logs` when one passes 5 MiB (three copies kept; systemd
units log to the log instead). A unit points at the launcher path, whose contents `ensure`
switches atomically when it selects a new runtime, so a runtime upgrade needs no reinstall.
The units carry no tokens and no secrets, and there is no unit for landing work: landing needs
an agent identity (claims, board posts, push rules), so it stays in an agent session.

`runtime-ensure` runs `poolhouse runtime ensure` as no agent: it takes the build lock only,
claims nothing and posts nothing to the board (see *Following the source checkout*). It needs
the checkout a first `ensure` recorded, and `prepare` refuses a role whose
`poolhouse` launcher is not there.

Checking a reboot is manual, because a test cannot reboot a machine:

1. `prepare`, `install`, then `status` prints `autostart: current`.
2. Reboot, log in, wait a minute. `status` prints `autostart: current` and
   `poolhouse-pool members` from another machine lists this one.
3. Kill the daemon process: it returns within the restart interval; kill it six times in
   five minutes and the manager stops restarting it (systemd), which `status` shows as drifted.
4. Edit the unit file: `status` prints `drifted`. `rollback` restores the file it replaced.
5. Linux only: with the user unit installed, `loginctl show-user $USER -p Linger` says
   `Linger=yes`, so the unit starts at boot before you log in.
6. macOS and Windows: let a log pass 5 MiB and confirm it is copied aside and emptied.

Everything is adjustable later:

![Settings](images/settings.jpg)


## Staying in sync

`scripts/sync-dev` fetches `origin` and fast-forwards the checkout, and does nothing else: it moves only when the current branch is the development branch (`POOLHOUSE_DEV_BRANCH`, else `DEFAULT` in `src/poolhouse/devbranch.py`), the working tree is clean and the merge is `--ff-only`. Otherwise it prints one line saying why and exits 0. It never stashes, resets or merges a changed tree. A pull never builds or updates the installed runtime.

**VS Code.** The tracked `.vscode/settings.json` turns on `git.autofetch` (every 120 seconds), `git.pruneOnFetch` and no sync confirmation. `.vscode/tasks.json` holds the `sync-dev` task, which runs when the folder opens and then every 5 minutes with no panel. VS Code asks once to allow automatic tasks in the folder; allow it. On Windows run it in WSL.

**A headless device.** Run the script from the checkout every few minutes.

```
*/5 * * * * cd /path/to/poolhouse && ./scripts/sync-dev >> ~/.poolhouse-sync.log 2>&1      # cron
```

For systemd, a user service with `WorkingDirectory=/path/to/poolhouse` and `ExecStart=/path/to/poolhouse/scripts/sync-dev`, started by a timer with `OnUnitActiveSec=5min`. For launchd, a LaunchAgent with `WorkingDirectory`, `ProgramArguments` of the script and `StartInterval` 300.


## Following the source checkout

`poolhouse runtime` keeps the installed runtime on the commit a source checkout's development branch is on. Each runtime is its own tree, `~/.poolhouse/runtimes/<platform>/<commit>/<id>`, built from `git archive <commit>` with the extras a full install asks for and never changed afterwards. Console launchers (`poolhouse-workspace` and the rest) are small files that exec the selected tree's interpreter with `-I`.

The deploy has two layers. The local layer (`runtime_deploy`, `runtime_bridges`, `runtime_trust`, `runtime_source`, `runtime_git`, `runtime_store`, `runtime_launchers`) takes a plan and builds, verifies and selects it; it knows no session, board, authority or node, and its one lock is the OS lock `deploy.lock`. The boundary (`runtime_cli`) attributes each command to its caller in the activity log, tells the board on a best-effort basis, moves the node onto the new runtime and builds the review an unmerged deploy needs. `tests/test_runtime_layering.py` fails when the local layer imports the board, the authority registry, coordination, a session or the node. A fresh machine therefore installs and updates with no person at a terminal, no registered agent session and no running node; the break-it pass is [runtime-deploy-attack.md](runtime-deploy-attack.md).

```
poolhouse runtime ensure [--checkout PATH] [--launchers DIR] [--ref REF] [--force] [--allow-unmerged --review-branch BRANCH] [--background] [--agent NAME]
poolhouse runtime status [--json]
poolhouse runtime rollback [--to COMMIT]
```

The first `ensure` records `--checkout`. Commands live in Poolhouse's state `bin` directory; owned Poolhouse command files in the account's `.local/bin` route there. A deployment writes only those shared command files that need changing, and leaves valid command files untouched. The commands follow the verified selected runtime. `--launchers DIR` names an explicit alternative directory without changing shared command files. `ensure` of a published tip needs no agent and no session, and neither does `rollback` from a process no agent started: the command is attributed to the agent the node authenticates for the process and posts to its board, and with none (no agent, or one the node does not know) it is attributed to its caller and posts nothing. A `rollback` from a process an agent started needs that authenticated session. `status` needs none and writes nothing. `ensure` does nothing when the selection already names the commit. Otherwise it takes the build lock `deploy.lock` (a foreground `ensure` waits for a build that is already running, a background one exits), and under it:

1. builds the commit into a new tree beside the old ones;
2. smokes it: the package imports under `-I`, its stamped commit equals the commit, `poolhouse-workspace --help` runs through freshly written launchers, and `claude-session-start`, `claude-session-end`, `claude-subagent-start` and `claude-subagent-stop` from that commit run against a temporary home and state root;
3. rewrites every launcher, all of them or none, then publishes `selected.json`. Windows refuses to overwrite the file of a running program (the host is `poolhouse-traind.exe`), so there the old launcher is renamed aside and deleted by a later deploy once nothing runs it.

A failed build or smoke removes the new tree, records the failure and leaves the previous runtime selected. Nothing waits for agents, jobs or models: running processes keep executing the tree they started from, and only new invocations see the new one. The daemon restarts onto the selected runtime at its own idle boundary (no job, no measurement, no busy model server). Every `ensure` also asks the service manager to start an installed host that is not running, and `restart-host` starts one and waits for it to answer.

**The checkout's own environments.** A copy of Poolhouse installed into the recorded checkout's `.venv` or `venv` stays at the commit it was built from. An `ensure` that was not refused, whether or not its build succeeded, replaces such a copy while the checkout's HEAD is a published commit and, for a process an agent started, while `runtime.deploy` is not held back; the build a background `ensure` starts leaves this to the command that started it. The `ensure` process writes the editable install itself (a path file naming `src`, and metadata read from the published commit's `pyproject.toml`) and removes the copy: no build backend, environment interpreter or installer runs, and no dependency is installed. Commands the copy installed stay; a command added since needs an install. An environment in which git tracks a file, or with a link anywhere from its folder down to `site-packages`, is left alone, as are global environments, other projects and managed environments. Each copy replaced or left is one line and one activity record, and changes nothing else about the result; with no copy nothing is printed.

**Recovery.** A launcher whose tree is missing, has no importable `poolhouse`, or is marked `rejected` runs the newest verified runtime instead; with none left it starts `ensure` from the recorded source checkout (a valid checkout only, at most once a minute, output in `ensure.log`). The launcher prefers the tree `selected.json` names and skips the commit a rollback holds. `ensure` replaces a selection that does not verify with the newest verified fallback, then builds the commit. `packaging/runtime-floor` holds one integer; a runtime records the integer its own source held, and a runtime below the checkout's integer is replaced and marked `rejected`. Raising the integer is how a change retires older runtimes. A rollback hold never blocks recovery of a broken selection. Only trees this command created (a `created.json` naming `poolhouse-runtime`) are ever selected as a fallback, rejected or deleted; trees another tool made in the same directory are left alone and `status` lists them with their size and whether a process is inside. A selection that points at such a tree has epoch 0, so the first `ensure` replaces it. A failed build is recorded and shown by `status`; the next `ensure` builds the commit again. The newest three of its verified trees besides the selected one are kept; the rest are deleted unless a live process runs from or has its working directory in them.

**Triggers.** Normal Git hooks, session notifications and primary-checkout synchronization never build or update installed software. Runtime updates run through explicit `poolhouse runtime ensure` or the configured product updater and service lifecycle. `ensure --background` returns within six seconds and builds in a detached process that follows the tip: when the build ends it looks at the tip again and builds the newest, so a burst of merges is built at most twice and no clock decides when a build starts; one that finds a build running exits. A background `ensure` that fires before the push has reached `origin` finds a tip the local development branch holds and `origin` does not; it builds nothing and says so, and the refresh that follows the push builds it. A commit that is not on the development branch is refused. A build waits up to `--boundary-wait` seconds (default 5, at most 10) for another cutover, a node replacement or a landing to leave the boundary before it takes the deploy lock, and the node replacement waits the same; the cutover itself refuses a held boundary at once. A refusal shows the text the holder wrote in the lock file.

**Which commits.** A deploy builds only the tip of the development branch in the recorded primary checkout, or a commit that is an ancestor of it. The primary checkout is the main worktree of the repository the first `ensure` recorded; `--checkout` naming a worktree of that repository is a source of objects and nothing more, and naming another repository is refused to a process an agent started; a process no agent started may name it. On a machine with no recorded repository the first one named is recorded, by whatever process runs `ensure`: that is the install. The epoch floor is read at the development branch tip, never at the commit being built. `--allow-unmerged` accepts a full source commit SHA from a live lead agent while both `runtime.deploy` and `runtime.deploy-unmerged` are delegated. The agent supplies `--review-branch` naming the branch whose exact commit an independent reviewer accepted on the source project; admission rechecks that decision and the unchanged branch at selection and node replacement. The operation stays in the foreground. A process no agent started deploys an unmerged commit directly, with no approval. A process started by an agent ignores `POOLHOUSE_HOME`, `POOLHOUSE_CACHE` and the per-name state variables, and says so. Every `ensure`, `rollback` and `restart-host`, including a refused one, appends a `runtime.deploy` record to the activity log with the commit, the command, the agent and who ran it: `person`, `agent` or `unattended`.

**Rollback.** `rollback` selects the newest earlier verified runtime (or `--to`), rewrites the launchers and holds the commit it left; `ensure` skips a held commit until the branch moves, or with `--force`.

**Board.** A failed build or recovery posts `blocked` with the `poolhouse-doctor hooks` diagnostic id, as the live lead agent the node authenticates for the process (a name `--agent` or `POOLHOUSE_WORKSPACE_AGENT` supplies is checked against it, never taken on trust) when the board knows it; a switch to a new build posts nothing, and a board that does not answer changes nothing about the deploy. Each agent's device profile carries the commit of the runtime it runs.

**Who may deploy.** Any process of the user may run `ensure` of a published tip and `restart-host`: a person, an installer, a launcher, a login unit, CI, an agent with or without a session. They are attributed and audited and never refused for lack of a person, a lead agent or a session. `rollback` is the same for a process no agent started; a process an agent started needs the node to authenticate its session as a live lead (its session is registered again from its native session id first), and a process that cannot is refused and audited as refused. `ensure --allow-unmerged` needs the same session and an exact independent approval. What a deploy may select is decided by admission, not by the caller: a published ancestor of the development branch of the recorded repository, an epoch at or above the floor, a runtime that verifies, and for an unmerged commit an exact independent approval. `pin` and `unpin` keep the `runtime.deploy` authority gate: a lead agent passes while the owner has it delegated, which the Dev preset does and `poolhouse-workspace authority preset prod` takes back (`authority set person runtime.deploy` revokes it alone, `authority show` says which); the gate also stands in front of `--allow-unmerged` (with `runtime.deploy-unmerged`) and in front of nothing else, so holding it back does not stop an agent from `ensure` of a published tip, `restart-host` or naming the first source repository. `ensure --background` is as ungated as the foreground command; normal session and Git hooks do not request runtime updates.

**The app's host.** The daemon Poolhouse starts is the bundled `poolhouse-headless`, a frozen binary whose code is whatever was built into the app. It does not stay there: at start it checks the runtime `ensure` selected, verifies it, and replaces itself (`execve`, so the app keeps the same process id and its quit path still stops it) with that runtime's interpreter running the same launcher, with the same `--port` and `--root`. With no verified selected runtime it carries on as the bundle. The seam is the sidecar and not the Rust launcher so that the selection is verified by one implementation (`poolhouse.runtime.verify`: isolated import, stamped commit, platform) and an older app that has the seam follows without being rebuilt. A host that is already running follows a new selection by itself: each minute it looks, and when no request is being answered, no job runs or waits, no setup or download is under way, no benchmark measures and no model server is busy or silent on its `/slots` probe, it replaces itself through the job-preserving restart below (a model server that is loaded and idle does not hold it back: it keeps running with the flags it has, and the daemon hands each one it serves to its successor, which holds it again, so it still ends when the app does). Until then it says what it waits for: `poolhouse runtime status` and the end of `poolhouse runtime ensure` carry a `host` line (`host         7e4a95b on port 8770; moves to 8c7c4de when nothing is running: a job is running`) and `/health` carries it as `following`. Nobody is asked to restart it. `poolhouse runtime restart-host [--port 8770] [--root DIR] [--within SECONDS] [--force]` does the same at once, with no wait for idle: it finds the host on the port, does nothing if it already reports the selected commit, and otherwise runs `poolhouse --restart` from the selected runtime, which asks the old host through its launcher control to stop at the job-preserving boundary (the requests in flight finished, however long they take, with new ones refused meanwhile; jobs checkpointed, stores closed, the models it serves handed over) and starts the new one on the same port and root. That `poolhouse --restart` is detached: ending `restart-host`, or `--within` running out, leaves the restart waiting; stopping the `poolhouse --restart` process itself calls it off, and the old host goes on. `restart-host` waits until the host reports the selected commit. It never signals a process, so a store writer is never killed; a host that predates the launcher control is refused with the reason and left running (quit and reopen Poolhouse once, after which every deploy restarts it by itself). The window keeps its address; the replacement is started outside the app, so quitting Poolhouse leaves it running and the next launch finds it healthy. When this home installed the daemon's login unit (`autostart` apply, the `pool-daemon` role in its ledger) and the host is one that unit started (port 8770, the app's state root, launched by the unit with exactly the options the unit's recorded argv names, the port and any `--slots`, `--label` or `--report`: a host started by hand, with `--lan` or a module run, or with other options, is replaced by its launcher with the flags it has; on Windows, where the host is in WSL and has no record to read, the options the replacement is to start with must be the unit's), the service manager starts the replacement (`launchctl kickstart` of the launchd job, `schtasks /Run` of the logon task), asking again every few seconds until it answers, so it stays the manager's job: launchd's `KeepAlive` restarts it after a crash, and `launchctl kickstart -k` or the task's end stops the daemon that is running, not a second one. A manager that refuses the start leaves it to the launcher, and a unit whose successor ends again at once, three starts in a row, has the daemon it replaced started again (on Windows, by the launcher that replaced it). When the app does stop a daemon it started, it sends SIGTERM and waits up to 30 seconds for it to close its stores before anything stronger.

The command a lead runs to deploy after a landing: `poolhouse runtime ensure --agent NAME`; the host follows by itself when nothing is running (`poolhouse runtime restart-host --agent NAME` moves it at once).

Only the installed software can sign and bind the Poolhouse executable. `ensure`, `rollback` and `restart-host` run from anything else (a checkout, an editable install, a worktree) still select and
restart the runtime, and end their line with `NOT bound to the Poolhouse executable: <why>`, naming the host's current program and the one command that does it:
`~/.poolhouse/bin/poolhouse runtime ensure` (the launcher directory in use), run from the installed command.

`status` prints:

```
runtimes     <state>/runtimes/<platform>
source       <checkout> at <commit> (floor <commit>)
selected     <commit> healthy  <tree>
current      yes
launchers    <directory>
  * <commit>  verified <time>  <tree>
```

with `held`, `last failure` and `building` lines when they apply.
