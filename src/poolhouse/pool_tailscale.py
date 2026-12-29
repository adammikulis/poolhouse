"""The founder's Tailscale credential and what the node needs from it (docs/tailscale.md).

The OAuth client is kept wrapped under the OS keystore, sent only to Tailscale's API, and never logged or given to another device.
An auth key is made for a join this device accepted, used once, and passed to the node in memory. None is made while the tailnet's
access policy lets a tagged device reach more than the pool.
"""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path

from poolhouse import credentials, errors, node_binary, node_launch
from poolhouse.http import Options, ServerError, open_stream
from poolhouse.log import say

API = "https://api.tailscale.com"
TAG = "tag:poolhouse"
KEY_LASTS_S = 300
"""How long a new auth key may be used: the device it is for is asking for it."""
NAME = "TAILSCALE_OAUTH_CLIENT"
POOL_PORT = 7447
LOADED = ("start", "status", "listen", "accept", "dial", "caller", "read", "write", "close", "set_interfaces", "free")
"""The library's functions the node asks for as it loads it (`app/poolhouse-node/src/tail.rs`), each `ph_tail_`-prefixed."""


def _kept() -> dict | None:
    """The stored client, opened from the OS keystore."""
    held = credentials.get(NAME)
    return json.loads(held) if held else None


def configured() -> bool:
    return credentials.status(NAME)["present"]


def forget() -> None:
    credentials.unset(NAME, keychain=True)


def save(client_id: str, secret: str, *, port: int, api: str = API) -> None:
    """Keep the client in the OS keystore, once the tailnet's policy is closed enough and it has made a key. ``api`` is
    Tailscale's own; a test names one on this machine."""
    kept = {"client_id": client_id.strip(), "secret": secret.strip(), "api": api}
    if not kept["client_id"] or not kept["secret"]:
        raise errors.Error("Paste both the client ID and the client secret.")
    if api != API and not api.startswith("http://127.0.0.1:"):
        raise errors.Error("Keys are made only by the API of tailscale.com.")
    _make_key(kept, port)  # a wrong client or an open policy is said now, not at the next device that joins
    credentials.set(NAME, json.dumps(kept), keychain=True)


def mint(port: int) -> str:
    """A one-off auth key for one new device; refused while the tailnet's policy lets such a device reach more than the pool."""
    kept = _kept()
    if kept is None:
        raise errors.Error("Tailscale is not set up on this device.")
    return _make_key(kept, port)


def remove_devices(addresses: set[str]) -> None:
    """Delete from the tailnet the pool's devices (tagged `tag:poolhouse`) that hold one of ``addresses``."""
    kept = _kept()
    if kept is None or not addresses:
        return
    bearer = {"Authorization": f"Bearer {_token(kept)}"}
    listed = _ask(f"{kept['api']}/api/v2/tailnet/-/devices", None, bearer)
    for device in listed.get("devices", []):
        if TAG in device.get("tags", []) and addresses.intersection(device.get("addresses", [])):
            _ask(f"{kept['api']}/api/v2/device/{urllib.parse.quote(str(device['id']), safe='')}", None, bearer, method="DELETE")


_USERS = ("autogroup:member", "autogroup:admin", "autogroup:owner", "autogroup:it-admin", "autogroup:network-admin",
          "autogroup:billing-admin", "autogroup:auditor", "autogroup:shared")
_DEFINITIONS = frozenset({"groups", "hosts", "ipsets", "tagowners", "postures", "defaultsrcposture", "tests", "sshtests",
                          "disableipv4", "onecgnatroute", "randomizeclientport", "derpmap"})
"""The sections of a policy file that give nobody access: names for things, assertions and network settings."""
_GRANTING = frozenset({"grants", "acls", "ssh", "nodeattrs", "autoapprovers"})


class _Unread(ValueError):
    """A part of the policy this cannot judge, which therefore counts as open."""


def _keys(value: dict) -> dict:
    out = {str(key).casefold(): _folded(item) for key, item in value.items()}
    if len(out) != len(value):
        raise _Unread("two keys differ only in their case")
    return out


def _folded(value: object) -> object:
    """``value`` with every key and text in one case: Tailscale reads the policy's words whatever their case."""
    if isinstance(value, dict):
        return _keys(value)
    if isinstance(value, list):
        return [_folded(item) for item in value]
    return value.casefold() if isinstance(value, str) else value


def _never_a_pool_device(source: str) -> bool:
    """Whether a rule's source cannot mean a device tagged `tag:poolhouse`. Anything not known to (an address, a host alias, `*`,
    `autogroup:tagged`) is taken to."""
    return "@" in source or source.startswith("group:") or source in _USERS or (source.startswith("tag:") and source != TAG)


def _words(value: object, what: str) -> list[str]:
    """A list of at least one text, else the rule is one this cannot judge."""
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise _Unread(f"{what} is missing or is not a list of names")
    return value


