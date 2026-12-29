"""A provider's address becomes the URL requests go to, and a key never crosses a network in plain http.

Every key here is made up and every other machine is a ``.test`` name, which never resolves: nothing is sent anywhere but to the canned
server on this machine's loopback address, whose replies say it is not a model.
"""

from __future__ import annotations

import asyncio

import pytest

from poolhouse import macauth
from poolhouse.bench.backends import client_for
from poolhouse.client import Client, Transport, embed
from poolhouse.client.rerank import rerank
from poolhouse.decide import DecideError
from poolhouse.decide.logprob import Chat, LogprobDecider
from poolhouse.httpguard import ALLOW_ENV

KEY = "made-up-key-4f1c"
ELSEWHERE = "http://models.example.test:9"


@pytest.mark.parametrize("host", ["api.openai.com", "models.example.test:9"])
def test_an_openai_program_url_with_a_key_is_reached_over_https(host):
    built = client_for(f"openai://{host}/pellard-9b", transport=Transport(api_key=KEY))
    assert (built.base_url, built.api, built.model) == (f"https://{host}", "openai", "pellard-9b")


def test_the_hosted_openai_program_url_is_https_with_no_key_too():
    assert client_for("openai://api.openai.com/pellard-9b").base_url == "https://api.openai.com"


def _client(url):
    return Client(url, transport=Transport(api_key=KEY))


def _program(url):
    return client_for(url, transport=Transport(api_key=KEY))


@pytest.mark.parametrize(("build", "url"), [(_client, ELSEWHERE), (_client, "http://10.0.0.7:8000/v1"), (_client, "http://0.0.0.0:8000"),
                                            (_program, "ollama://models.example.test:9/pellard-9b")])
def test_a_key_is_refused_over_plain_http_to_another_machine(build, url):
    with pytest.raises(ValueError, match="plain http") as refused:
        build(url)
    assert KEY not in str(refused.value)
    secret = macauth.derive(b"made-up shared key")   # signs a request and is never sent, so it goes where a key may not
    assert Client(ELSEWHERE, transport=Transport(api_key=secret)).base_url == ELSEWHERE


@pytest.mark.parametrize("ending", ["/v1", "/v1/"])
def test_a_base_url_ending_in_v1_asks_under_v1_once_and_loopback_takes_the_key(canned_servers, ending):
    server = canned_servers("pellard-9b")
    server.api_key = KEY
    client = Client(server.base_url + ending, transport=Transport(api_key=KEY))
    assert client.chat([{"role": "user", "content": "hi"}]).content
    assert len(server.sent_to("/v1/chat/completions")) == 1
    assert not [path for _method, path, _body in server.requests if path.startswith("/v1/v1")]


def test_the_hosted_openai_base_url_ending_in_v1_loses_it():
    client = Client("https://api.openai.com/v1")
    assert (client.base_url, client.api) == ("https://api.openai.com", "openai")
    assert Client("https://openrouter.example.test/api/v1").base_url == "https://openrouter.example.test/api"
    assert Client("http://v1").base_url == "http://v1"


def test_embed_and_rerank_ask_under_v1_once(canned_servers):
    server = canned_servers("pellard-9b")
    assert len(embed("hi", base_url=f"{server.base_url}/v1")) == 1
    assert len(rerank("hi", ["a", "b"], base_url=f"{server.base_url}/v1")) == 2
    assert [path for method, path, _body in server.requests if method == "POST"] == ["/v1/embeddings", "/v1/rerank"]


def test_the_logprob_decider_refuses_a_key_over_plain_http_to_a_host_the_operator_named(monkeypatch):
    monkeypatch.setenv(ALLOW_ENV, "models.example.test")
    with pytest.raises(DecideError, match="plain http") as refused:
        LogprobDecider(Chat(ELSEWHERE, key=KEY))
    assert KEY not in str(refused.value)
    assert LogprobDecider(Chat("https://models.example.test:9/v1", key=KEY)).base_url == "https://models.example.test:9"


@pytest.mark.parametrize("how", [{"bearer": KEY}, {"bearer": lambda: KEY}, {"headers": {"X-API-Key": KEY}},
                                 {"bearer": macauth.derive(b"made-up shared key")}])
def test_an_mcp_server_elsewhere_is_not_handed_a_credential_in_plain_http(how):
    pytest.importorskip("mcp")
    from poolhouse.agent import McpTools

    async def connect() -> None:
        async with McpTools.http(f"{ELSEWHERE}/mcp", **how):
            pass

    with pytest.raises(ValueError, match="plain http") as refused:
        asyncio.run(connect())
    assert KEY not in str(refused.value)
