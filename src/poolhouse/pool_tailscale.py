"""The founder's Tailscale credential and what the node needs from it (docs/tailscale.md).

The OAuth client is kept wrapped under the OS keystore, sent only to Tailscale's API, and never logged or given to another device.
An auth key is made for a join this device accepted, used once, and passed to the node in memory. None is made while the tailnet's
access policy lets a tagged device reach more than the pool.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

from poolhouse import credentials, errors, node_launch
from poolhouse.files import writing
from poolhouse.http import Options, ServerError, open_stream
from poolhouse.platform import is_windows

API = "https://api.tailscale.com"
TAG = "tag:poolhouse"
KEY_LASTS_S = 300
"""How long a new auth key may be used: the device it is for is asking for it."""
NAME = "TAILSCALE_OAUTH_CLIENT"
POOL_PORT = 7447
_LIBRARIES = {"darwin": ("macos-arm64", "libpoolhousetail.dylib"), "linux": ("linux-amd64", "libpoolhousetail.so"),
              "win32": ("windows-amd64", "poolhousetail.dll")}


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


def _never_a_pool_device(source: str) -> bool:
    """Whether a rule's source cannot mean a device tagged `tag:poolhouse`. Anything not known to (an address, a host alias, `*`,
    `autogroup:tagged`) is taken to."""
    return "@" in source or source.startswith("group:") or source in _USERS or (source.startswith("tag:") and source != TAG)


def open_policy(policy: dict, ports: set[int]) -> str:
    """Why ``policy`` lets a device tagged `tag:poolhouse` reach more than the other such devices on ``ports``; empty when it does
    not. A policy with neither `grants` nor `acls` is Tailscale's allow-all."""
    if "grants" not in policy and "acls" not in policy:
        return "The access policy has no rules of its own, so every device reaches every device."
    allowed = {str(port) for port in ports}
    rules = [(rule, rule.get("dst", []), rule.get("ip", [])) for rule in policy.get("grants") or []]
    for rule in policy.get("acls") or []:
        split = [str(dst).rsplit(":", 1) for dst in rule.get("dst", rule.get("ports", []))]
        rules.append((rule, [d[0] for d in split], [p for d in split for p in (d[-1].split(",") if len(d) == 2 else ["*"])]))
    for rule, destinations, carried in rules:
        sources = [str(s) for s in rule.get("src", rule.get("users", []))]
        if all(map(_never_a_pool_device, sources)) or not carried:
            continue
        if any(d != TAG for d in destinations) or any(str(c).removeprefix("tcp:") not in allowed for c in carried):
            return (f"A rule with the source {', '.join(sources)} lets the pool's devices reach {', '.join(map(str, destinations))}. "
                    "Change its source to autogroup:member.")
    if any(not all(map(_never_a_pool_device, map(str, rule.get("src", [])))) for rule in policy.get("ssh") or []):
        return "An SSH rule lets the pool's devices sign in to others. Change its source to autogroup:member."
    return ""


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


def ensure_library(state: Path) -> None:
    """Put the Tailscale library in the node's state the first time it is wanted, built from this source (`tail_build.py` fetches its
    pinned Go itself). Android's app package carries it."""
    if hasattr(sys, "getandroidapilevel"):
        return
    target, name = _LIBRARIES["win32" if is_windows() else sys.platform]
    have = state / "tailnet" / name
    if have.is_file():
        return
    tail = node_launch.SOURCE / "app" / "poolhouse-tail"
    if not (tail / "tail_build.py").is_file():
        raise errors.Error(f"This installation carries no Tailscale library and no source to build it from ({tail} is missing).")
    built = subprocess.run([sys.executable, str(tail / "tail_build.py"), target], capture_output=True, text=True, timeout=1800, check=False)
    if built.returncode:
        raise errors.Error(f"The Tailscale library did not build: {(built.stderr or built.stdout).strip()[-400:]}")
    have.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copy2(tail / "out" / target / "NOTICES.txt", have.parent / "NOTICES.txt")
    with writing(have) as fresh:
        shutil.copy2(tail / "out" / target / name, fresh)
