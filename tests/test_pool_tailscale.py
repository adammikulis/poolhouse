"""The founder's Tailscale client: kept private, sent only to the API, used to make one-off tagged keys.

The API here is a stand-in on loopback that answers as Tailscale's two endpoints do; no account and nothing off this machine.
"""
from __future__ import annotations

import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from poolhouse import errors, pool_tailscale

SECRET = "tskey-client-stand-in-secret"


@pytest.fixture
def api():
    asked: list[tuple[str, str, bytes]] = []

    class Stand(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            asked.append((self.path, self.headers.get("Authorization", ""), body))
            form = dict(urllib.parse.parse_qsl(body.decode()))
            if self.path == "/api/v2/oauth/token" and form.get("client_secret") != SECRET:
                status, answer = 401, {"message": f"bad secret {form.get('client_secret')}"}
            elif self.path == "/api/v2/oauth/token":
                status, answer = 200, {"access_token": "access-1"}
            else:
                status, answer = 200, {"key": "tskey-auth-one-off"}
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Stand)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", asked
    server.shutdown()
    server.server_close()


def test_the_client_is_kept_private_and_makes_one_off_tagged_keys(tmp_path, api):
    url, asked = api
    pool_tailscale.save(tmp_path, "id-1", SECRET, api=url)
    assert pool_tailscale.mint(tmp_path) == ("tskey-auth-one-off", "")
    kept = tmp_path / "tailnet" / "oauth.json"
    if os.name != "nt":
        assert kept.stat().st_mode & 0o777 == 0o600
    path, authorization, body = asked[-1]
    assert (path, authorization) == ("/api/v2/tailnet/-/keys", "Bearer access-1")
    made = json.loads(body)["capabilities"]["devices"]["create"]
    assert made == {"reusable": False, "ephemeral": False, "preauthorized": True, "tags": ["tag:poolhouse"]}


def test_a_wrong_secret_is_refused_without_repeating_it_and_is_not_kept(tmp_path, api):
    with pytest.raises(errors.Error) as refused:
        pool_tailscale.save(tmp_path, "id-1", "tskey-client-wrong", api=api[0])
    assert "refused this client" in str(refused.value) and "wrong" not in str(refused.value)
    assert not pool_tailscale.configured(tmp_path)