def _rules(policy: dict, section: str, keys: set[str]) -> list[dict]:
    rules = policy.get(section, [])
    if not isinstance(rules, list) or not all(isinstance(rule, dict) and set(rule) <= keys for rule in rules):
        raise _Unread(f"the `{section}` section has a shape that is not known")
    return rules


def _only(rule: dict, one: str, other: str) -> list[str]:
    """The list under ``one`` or its older name ``other``; exactly one of the two."""
    if (one in rule) == (other in rule):
        raise _Unread(f"a rule needs one of `{one}` and `{other}`")
    return _words(rule.get(one, rule.get(other)), f"a rule's `{one}`")


def _reach(policy: dict, allowed: set[str]) -> str:
    """Why a rule of ``policy`` (folded) gives a pool device more than the pool; empty when none does."""
    carried = [(_words(r.get("src"), "a grant's `src`"), _words(r.get("dst"), "a grant's `dst`"), r)
               for r in _rules(policy, "grants", {"src", "dst", "ip", "app", "via", "srcposture"})]
    for sources, destinations, rule in carried:
        if "ip" not in rule and "app" not in rule:
            raise _Unread("a grant gives neither `ip` nor `app`")
        if all(map(_never_a_pool_device, sources)):
            continue
        if "app" in rule or "via" in rule:
            return f"A grant with the source {', '.join(sources)} gives more than a port. Change its source to autogroup:member."
        ports = _words(rule["ip"], "a grant's `ip`")
        if any(d != TAG for d in destinations) or any(p.removeprefix("tcp:") not in allowed for p in ports):
            return _further(sources, destinations)
    for rule in _rules(policy, "acls", {"action", "src", "users", "dst", "ports", "proto", "srcposture"}):
        if rule.get("action") != "accept":
            raise _Unread("an `acls` rule has an action that is not known")
        sources, targets = _only(rule, "src", "users"), _only(rule, "dst", "ports")
        if all(map(_never_a_pool_device, sources)):
            continue
        split = [target.rpartition(":") for target in targets]
        if any(host != TAG or not set(ports.split(",")) <= allowed for host, _, ports in split):
            return _further(sources, targets)
    return ""


def _further(sources: list[str], destinations: list[str]) -> str:
    return (f"A rule with the source {', '.join(sources)} lets the pool's devices reach {', '.join(destinations)}. "
            "Change its source to autogroup:member.")


def _extras(policy: dict) -> str:
    """The same for what is not a connection rule: SSH, node attributes and approvals a pool device could be given."""
    for rule in _rules(policy, "ssh", {"action", "src", "dst", "users", "checkperiod", "acceptenv", "srcposture", "recorder",
                                       "enforcerecorder"}):
        if not all(map(_never_a_pool_device, _words(rule.get("src"), "an SSH rule's `src`"))):
            return "An SSH rule lets the pool's devices sign in to others. Change its source to autogroup:member."
    for rule in _rules(policy, "nodeattrs", {"target", "attr", "app", "ippool"}):
        if not all(map(_never_a_pool_device, _words(rule.get("target"), "a node attribute's `target`"))):
            return "A node attribute applies to the pool's devices. Change its target to autogroup:member."
    approvers = policy.get("autoapprovers", {})
    if not isinstance(approvers, dict) or not set(approvers) <= {"routes", "exitnode"} or not isinstance(approvers.get("routes", {}), dict):
        raise _Unread("the `autoApprovers` section has a shape that is not known")
    named = [*approvers.get("routes", {}).values(), *([approvers["exitnode"]] if "exitnode" in approvers else [])]
    if not all(_never_a_pool_device(who) for one in named for who in _words(one, "an approver list")):
        return "`autoApprovers` lets the pool's devices offer routes without approval. Name users there."
    return ""


def open_policy(policy: dict, ports: set[int]) -> str:
    """Why ``policy`` may let a device tagged `tag:poolhouse` have more than reaching the other such devices on ``ports``; empty
    only when every part of it is understood and none does. A policy with neither `grants` nor `acls` is Tailscale's allow-all."""
    try:
        folded = _keys(policy)
        if unknown := sorted(set(folded) - _DEFINITIONS - _GRANTING):
            raise _Unread(f"the section `{unknown[0]}` is not known")
        if "grants" not in folded and "acls" not in folded:
            return "The access policy has no rules of its own, so every device reaches every device."
        return _reach(folded, {str(port) for port in ports}) or _extras(folded)
    except _Unread as unread:
        return f"The access policy could not be checked: {unread}."


