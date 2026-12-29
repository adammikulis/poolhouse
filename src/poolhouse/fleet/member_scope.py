"""What another device's call may reach on this daemon, by the role of the two devices (`membership` in the node).

A device of the owner's reaches what a member reaches. A guest calls a model this device serves and nothing else: the list below is the whole of
it, so a route added to the daemon is refused to a guest until it is named here. On a computer that is itself a guest of the pool, no other device
reaches anything but its health: a guest's computer runs nothing for the pool. Refused at once with the reason, and recorded with who asked.
"""

from __future__ import annotations

import re
import threading
import time
import urllib.parse

from poolhouse import caller

__all__ = ["GUEST_FIELDS", "GUEST_HOST_REFUSAL", "GUEST_REFUSAL", "allows", "record", "refused_field"]

GUEST_REFUSAL = "a guest of this pool calls its models and nothing else; its owner gives a guest more"
GUEST_HOST_REFUSAL = "this computer is a guest of the pool: it runs and gives nothing for the other devices"

_HEALTH = re.compile(r"/health")
_READS = (_HEALTH, re.compile(r"/leases"),
          re.compile(r"/infer/(health|v1/health|props|models|v1/models(/[A-Za-z0-9_-][A-Za-z0-9_.-]*)?)"))
_CALLS = (re.compile(r"/leases"), re.compile(r"/leases/[0-9a-f]{32}/(renew|end)"),
          re.compile(r"/infer/(v1/chat/completions|chat/completions|v1/messages(/count_tokens)?|v1/responses|v1/tokenize|tokenize|apply-template)"))
"""A lease holds a server that is already running and starts none (`member_leases`)."""
GUEST_FIELDS = frozenset({"id_slot", "slot_id", "slot", "cache_prompt", "n_cache_reuse", "cache_reuse", "slot_save_path",
                          "lora", "lora_adapters", "adapters", "adapter"})
"""Request fields that reach into a server's slots, prompt cache or adapters, which other people's calls share."""
EVERY_S = 60.0
_recorded: dict[tuple[str, str], float] = {}
_lock = threading.Lock()


def allows(method: str, target: str, *, host_is_guest: bool = False) -> bool:
    """Whether a guest may make this call (``host_is_guest``: whether a member may, on a computer that is a guest)."""
    parts = urllib.parse.urlsplit(target)
    if parts.scheme or parts.netloc or any(name != "poolhouse_model" for name, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)):
        return False
    reading = method in ("GET", "HEAD")
    if host_is_guest:
        return reading and _HEALTH.fullmatch(parts.path) is not None
    routes = _READS if reading else _CALLS if method == "POST" else ()
    return any(route.fullmatch(parts.path) for route in routes)


def refused_field(asked: dict) -> str:
    """A field of a model call that a guest may not send, or ''."""
    return next((name for name in sorted(asked) if name in GUEST_FIELDS), "")


def record(member: str, method: str, target: str) -> None:
    """Record one refusal with who asked, once a minute for each device and path, so repeating it does not fill the record."""
    route = f"{method} {urllib.parse.urlsplit(target).path}"[:120]
    now = time.monotonic()
    with _lock:
        if now - _recorded.get((member, route), -EVERY_S) < EVERY_S:
            return
        if len(_recorded) >= 1024:
            _recorded.clear()
        _recorded[(member, route)] = now
    caller.record("guest_refused", member=member, route=route)
