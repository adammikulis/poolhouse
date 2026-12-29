"""The node's pool of devices.

The node (``poolhouse-node run --lan``) takes the project of the repository it runs in and listens for an open pool of that
project; it joins the one it hears and founds none, because a pool is founded by a person's key (docs/node.md, "The unfounded
pool of one"). Nothing here asks for a key file: this reads who is in the node's pool from the running node.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from poolhouse import errors, node_health
from poolhouse.checks import Finding
from poolhouse.files import write_text

LAN = "--lan"
NAME_FILE = "device-name"
"""The file in the node's state directory that holds the name the person gave this device (`poolops.rs` reads it)."""


def name_device(state: Path, name: str) -> None:
    """Tell the node of ``state`` what the person calls this device. A pool this device founds or joins from now on lists it by that name,
    not by its host name; a pool it is in already keeps the name it has. Nothing is written where there is no node state."""
    held = state / NAME_FILE
    if not state.is_dir() or (held.is_file() and held.read_text(encoding="utf-8", errors="replace") == name):
        return
    write_text(held, name)


def network_args(*, project: str = "", project_dir: str = "") -> list[str]:
    """The arguments that make a node reach its pool on the LAN: ``ensure_node(state, extra=network_args())``.

    The project is that of the repository the node is started in; ``project`` names one instead and ``project_dir``
    takes the repository from another directory.
    """
    return [LAN, *(["--project", project] if project else []), *(["--project-dir", project_dir] if project_dir else [])]


