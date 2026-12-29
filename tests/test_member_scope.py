"""What a guest of the pool reaches on a member's daemon (`fleet.member_scope`): model calls, and nothing else.

PLUMBING ONLY: the node's replies about the two devices are canned at its wire (`test_fleet_tls.service_authority`); the TLS, the daemon
and the request signing around them are real, and no model server or model runs.
"""

from __future__ import annotations

import json

import pytest
from test_fleet_tls import forget_pins, serve, service_authority, stop  # noqa: F401  (fixtures)

from poolhouse import http
from poolhouse.fleet import member_scope, tls
from poolhouse.fleet.remote import Member
from poolhouse.fleet.serving import Serving

EVERYTHING_ELSE = [("GET", "/jobs"), ("POST", "/jobs"), ("GET", "/bench"), ("POST", "/bench"), ("GET", "/files"), ("GET", "/files/shared/a.txt"),
                   ("PUT", "/files/a.txt"), ("DELETE", "/files/a.txt"), ("GET", "/availability"), ("POST", "/availability"), ("GET", "/models"),
                   ("POST", "/models/get"), ("POST", "/serve"), ("POST", "/decide"), ("GET", "/speech/providers"), ("POST", "/speech"),
                   ("POST", "/fetch"), ("GET", "/fetch"), ("GET", "/workspace/v1/projects"), ("POST", "/agent-runs"), ("POST", "/leases/end"),
                   ("GET", "/infer/slots"), ("GET", "/infer/metrics"), ("POST", "/infer/v1/completions"), ("POST", "/infer/v1/embeddings"),
                   ("POST", "/infer/v1/chat/completions?id_slot=0"), ("GET", "/studio/devices"), ("GET", "/a-route-added-later")]
MODEL_CALLS = [("GET", "/health"), ("GET", "/leases"), ("POST", "/leases"), ("POST", "/leases/" + "a" * 32 + "/renew"),
               ("GET", "/infer/v1/models"), ("GET", "/infer/v1/models?poolhouse_model=qwen"), ("POST", "/infer/v1/chat/completions"),
               ("POST", "/infer/v1/messages/count_tokens"), ("POST", "/infer/v1/responses")]


def test_the_list_of_what_a_guest_reaches_holds_model_calls_only():
    assert [call for call in MODEL_CALLS if not member_scope.allows(*call)] == []
    assert [call for call in EVERYTHING_ELSE if member_scope.allows(*call)] == []
    assert [call for call in MODEL_CALLS + EVERYTHING_ELSE if member_scope.allows(*call, host_is_guest=True)] == [("GET", "/health")]


class Loaded(Serving):
    """PLUMBING ONLY: a port for a model server that no call here reaches: each is refused before it is passed on."""

    def port_for(self, model: str = "") -> int:
        return 9


@pytest.fixture
def called(tmp_path, service_authority):  # noqa: F811
    """A daemon and the calling device's `Member` for it; ``role`` sets what the node says either device is."""
    rows, _nodes = service_authority
    httpd, runner, token = serve(tmp_path, tls.identity(tmp_path / "server", "server"), service_authority,
                                 serving=Loaded(tmp_path / "serving.json"))
    endpoint = f"https://127.0.0.1:{httpd.server_port}"
    http.pin(f"127.0.0.1:{httpd.server_port}", tls.pinned_context(tls.identity(tmp_path / "server", "server").beacon))

    def role(caller="owner", serving_device="owner"):
        rows[0]["role"], rows[1]["role"] = caller, serving_device
        return Member(endpoint, token)

    yield role
    stop(httpd, runner)


def refused(call) -> str:
    with pytest.raises(http.ServerError) as error:
        call()
    return str(error.value)


def test_a_guest_is_refused_the_daemon_s_work_and_an_owner_s_device_is_not(called):
    assert called().jobs() == []
    guest = called("guest")
    held = [lambda action=action: guest._json("POST", "/availability", {"action": action}) for action in ("pause", "resume", "reserve", "release")]
    for call in (guest.jobs, guest.models, lambda: guest.submit("status"), guest.speech, guest.availability, *held):
        assert member_scope.GUEST_REFUSAL in refused(call)
    assert set(guest.health()) <= {"ok", "name", "serving"}, "nothing of the computer or its work"
    assert "slots" in called().health()


def test_a_guest_s_model_call_sets_no_slot_cache_or_adapter_and_names_no_link(called):
    guest = called("guest")

    def ask(**extra):
        data = json.dumps({"messages": [{"role": "user", "content": "hi"}], **extra}).encode()
        return guest.inference("/v1/chat/completions", method="POST", data=data, headers={"Content-Type": "application/json"}, timeout=10)

    for name in ("id_slot", "cache_prompt", "slot_save_path", "lora"):
        assert f"does not set {name}" in refused(lambda name=name: ask(**{name: 1}))
    link = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}]
    assert "not as a link" in refused(lambda: ask(messages=link))


def test_a_computer_that_is_a_guest_does_nothing_for_the_pool_s_other_devices(called):
    owner = called("owner", "guest")
    assert member_scope.GUEST_HOST_REFUSAL in refused(owner.jobs)
    assert owner.health()["ok"] is True
