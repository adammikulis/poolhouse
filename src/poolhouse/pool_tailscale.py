"""The founder's Tailscale credential and what the node needs from it (docs/tailscale.md).

The OAuth client secret is kept in a private file of the node's state, is sent only to Tailscale's API, and is never logged or given to
another device. An auth key is made when it is wanted, used once, and passed to the node in memory.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

from poolhouse import errors, node_launch
from poolhouse.files import writing
from poolhouse.http import Options, ServerError, open_stream
from poolhouse.platform import is_windows, private_file

API = "https://api.tailscale.com"
TAG = "tag:poolhouse"
KEY_LASTS_S = 900
"""How long a new auth key may be used: longer than the longest join-code window."""
_LIBRARIES = {"darwin": ("macos-arm64", "libpoolhousetail.dylib"), "linux": ("linux-amd64", "libpoolhousetail.so"),
              "win32": ("windows-amd64", "poolhousetail.dll")}


def _file(state: Path) -> Path:
    return state / "tailnet" / "oauth.json"


def configured(state: Path) -> bool:
    return _file(state).is_file()


def save(state: Path, client_id: str, secret: str, *, api: str = API, control: str = "") -> None:
    """Keep the credential, once it has made a key. ``api`` and ``control`` are Tailscale's own unless a test names others."""
    kept = {"client_id": client_id.strip(), "secret": secret.strip(), "api": api, "control": control}
    if not kept["client_id"] or not kept["secret"]:
        raise errors.Error("Paste both the client ID and the client secret.")
    _make_key(kept)  # a wrong credential is said now, not at the next device that joins
    _file(state).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with writing(_file(state)) as fresh:  # made readable by its owner alone
        private_file(fresh)
        fresh.write_text(json.dumps(kept), encoding="utf-8")


def mint(state: Path) -> tuple[str, str]:
    """A one-off auth key for one new device, and the control server it is for."""
    kept = json.loads(_file(state).read_text(encoding="utf-8"))
    return _make_key(kept), str(kept.get("control", ""))


def _post(url: str, data: bytes, headers: dict[str, str]) -> dict:
    """One answer of Tailscale's API. A failure is said without the request, which holds the secret, or the reply."""
    try:
        with open_stream(url, data=data, method="POST",
                         options=Options(headers=headers, timeout=30.0, follow_redirects=False)) as reply:
            return json.loads(reply.read(1 << 16))
    except (OSError, ValueError, ServerError) as exc:  # their messages carry the reply, which can repeat what was sent
        code = getattr(exc, "status", None)
        if code in (401, 403):
            raise errors.Error("Tailscale refused this client: check the ID and secret, that the client may write auth keys, "
                               f"and that its tag is {TAG}.") from None
        raise errors.Error(f"Tailscale's API did not answer{f' (HTTP {code})' if code else ''}: try again.") from None


def _make_key(kept: dict) -> str:
    form = urllib.parse.urlencode({"client_id": kept["client_id"], "client_secret": kept["secret"]}).encode()
    token = _post(f"{kept['api']}/api/v2/oauth/token", form, {"Content-Type": "application/x-www-form-urlencoded"}).get("access_token")
    body = {"capabilities": {"devices": {"create": {"reusable": False, "ephemeral": False, "preauthorized": True, "tags": [TAG]}}},
            "expirySeconds": KEY_LASTS_S}
    key = _post(f"{kept['api']}/api/v2/tailnet/-/keys", json.dumps(body).encode(),
                {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}).get("key")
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