def ask(state: Path | None = None) -> tuple[dict | None, str]:
    """The pool the node of ``state`` belongs to and, when no node answers, why not (the error the connection or the node gave)."""
    try:
        return node_health.call(state or node_health.default_state(), "pool_status"), ""
    except (OSError, ValueError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def status(state: Path | None = None) -> dict | None:
    """The pool the node of ``state`` belongs to (id, project, policy, members), or None when no node answers."""
    return ask(state)[0]


def governance(raw: object) -> dict:
    """Reject an incomplete node response rather than treating it as no pool."""
    if not isinstance(raw, dict):
        raise errors.Error("The pool node returned an invalid governance state.")
    mode = raw.get("mode")
    governed_fields = {"name", "epoch", "charter_hash", "admins", "floors", "approved_from", "thresholds", "holds",
                       "pending", "dispute", "waiting_for_signers", "admission_signers", "refused"}
    if mode == "unfounded":
        valid = ({"mode", "say"} <= raw.keys() and not governed_fields.intersection(raw)
                 and isinstance(raw.get("say"), str) and bool(raw["say"].strip()))
    elif mode == "governed":
        expected = {"mode", *governed_fields}
        epoch = raw.get("epoch")
        digest = raw.get("charter_hash")
        dispute = raw.get("dispute")
        valid = (expected <= raw.keys()
                 and isinstance(raw.get("name"), str) and bool(raw["name"].strip())
                 and type(epoch) is int and epoch >= 0 and isinstance(digest, str) and len(digest) == 64
                 and all(c in "0123456789abcdef" for c in digest)
                 and isinstance(raw.get("admins"), list) and isinstance(raw.get("floors"), dict) and isinstance(raw.get("approved_from"), str)
                 and isinstance(raw.get("thresholds"), dict) and isinstance(raw.get("holds"), dict)
                 and (raw.get("pending") is None or isinstance(raw["pending"], dict))
                 and (dispute is None or (isinstance(dispute, dict) and isinstance(dispute.get("say"), str) and bool(dispute["say"].strip())))
                 and all(isinstance(raw.get(key), list) for key in ("waiting_for_signers", "admission_signers", "refused")))
    else:
        valid = False
    if not valid:
        raise errors.Error("The pool node returned an invalid governance state.")
    return raw


def rows(pool: dict) -> list[dict]:
    """One row per active member of a pool status: name, fingerprint, address, whether it is this machine or connected."""
    return [{"name": m.get("name") or m["fingerprint"][:12], "fingerprint": m["fingerprint"], "addr": m.get("addr") or "",
             "state": "this machine" if m.get("self") else "connected" if m.get("connected") else "known",
            "build": str(m.get("build", ""))[:7], "build_state": m.get("build_state", "unknown"), "fix": m.get("fix", ""),
            "reach": m.get("reach", "unknown"), "reach_hint": m.get("reach_hint", ""), "boards": m.get("boards")}
            for m in pool.get("members", []) if m.get("status") == "active"]


def render(pool: dict, *, as_json: bool) -> str:
    """The text `poolhouse pool members` prints for a pool."""
    if as_json:
        return json.dumps({"pool": pool.get("pool"), "project": pool.get("project"), "policy": pool.get("policy"),
                           "build": pool.get("build"), "members": rows(pool)}, indent=2)
    lines = [f"pool {pool.get('pool')}  project {pool.get('project') or '-'}  join policy {pool.get('policy')}",
             f"{'NAME':<20} {'STATE':<13} {'REACH':<8} {'ADDRESS':<24} {'BUILD':<8} {'BUILD STATE':<13} FINGERPRINT"]
    lines += [f"{r['name']:<20} {r['state']:<13} {r['reach']:<8} {r['addr']:<24} {r['build'] or '-':<8} {r['build_state']:<13} {r['fingerprint'][:16]}" for r in rows(pool)]
    lines += [f"{r['name']}: {r['fix']}" for r in rows(pool) if r["fix"]]
    lines += [f"{r['name']}: {r['reach_hint']}" for r in rows(pool) if r["reach_hint"]]
    return "\n".join(lines)


def build_line(pool: dict | None) -> str:
    """One line for `runtime status`: this device's build, and whether it is stale, pinned or incompatible with a member."""
    if pool is None:
        return "build        unknown (no node answers)"
    build = pool.get("build") or {}
    state = {"catching up": "STALE (catching up)", "needs update": "NEEDS UPDATE"}.get(str(build.get("state")), str(build.get("state", "unknown")))
    return f"build        {str(build.get('build', ''))[:7] or 'unknown'} (#{build.get('build_seq', 0)}, wire {build.get('wire', 0)}) {state}"


def member_lines(pool: dict) -> list[str]:
    """One line per member that is not on this device's build, with the exact fix for a wire mismatch."""
    return [f"  {m.get('name') or str(m.get('fingerprint', ''))[:12]:<18} {m.get('build_state', 'unknown'):<13} {str(m.get('build', ''))[:7]} (#{m.get('build_seq', 0)})"
            + (f"  fix: {m['fix']}" if m.get("fix") else "")
            for m in pool.get("members", []) if m.get("status") == "active" and not m.get("self") and m.get("build_state") not in ("current",)]


def reach_lines(pool: dict | None) -> list[str]:
    """One line per member this device does not reach directly, with the exact fix: what `runtime status` adds to the build line."""
    return [f"reach        {r['name']}: {r['reach']}" + (f" ({r['reach_hint']})" if r["reach_hint"] else "")
            for r in rows(pool or {}) if r["reach"] not in ("direct", "self")]


def reach_findings(pool: dict | None) -> list[Finding]:
    """The doctor's rows for how each other member is reached: `none` is a failure with its fix, `channel` passes and says what limits it."""
    return [Finding(name=f"reach: {r['name']}", good=r["reach"] in ("direct", "channel"), said=r["reach"], note=r["reach_hint"])
            for r in rows(pool or {}) if r["state"] != "this machine"]


def build_findings(pool: dict | None = None) -> list[Finding]:
    """The doctor's rows: this device's build and each member's, a stale or incompatible one as a failure with its fix."""
    pool = pool if pool is not None else status()
    if pool is None:
        return [Finding(name="build", good=False, said="not checked: no node answers, so no member's build is known")]
    state = str((pool.get("build") or {}).get("state", "unknown"))
    out = [Finding(name="build", good=state in ("current", "pinned"), said=build_line(pool).removeprefix("build        "),
                   fix=[] if state in ("current", "pinned") else [sys.executable, "-m", "poolhouse.runtime_cli", "update"])]
    out += [Finding(name=f"build: {m.get('name') or str(m.get('fingerprint', ''))[:12]}", good=m.get("build_state") in ("current", "older", "pinned", "self"),
                    said=f"{m.get('build_state')} {str(m.get('build', ''))[:7]} (#{m.get('build_seq', 0)})", note=str(m.get("fix", "")))
            for m in pool.get("members", []) if m.get("status") == "active" and not m.get("self")]
    return out