def _ask(url: str, data: bytes | None, headers: dict[str, str], *, method: str = "") -> dict:
    """One answer of Tailscale's API. A failure is said without the request, which holds the secret, or the reply."""
    try:
        with open_stream(url, data=data, method=method or ("POST" if data is not None else "GET"),
                         options=Options(headers={"Accept": "application/json", **headers}, timeout=30.0, follow_redirects=False)) as reply:
            body = reply.read(1 << 20)
        return json.loads(body) if body else {}
    except (OSError, ValueError, ServerError) as exc:  # their messages carry the reply, which can repeat what was sent
        code = getattr(exc, "status", None)
        if code in (401, 403):
            raise errors.Error("Tailscale refused this client: check the ID and secret, that it may write auth keys and devices "
                               f"and read the policy file, and that its tag is {TAG}.") from None
        raise errors.Error(f"Tailscale's API did not answer{f' (HTTP {code})' if code else ''}: try again.") from None


def _token(kept: dict) -> str:
    form = urllib.parse.urlencode({"client_id": kept["client_id"], "client_secret": kept["secret"]}).encode()
    return str(_ask(f"{kept['api']}/api/v2/oauth/token", form, {"Content-Type": "application/x-www-form-urlencoded"}).get("access_token"))


def _make_key(kept: dict, port: int) -> str:
    bearer = {"Authorization": f"Bearer {_token(kept)}"}
    why = open_policy(_ask(f"{kept['api']}/api/v2/tailnet/-/acl", None, bearer), {POOL_PORT, port})
    if why:
        raise errors.Error(f"No Tailscale key is made while the access policy is open. {why}")
    body = {"capabilities": {"devices": {"create": {"reusable": False, "ephemeral": False, "preauthorized": True, "tags": [TAG]}}},
            "expirySeconds": KEY_LASTS_S}
    key = _ask(f"{kept['api']}/api/v2/tailnet/-/keys", json.dumps(body).encode(), {"Content-Type": "application/json", **bearer}).get("key")
    if not isinstance(key, str) or not key:
        raise errors.Error("Tailscale's API gave no auth key.")
    return key


def _source() -> Path:
    """The library's source: what an installed wheel carries, else the checkout's."""
    own = Path(__file__).with_name("_tail")
    return own if (own / "tail_build.py").is_file() else node_launch.SOURCE / "app" / "poolhouse-tail"


def ensure_library(state: Path) -> None:
    """Put the Tailscale library in the node's state: the one a packaged app carries (an upgrade's replaces the earlier one), else
    built from source the first time it is wanted (`tail_build.py` fetches its pinned Go itself). Android's app package carries it."""
    if hasattr(sys, "getandroidapilevel"):
        return
    if carried := node_binary.shipped_library():
        node_binary.keep_library(carried, state)
        return
    if (state / node_binary.TAILNET / node_binary.library_name()).is_file():
        return
    if getattr(sys, "frozen", False):
        raise errors.Error("This app carries no Tailscale library: install it again from the release page.")
    tail = _source()
    if not (tail / "tail_build.py").is_file():
        raise errors.Error(f"This installation carries no Tailscale library and no source to build it from ({tail} is missing).")
    with tempfile.TemporaryDirectory(prefix="poolhouse-tail-") as out:
        built = subprocess.run([sys.executable, "-B", str(tail / "tail_build.py"), "host", "--out", out], capture_output=True,
                               text=True, timeout=1800, check=False)
        if built.returncode:
            raise errors.Error(f"The Tailscale library did not build: {(built.stderr or built.stdout).strip()[-400:]}")
        node_binary.keep_library(Path(out) / node_binary.library_name(), state)


def loaded(library: Path) -> int:
    """Load ``library`` with every function the node asks for, and have it list this device's network interfaces, which starts its
    Go runtime and reaches no network. How many it listed."""
    try:
        api = ctypes.CDLL(str(library))
    except OSError as exc:
        raise errors.Error(f"{library.name} did not load: {exc}") from None
    for name in LOADED:
        getattr(api, f"ph_tail_{name}")
    api.ph_tail_interfaces.restype = ctypes.c_void_p
    api.ph_tail_free.argtypes = [ctypes.c_void_p]
    failure = ctypes.c_void_p()
    said = api.ph_tail_interfaces(ctypes.byref(failure))
    if failure.value or not said:
        raise errors.Error(f"{library.name} did not list the network interfaces.")
    listed = json.loads(ctypes.string_at(said))["interfaces"]
    api.ph_tail_free(said)
    return len(listed)


def check_library() -> str:
    """What a packaged app is checked with (`packaging/bundle_check.py`): the library is kept as the node gets it, then loaded."""
    with tempfile.TemporaryDirectory(prefix="poolhouse-tail-", ignore_cleanup_errors=True) as state:
        ensure_library(Path(state))
        kept = Path(state) / node_binary.TAILNET / node_binary.library_name()
        # the carried copy holds the same bytes, and loading it leaves nothing in the temporary folder held open
        count = loaded(node_binary.shipped_library() or kept)
    return f"tailnet: {kept.name} loads and lists {count} network interfaces"


if __name__ == "__main__":  # `poolhouse-headless -m poolhouse.pool_tailscale`
    try:
        say(check_library())
    except (errors.Error, OSError, AttributeError, ValueError) as exc:
        raise SystemExit(f"tailnet: {exc}") from None
