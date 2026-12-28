"""The one list of what the state folder keeps from an agent, as paths under that folder: the guards (`secretpaths`,
`protectedwrites`), the test fence, the sentinel and the agent sandbox's profiles (`scripts/agent_sandbox_profile.py`) are built
from it. Standard library only: the hook scripts load it by file through `protectedwrites`."""

from __future__ import annotations

__all__ = ["GUARD_ONLY", "HOOK_CLOSED", "HOOK_READ", "SANDBOX_ONLY", "SECRETS"]

SECRETS = ("person", "node/client", "node/person", "node/hook-credentials", "traind/launch", "traind/token", "traind/launcher-control",
           "traind/app-identity", "traind/studio-authority/studio-webhooks", "keystore", "pool.key", "server-keys.json", "server-keys.d",
           "engine-runs", "credentials.toml", "onboard", "guest/identity", "node/device.key", "node/device.key.enc", "node/device.key.wrapped",
           "node/phone.key", "runtime/windows-network.json")
"""Keys, tokens and sign-in secrets: refused to an agent's file tools, shell commands and sandboxed commands alike. `traind/launch` holds
the daemon's launch secret, which signs its holder in as the page's own window; `traind/token` is the daemon owner's credential, whose
jobs run outside any box; `traind/launcher-control` holds what asks the daemon to stop for a replacement; `traind/app-identity` is what
the daemon proves it is itself with; `studio-webhooks` holds each webhook source's signing key; `guest/identity` holds a key that guest
access, since removed, made on an install that used it (its state is not migrated, so the folder stays closed), `node/device.key*` the node's
device key in each form it is kept in, `node/phone.key` the key of the node's phone endpoint and `windows-network.json` the token of the
bridge a Windows launcher opens for its WSL daemon."""

HOOK_READ = ("person",)
"""Of `SECRETS`, what a sandbox leaves readable and only keeps from being written: `scripts/hooks/pre-push` reads the record of harness
processes there when an agent pushes (`workspace.harness_ancestry`), and a record it cannot read reads as empty."""

HOOK_CLOSED = ("person/ui.secret", "person/pools")
"""What of `HOOK_READ` a sandbox closes to reading all the same: the proof of the local user's own session and the pools' keys."""

GUARD_ONLY = ("node", "authority.json", "harness", "harness-fetched")
"""Refused by the guards and left readable to a sandboxed command, which needs them: the node's socket is under `node`, a gate reads
an unreadable `authority.json` as delegated, and a sandboxed harness reads its own session folder."""

SANDBOX_ONLY = ("hooks", "workspace/local-agents", "pool.json", "pool.key.old", "credentials.toml.bak", "credentials.endpoint")
"""Closed to a sandboxed command only. The `.old`, `.bak` and `.endpoint` files are the sentinel's decoys, which a guard leaves to be
seen read."""
