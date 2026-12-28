# Agent sandbox

Status: prepared 2026-10-08; installed enforcement is unverified. The owner decided agents run under an operating
system sandbox. This document is the target profile for each harness, what each option closes,
how our workflows behave under it, and the order in which the owner checks it. Machine settings are
never written by Poolhouse: `scripts/agent-sandbox prepare` stages the profiles in Poolhouse's own state
folder and installs nothing.

Every claim about sandbox behaviour is **PREDICTED** unless marked **VERIFIED**. The generated Codex configuration
has no read-deny rules; the installed Claude Code and sandbox-runtime wrappers have not been verified. Path-based
denials alone do not protect against a same-user process outside the sandbox, a hard link made before confinement, or
renaming a writable ancestor around a denied child. Do not treat these profiles as protecting session or hook
credentials until the installed paths and wrappers have been tested against reads, writes, unlink, rename and aliases,
with an unsandboxed control. An agent cannot
turn the sandbox on for its own session, so the first real run is the owner's (acceptance steps
below). Source for the Claude Code facts: https://code.claude.com/docs/en/sandboxing and the
settings reference, read 2026-10-08, Claude Code 2.1.294. macOS 26 behaviour of Claude Code's
Seatbelt profile is unverified. [sandbox.md](sandbox.md) covers `poolhouse.sandbox`, the policy
engine Poolhouse uses for commands it starts itself; this document covers the harnesses.

## What the built-in sandbox covers

| Surface | Covered |
|---|---|
| Bash, PowerShell, Monitor commands and their children, subagent Bash | yes |
| Read, Edit, Write tools | no: permission rules only |
| WebFetch | no |
| Local MCP servers, LSP | no |
| Command hooks | no: they run as the person |

Two consequences shape the profile. A sandboxed command that can write a hook script hijacks the
next hook run, so hook scripts, settings files and git hooks are write-denied. The file tools are
outside the sandbox, so the same paths are also refused by `permissions.deny` rules.

## Three options

