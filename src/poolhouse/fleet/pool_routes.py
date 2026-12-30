"""``/ui/pool*`` and ``/ui/fleet``: this device's pool as its node reports it, acting on it, and the machines in it.

Every pool action here is the node's own (`poolhouse.api.pool`, which the command that starts the daemon hands in as `ui.pool_actions`): the page founds a pool, makes the short code that adds a device,
joins another device's pool, shares boards with a member and removes one by asking the node, which asks the person where only they can answer. Nothing in
this module holds a key, a join code or a membership record.
"""

from __future__ import annotations

import re
from dataclasses import asdict
from typing import Any

from poolhouse import errors

from .pausing import minutes_of

__all__ = ["PoolRoutes"]

FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
POLICIES = ("secure", "open")


class _Refused(ValueError):
    """The request did not name what the action needs."""


def _text(req: dict[str, Any], key: str, *, most: int = 200, required: bool = True) -> str:
    value = req.get(key, "")
    if not isinstance(value, str) or len(value) > most or (required and not value.strip()):
        raise _Refused(f"{key} must be {'a' if required else 'an optional'} text of at most {most} characters")
    return value.strip()


def _whole(req: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = req.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise _Refused(f"{key} must be a whole number from {low} to {high}")
    return value


class PoolRoutes:
    """This device's pool, acting on it, and the machines in it."""

    def route(self) -> bool:
        if self.path == "/ui/pool" and self.method == "GET":
            return self._guarded(self._status)
        changes = {("POST", "/ui/pool/found"): self._found, ("POST", "/ui/pool/add-device"): self._add_device,
                   ("POST", "/ui/pool/join"): self._join, ("POST", "/ui/pool/remove-device"): self._remove,
                   ("POST", "/ui/pool/share"): self._share, ("POST", "/ui/pool/tailscale"): self._tailscale,
                   ("POST", "/ui/pool/claim-owner"): self._claim_owner,
                   ("POST", "/ui/pool/trust"): self._trust,
                   ("DELETE", "/ui/pool"): self._leave}
        if act := changes.get((self.method, self.path)):
            return self._by_a_window(act)
        if self.path == "/ui/fleet" and self.method == "GET":
            self.send(200, self.ui.fleet())
            return True
        if self.path == "/ui/fleet/pause" and self.method == "POST":
            return self._pause_fleet()
        return super().route()

    def _by_a_window(self, act) -> bool:
        """Change the pool only for a window that signed in with a launch ticket, whether or not the pool is founded: reaching this
        computer's loopback is not enough, which any program here and a web page that points a name at it can do."""
        if not self.ui.credentialed(self.cookie):
            self.send(403, {"error": "Open Poolhouse from its own window to change which pool this computer is in."})
            return True
        return self._guarded(act)

    def _leave(self) -> dict[str, Any]:
        return {"left": self.ui.pool_actions.leave()}

    def _guarded(self, act) -> bool:
        """Answer with what ``act`` returns, or the one sentence the node or the request gave for refusing."""
        if self.ui.pool_actions is None:
            self.send(501, {"error": "this page was started without the pool actions"})
            return True
        try:
            answer = act()
        except _Refused as exc:
            self.send(400, {"error": str(exc)})
        except self.ui.pool_actions.Refusal as exc:
            self.send(409, {"error": str(exc), "needs": exc.needs, "where": exc.where, "then": exc.then})
        except (errors.Error, OSError, ValueError) as exc:
            self.send(400, {"error": str(exc)})
        else:
            self.ui.refresh()
            self.send(200, answer)
        return True

    def _status(self) -> dict[str, Any]:
        """The pool as the node reports it; asks nothing of a node that is not running, and starts none."""
        if self.ui.pool_status(force=True) is None:
            return {"pool": None, "error": "No node answers on this device, so it has no pool to show."}
        return {"pool": asdict(self.ui.pool_actions.status())}

    def _found(self) -> dict[str, Any]:
        req = self.body()
        policy = req.get("policy", "secure")
        if policy not in POLICIES:
            raise _Refused("policy must be secure or open")
        name = _text(req, "name", most=64)
        self.ui.name_node()
        made = self.ui.pool_actions.found_from_window(name, policy)
        return {"pool": asdict(made.pool), "already": made.already, "say": made.say}

    def _claim_owner(self) -> dict[str, Any]:
        return self.ui.pool_actions.claim_owner()

    def _add_device(self) -> dict[str, Any]:
        req = self.body()
        role = req.get("role", "guest")
        if role not in ("guest", "owner"):
            raise _Refused("role must be guest or owner")
        return dict(self.ui.pool_actions.add_device(_whole(req, "ttl_s", 300, 30, 3600), role))

    def _tailscale(self) -> dict[str, Any]:
        req = self.body()
        return dict(self.ui.pool_actions.set_up_tailscale(_text(req, "client_id", most=128), _text(req, "secret", most=256)))

    def _join(self) -> dict[str, Any]:
        req = self.body()
        code = _text(req, "code", required=False)
        fingerprint = _text(req, "fingerprint", most=64, required=False)
        if bool(code) == bool(fingerprint) or (fingerprint and not FINGERPRINT.match(fingerprint)):
            raise _Refused("give the code the other device showed, or for an open pool its 64 hex digit fingerprint")
        host, port = _text(req, "host"), _whole(req, "port", self.ui.pool_actions.DEFAULT_PORT, 1, 65535)
        self.ui.name_node()
        return {"joined": self.ui.pool_actions.join(host, code, port=port, fingerprint=fingerprint)}

    def _remove(self) -> dict[str, Any]:
        return {"removed": asdict(self.ui.pool_actions.remove(_text(self.body(), "device", most=128)))}

    def _share(self) -> dict[str, Any]:
        req = self.body()
        shared = req.get("shared")
        if type(shared) is not bool:
            raise _Refused("shared must be true or false")
        return {"member": asdict(self.ui.pool_actions.share(_text(req, "device", most=128), shared))}

    def _trust(self) -> dict[str, Any]:
        req = self.body()
        trusted = req.get("trusted")
        if type(trusted) is not bool:
            raise _Refused("trusted must be true or false")
        return dict(self.ui.pool_actions.trust(_text(req, "device", most=128), trusted))

    def _pause_fleet(self) -> bool:
        req = self.body()
        span = str(req.get("for") or "")
        minutes = minutes_of(span)
        if span and minutes is None:
            self.send(400, {"error": f"{span!r} is not a length of time; "
                                     "try '2h', '90m' or '45s'"})
            return True
        self.send(200, self.ui.pause_fleet(resume=bool(req.get("resume")),
                                           minutes=minutes,
                                           reason=str(req.get("reason") or "")))
        return True
