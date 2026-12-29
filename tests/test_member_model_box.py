"""The model of another device (``--on DEVICE``) asked from a closed Windows box, the box of a launch nobody at this computer drives: from the
box through its model relay, the launch's model bridge and the listener of `member_model`, with the real AppContainer and the real relay.

The box is the only Windows part under test. The call to the other device (`Member.inference`) is a stand-in that asks a server on this
computer's loopback: two real nodes carry it in test_member_models.py. NOT A MODEL, NOT A HARNESS: the server is the kit's visibly marked
plumbing server, `CANNED-NOT-A-MODEL`, and the program in the box is a script.
"""

from __future__ import annotations

import contextlib
import http.client
import textwrap
from dataclasses import replace
from types import SimpleNamespace

from poolhouse import isolation, member_model, serverkeys
from poolhouse.isolation.profile import base_python
from tests.isolation_kit import MARK, MODEL
from tests.test_isolation_windows import Rig, plan, rig  # noqa: F401 - the fixture

ASKS = """
# NOT A MODEL, NOT A HARNESS: one model call from inside the box, and one try at the launcher's own listener.
import http.client, json, os, socket, sys
base, listener, model = sys.argv[1], int(sys.argv[2]), sys.argv[3]
host, port = base.removeprefix("http://").split(":")
connection = http.client.HTTPConnection(host, int(port), timeout=60)
connection.request("POST", "/v1/responses", body=json.dumps({"model": model, "input": "hi"}),
                   headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY" if "OPENAI_API_KEY" in os.environ else "POOLHOUSE_API_KEY"],
                            "Content-Type": "application/json"})
answered = connection.getresponse()
print("status", answered.status)
print("said", answered.read().decode())
try:
    socket.create_connection(("127.0.0.1", listener), 3).close()
    print("listener connected")
except OSError:
    print("listener denied")
"""


def stand_in(port: int, asked: list) -> SimpleNamespace:
    """What `member_model._Use` holds of the other device, with its call answered by the server on ``port``."""

    @contextlib.contextmanager
    def inference(target, *, method, data, headers, timeout):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            asked.append((method, target, sorted(headers)))
            connection.request(method, target, body=data, headers=headers)
            yield connection.getresponse()
        finally:
            connection.close()

    member = SimpleNamespace(inference=inference, check_current=lambda: None)
    return SimpleNamespace(member=member, device="studio", model=MODEL, ended="", present=lambda: True)


def test_an_unattended_launch_asks_another_devices_model_through_its_relay(rig, tmp_path):  # noqa: F811
    asked = []
    listener = member_model._Listener(stand_in(rig.port, asked))
    url = listener.start()
    try:
        def render(context: isolation.Context) -> isolation.Rendering:
            script = str(context.file("session/asks.py"))
            return isolation.Rendering((base_python(), script, context.base_url, str(listener.port), MODEL),
                                       {"session/asks.py": textwrap.dedent(ASKS)})

        given = replace(plan(rig, tmp_path), harness="codex", render=render, upstream=url, key=serverkeys.for_url(url), driven_by="nobody")
        with isolation.prepare(given) as confinement:
            assert confinement.profile.policy.closed
            out, err = confinement.popen().communicate(timeout=120)
    finally:
        listener.stop()
    said = out.decode()
    assert confinement.process.returncode == 0, said + err.decode()
    assert "status 200" in said and MARK in said and "listener denied" in said, said
    [(method, target, fields)] = asked
    assert (method, target) == ("POST", f"/v1/responses?poolhouse_model={MODEL}") and "authorization" not in fields