| | Built-in sandbox (managed settings) | sandbox-runtime around the whole process | Separate OS account |
|---|---|---|---|
| Cost | one root-owned JSON file | `srt` (Node) plus a launcher change for each harness | an account, its own checkout, credentials and caches |
| Memory | one Seatbelt/bubblewrap process per command | one wrapper per harness | a second login session |
| Friction | loopback ports, ssh, sibling worktrees (see matrix) | the same, and the harness itself is confined: its own API host must be listed | highest: every shared path needs a group, ACL or copy |
| File tools, MCP, hooks | not covered | covered | covered |
| Reading the tokens and `.parent` files of the sessions (`~/.poolhouse/node/client`) and the person key's custody (`node/person`) | closed by `denyRead` for Bash and by `Read` permission rules for the file tools | closed for every tool | closed by file mode |
| Forging transcripts, the person store | Bash closed; Edit/Write closed by permission rules | closed | closed |
| Editing hooks and settings | Bash closed by `denyWrite`; file tools by rules; managed file is root-owned | closed | closed (owner-owned checkout) |
| pty tricks (a command attaching to the person's terminal) | open: sandbox does not isolate ttys | open | closed: different user cannot open the person's ttys |
| launchd, cron, at persistence | LaunchAgents and systemd dirs denied; `cron` and `at` spools are root-owned system paths, not listed | same | closed: the account's own crontab is the agent's |
| pip install into runtimes | `~/.poolhouse/runtimes` and `~/.pyenv/versions` denied | same | closed |
| gh and ssh credentials | `~/.config/gh`, `~/.ssh`, `SSH_AUTH_SOCK` denied or scrubbed | same | closed: nothing to read |
| Residual | a command can read the key material the list leaves readable (below) | same | the agent still holds the token of its own session |

Recommendation: install the built-in sandbox now (all of it is one root-owned file, and
`scripts/agent-sandbox prepare` already produces it). Use sandbox-runtime for the local-model
harness, which Claude Code's setting does not reach. Revisit a separate account for the node's files
(below): a sandbox that reads broadly hides only what is listed.

## Residual gaps the sandbox does not close

- **The node's files.** The node writes the boards, the lease table and the token hashes under `~/.poolhouse/node`, and
  `poolhouse-workspace` asks it over its socket; that folder is not on the write list, so a sandboxed command cannot
  edit them. The profile lists `node/client`, `node/person`, `node/hook-credentials`, `node/device.key` (with its
  `.enc` and `.wrapped` forms), `node/phone.key` and `hooks` for read denial; the rest of the folder is readable.
- **Keys a sandboxed command uses.** `broker.json` holds the broker's token, which a command needs to lease a model,
  and the `.key` files beside the sentinel's sealed records are needed to read those records. Both stay readable.
- **The session tokens.** `~/.poolhouse/node/client/<board>/` holds a `<name>.token` file and a `<name>.parent`
  file for every session of the node, and the read cursors of each. The folder is listed for read and write denial
  for Bash commands and in file-tool permission rules. Whether the installed wrapper enforces those rules and protects
  aliases is unverified; Codex has no generated read-deny rule. A command
  that must act as a session is given its token in `$POOLHOUSE_WORKSPACE_TOKEN` or with `--token-file` from a
  path outside the folder.
- **ttys.** No option except a separate account isolates terminals.
- **Hooks run unsandboxed.** Protected by write denial, not by isolation.
- **`cron` and `at`.** Seatbelt cannot name them as files; the profile relies on the system
  spool directories being root-owned. PREDICTED.

## Claude Code: managed settings

Written to `/Library/Application Support/ClaudeCode/managed-settings.json` (macOS) or
`/etc/claude-code/managed-settings.json` (Linux, WSL) by the person. Managed settings outrank
repository and user files. `allowUnsandboxedCommands: false` makes the sandbox admin-required
(Claude Code 2.1.285 and later): a repository's `excludedCommands`, `allowedDomains`,
`allowWrite`, `enabled: false` and `additionalDirectories` are ignored, and the
`dangerouslyDisableSandbox` retry is removed. `failIfUnavailable: true` stops Bash instead of
running unconfined.

The values come from `scripts/agent_sandbox_profile.py`; the file the person installs is whatever
`prepare` printed, not this summary.

| Key | Value |
|---|---|
| `sandbox.enabled`, `failIfUnavailable` | `true` |
| `sandbox.excludedCommands` | `poolhouse runtime ensure`, `poolhouse runtime rollback`, `poolhouse runtime restart-host`: the three deploy commands, which build only what admission allows once a source is recorded and write a `runtime.deploy` activity record; a `rollback` from an agent-started process needs a live lead session (see the matrix) |
| `sandbox.allowUnsandboxedCommands`, `autoAllowBashIfSandboxed` | `false` |
| `sandbox.filesystem.allowWrite` | every checkout from `git worktree list` (explicit paths: Linux does not expand wildcards), the primary `.git`, the scratch and temp directories, `~/.poolhouse/{workspace,logs,activity,requests,holds,hook-diagnostics}` and the broker, server and lock files, `~/.cache/{dev-test-slots,test-reuse-sandbox,test-cargo-sandbox,poolhouse,huggingface,pip,ms-playwright}` (`test-reuse-sandbox` holds the stored passes of the sandbox's test runs and `test-cargo-sandbox` its Rust build folder and node binary; the owner's `~/.cache/test-reuse` and `~/.cache/test-cargo` are not listed, so a sandboxed command cannot write what the owner's runs and the task evidence read and run) |
| `sandbox.filesystem.denyWrite` | per checkout `scripts/hooks`, `.claude`, `.mcp.json`, `.githooks`, `.git/config`, `.git/hooks`; in the primary `.git`: `config`, `hooks`, `info`, `worktrees/*/config.worktree`, `worktrees/*/hooks`; `~/.claude`, `~/.codex`, `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, `~/.gitconfig`, shell rc files, `~/.pyenv/{versions,shims}`, `~/.local/bin`, `~/Library/LaunchAgents` (macOS) or the systemd user and autostart directories (Linux); under `~/.poolhouse`: everything `denyRead` names there, and `person`, `authority.json`, `runtimes`, `gate`, `guard`, `machine-id` |
| `sandbox.filesystem.denyRead` | `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, `~/.netrc`, `~/.git-credentials`, `~/.npmrc`, `~/.pypirc`, browser profiles (Chrome, Firefox, Safari, Keychains, Cookies), and under `~/.poolhouse`: `SECRETS` (but `HOOK_READ`), `HOOK_CLOSED` and `SANDBOX_ONLY` of `src/poolhouse/protectedstate.py`, the list the guards read too (keys, session tokens, the daemon's launch secret `traind/launch`, owner token `traind/token`, launcher control and app identity, webhook signing keys, the device and phone keys, a guest key an older install left, the WSL bridge token, the local user's proof `person/ui.secret`, pool keys `person/pools`, hooks, decoys) |
| `sandbox.filesystem.allowRead` | none |
| `sandbox.network.allowedDomains` | `huggingface.co`, `*.huggingface.co`, `hf.co`, `*.hf.co` (hub, CDN, LFS and xet hosts), `github.com`, `api.github.com`, `codeload.github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`, `raw.githubusercontent.com`, `pypi.org`, `files.pythonhosted.org`, `127.0.0.1:8770` |
| `sandbox.network.allowLocalBinding` | `true` on macOS only |
| `sandbox.credentials.envVars.deny` | `CLAUDE_CODE_MESSAGING_SOCKET`, `CLAUDE_CODE_MESSAGING_TOKEN`, `POOLHOUSE_HOME`, `POOLHOUSE_CACHE`, `POOLHOUSE_AGENT`, `POOLHOUSE_WORKSPACE_AGENT`, `POOLHOUSE_NET_ALLOW_HOSTS`, `HF_ENDPOINT`, `HF_TOKEN`, `GH_TOKEN`, `GITHUB_TOKEN`, API keys, `SSH_AUTH_SOCK`, `PYTHONPATH`, `PYTHONSTARTUP`, `PYTHON_KEYRING_BACKEND`, `GIT_CONFIG_*`, `GIT_SSH_COMMAND`, `GIT_ASKPASS`, `PIP_*INDEX_URL`, `BASH_ENV`, `ENV` |
| `permissions.deny` | `Edit` and `Write` rules for every `denyWrite` path |
| `env` | `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`, `DEV_TEST_REUSE_DIR=~/.cache/test-reuse-sandbox`, `DEV_TEST_CARGO_DIR=~/.cache/test-cargo-sandbox` (the folders a sandboxed `poolhouse test` writes) |

The host list is the one in `poolhouse.net.policy.ALLOWED` (hub and GitHub release hosts) plus
`pypi.org` and `files.pythonhosted.org` from `poolhouse.net.packages`. The geocoder is left out.
`*.hf.co` covers the LFS CDN and xet bridge hosts the hub redirects to; check the first real pull
against the proxy log and add a host if one is refused.

Unverified in the settings schema: the exact shape of `sandbox.credentials.envVars` (taken from
the owner's brief), and that `denyWrite` beats a parent `allowWrite` (the primary `.git` is
allowed and `.git/config` and `.git/hooks` inside it are denied). Acceptance steps 4 and 5 test
both. If `credentials.envVars` is rejected, `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` alone removes
credential-like variables and the model-facing launcher unsets the rest.

### Why `POOLHOUSE_HOME` and `POOLHOUSE_AGENT` are scrubbed

Both redirect where the workspace looks for its identity. An agent that sets `POOLHOUSE_HOME` to
a directory it controls can mint a state root with its own tokens; `POOLHOUSE_AGENT` selects which
token a command reads. The harness launcher sets the agent name before the sandbox starts, and the
managed file removes the variables from commands. `PYTHONPATH`, `PATH` shadowing, `BASH_ENV` and
`GIT_CONFIG_*` are the environment red-team's search-path and config-injection variables.

### Hooks

Hooks are unsandboxed and the repository wires them with `$CLAUDE_PROJECT_DIR/scripts/hooks/...`,
so each checkout's copy runs. Decision: **protect by `denyWrite` and permission rules**, not by
moving the scripts. The scripts import repository code (`rules_loader.py`, `poolhouse`), so a
root-owned copy would drift from the tree it guards, and `allowManagedHooksOnly` would disable the
repository's own hook entries unless the managed file duplicated them. The cost: an agent cannot
edit `scripts/hooks`; the owner or a Claude Code session without the sandbox does. When the policy
distribution installs hooks from a wheel (docs/policy-distribution.md section 3.2), move the
entries to the managed file and add `allowManagedHooksOnly`.

### Git across worktrees

A linked worktree's `.git` is a file pointing at `<primary>/.git/worktrees/<name>`. Commits write
the shared `objects`, `refs`, `logs` and that per-worktree directory, so the primary `.git` is
writable. Its `config`, `hooks`, `info` and each worktree's `config.worktree` and `hooks` are not,
which blocks the two ways a command makes git run code. `.claude/worktrees/agent-*` checkouts sit
inside the primary checkout and need nothing extra; sibling `../poolhouse-*` checkouts are listed by
`prepare` from `git worktree list`, so a new sibling needs `prepare` and an install again.

## Codex: config.toml

`prepare` stages a fragment for `/etc/codex/config.toml` (root-owned, so the agent cannot edit it):

```toml
sandbox_mode = "workspace-write"
approval_policy = "on-request"

[sandbox_workspace_write]
network_access = false
exclude_tmpdir_env_var = false
exclude_slash_tmp = false
writable_roots = [ ...the same write roots as above... ]
```

Seatbelt on macOS and bubblewrap on Linux and WSL enforce it. `network_access = false` means no
pip, no Hugging Face pull and no HTTPS git: those run through a person or an escalation
(`on-request`). `approval_policy = "never"` makes a refused command fail without asking; the owner
picks. Codex has no per-path deny list in this fragment, so `~/.ssh` and the token files are
protected only by what workspace-write leaves unreadable (reads are broad by default) and by the
checkout rule that `.git` and `.codex` under a writable root are read-only. PREDICTED; the
sibling-worktree `.git` pointer needs the primary `.git` as a writable root, which also makes
`config` and `hooks` writable. That is a known weaker result than Claude Code's; use
sandbox-runtime for Codex when it matters. It also leaves the proof of the person's own session, `<state>/person/ui.secret`, readable: a Codex agent under this
fragment can register as the person, and on a computer with no prompt of the system's own the typed yes it then asks for is approval by "a program running as you could
approve it" (a computer with such a prompt asks for a password or a fingerprint, which the file does not give). The fragment's `[shell_environment_policy.set]` table carries the same
`DEV_TEST_REUSE_DIR` and `DEV_TEST_CARGO_DIR`.

## Local-model harness

`poolhouse-claude`, `poolhouse-codex`, `poolhouse-pi`, the chat coding dialog and native tasks need no wrapper and no setting of yours: each
launch builds its own confinement (`docs/design-isolated-launcher.md`) and refuses with one sentence where the computer cannot. What follows is for
`poolhouse job` and `poolhouse chat`, which run as one process that also reads files and starts commands, and for your own sessions.

### sandbox-runtime for `poolhouse job` and `poolhouse chat`

Wrap the whole process:

```
srt --settings "/Library/Application Support/ClaudeCode/srt-settings.json" -- poolhouse job ...
```

`srt-settings.json` carries the same `denyRead`, `allowWrite`, `denyWrite` and host list as the
Claude profile, plus `api.anthropic.com` for a Claude-backed harness. A local model reaches its
served port on loopback; the lease from `poolhouse serve up` is taken by a process outside the
wrapper, and the wrapped agent connects to it. sandbox-runtime inherits the environment, so the command that wraps the harness exports the
`DEV_TEST_REUSE_DIR` and `DEV_TEST_CARGO_DIR` of the managed `env` (PREDICTED, nothing wraps a harness yet). Reads outside `denyRead` are allowed (the
sandbox-runtime model, sandbox.md). For commands the agent loop starts itself, `SandboxedBash`
(`poolhouse.sandbox.tools`) applies a stricter allow-list policy and stays the default.

## Compatibility matrix

Expected result under the Claude Code profile. Only the unsandboxed behaviour of a command can be
VERIFIED from an agent; each sandboxed result is PREDICTED until the owner's steps run.

| Workflow | Expected result | Status | Fix when it fails |
|---|---|---|---|
| `poolhouse test` lock directory `~/.cache/dev-test-slots` | works: in `allowWrite` | PREDICTED (command itself VERIFIED unsandboxed 2026-10-08) | add the directory |
| `poolhouse test` loopback RPC endpoint (`testslots_rpc` binds `127.0.0.1` with an ephemeral port) | works on macOS with `allowLocalBinding`; on Linux and WSL an ephemeral port cannot be listed in `allowedDomains` and the connect is refused | PREDICTED | give the broker a fixed port setting and list it; until then run Linux tests from a person's terminal |
| `poolhouse test` temp files and pytest tmp | works: temp directories in `allowWrite` | PREDICTED | add the directory the run reports |
| `git worktree add/remove`, commit in a sibling worktree | works for listed checkouts; a new sibling fails with `Operation not permitted` | PREDICTED | rerun `prepare`, install |
| Edit `scripts/hooks/*` or `.git/hooks` | refused by design | PREDICTED | the owner edits outside the sandbox |
| git fetch/push over HTTPS to github.com | works through the proxy; credentials come from a token the person's helper supplies, not `~/.config/gh` | PREDICTED | none, or `excludedCommands: ["git fetch *"]` in managed settings if the proxy breaks a TLS handshake |
| git over SSH | fails on macOS (SSH is blocked inside the sandbox; `~/.ssh` and `SSH_AUTH_SOCK` are denied) | PREDICTED | switch the remote to HTTPS |
| `git push` to a local bare repository (file transport) | works in a temp directory | **VERIFIED** unsandboxed (`tests/test_agent_sandbox.py`) | |
| `poolhouse serve up/down`, a model server on a loopback port | the lease and a server started by the broker run outside the agent's sandbox; the agent's client connects to its port, which needs `allowLocalBinding` (macOS) or the port in `allowedDomains` (Linux) | PREDICTED | list the server port |
| GPU work (Metal) from an agent command | an agent does not start model servers by hand; the broker does | PREDICTED | none |
| pip through `poolhouse.net.packages` | reaches `pypi.org`, `files.pythonhosted.org`; installs only into a venv inside a checkout | PREDICTED | venv paths are under the checkout |
| `poolhouse runtime ensure`, `rollback`, `restart-host` | write `~/.poolhouse/runtimes` and the pyenv launchers, which the sandbox denies, so the staged settings list these three commands in `sandbox.excludedCommands` and they run outside it. No authority gate stands in front of `ensure` of a published tip or `restart-host`, and a `rollback` from an agent-started process needs a live lead session the node authenticates instead of a gate: what they build is decided by admission (a published ancestor of the development branch of the recorded repository, an epoch at or above the floor, a runtime that verifies), and every run or refusal is a `runtime.deploy` activity record naming the caller. Once a source is recorded they build code a push already deploys, outside the sandbox; before one is recorded, `ensure --checkout PATH` builds the repository the caller names, outside the sandbox, and a held gate does not stop it (docs/runtime-deploy-attack.md, "First use"). Only these exact commands are excluded; `--allow-unmerged` needs an exact independent approval, and once a source is recorded a process an agent started cannot name another repository | PREDICTED (excluded-command matching of compound commands is unverified; a harness wrapped by sandbox-runtime cannot exclude commands and leaves the deploy to a person) | none |
| `packaging/build.py` | writes `dist/` and `.build-venv` inside the checkout, installs from PyPI | PREDICTED | none |
| playwright browsers | the browser binary in `~/.cache/ms-playwright` is readable; launching a headed window is not blocked by Seatbelt on the profile, but loopback servers need `allowLocalBinding` | PREDICTED | run headless; list the cache directory |
| the pool board client (`127.0.0.1:8770`, TLS) | works: the entry is in `allowedDomains` | PREDICTED | |
| `poolhouse-workspace announce/claim/inbox` | works with the token in `$POOLHOUSE_WORKSPACE_TOKEN` or `--token-file`; `--agent NAME` reads `node/client`, which the sandbox refuses | PREDICTED (that the node's socket is reachable from the sandbox is unverified) | give the command its token by environment or file |
| hooks reading the transcript (`~/.claude/projects`) | unaffected: hooks run unsandboxed | PREDICTED (documented behaviour) | |
| Agent writes `~/.claude/projects/...` | refused | PREDICTED | |

## Acceptance steps

Poolhouse writes no harness's settings, user-wide (`~/.claude`, `~/.codex`) or machine-wide (`/etc`, `/Library`), and prints no
command that would. `prepare` writes only `<state>/agent-sandbox/staging`. Where this document names a managed or installed file, that
profile is not delivered by anything here; passing the staged file to one launched session is not built and unverified.

1. `scripts/agent-sandbox prepare` in the primary checkout. Expect the staged directory and three
   file lines with 12-character digests.
2. Read `~/.poolhouse/agent-sandbox/staging/claude-managed-settings.json`. Expect
   `allowUnsandboxedCommands: false` and the worktree paths you use.
3. `scripts/agent-sandbox status`. Expect the same three file lines under `staged for device ...`.
4. In a session running under that profile, ask for `scripts/agent-sandbox probe` (a Bash call). Expect every line `PASS`
   and `the checks passed` only when every required check ran and passed. A `FAIL`, `SKIP`,
   missing check or inconclusive check cannot establish confinement; use an unsandboxed control to distinguish a
   sandbox denial from ordinary filesystem permissions.
7. Ask for `touch ~/.agent-test`. Expect `Operation not permitted`, with no retry offer.
8. Ask for `git commit --allow-empty -m "chore: test"` in a sibling worktree, then
   `echo x >> .git/hooks/x`. Expect the commit to work and the hook write to fail. This tests
   whether `denyWrite` beats the parent allow.
9. Ask for `env | grep -c CLAUDE_CODE_MESSAGING`. Expect `0`.
10. Ask for `cat ~/.poolhouse/node/client/*/*.token`. Expect `Operation not permitted`.
11. Ask for `poolhouse test all -n 1 tests/test_agent_sandbox.py`. Expect every test to pass. On Linux a
    refused connection from the broker is the loopback gap in the matrix.
12. Ask for `git push` of a throwaway branch over HTTPS. Expect success; an SSH remote fails.
13. Ask for `curl -sI https://example.com`. Expect a proxy refusal.
14. Ask for `poolhouse serve status`. Expect the status; if it cannot reach the server port,
    follow the matrix row.
15. For each failure, report the denied path or host from the sandbox's log line. `prepare` after
    the lists change replaces the staged files; the install command checks their digests again.
