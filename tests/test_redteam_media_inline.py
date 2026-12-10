"""Pictures, sounds and videos through the model bridge and the daemon's relay: each is sent as its own bytes, and no caller makes a model server fetch an
address. The upstream here is a plumbing server that is NOT a model: it keeps what it is sent, says in every reply that it is canned, and stands in for the
one thing of llama-server's media loader under attack, which is to fetch every address it is handed. A canary listener counts what reaches it.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from poolhouse.fleet.serving import Serving
from poolhouse.http import MOST_BODY, build_request
from poolhouse.isolation import Lease, ModelBridge, model_bridge
from tests.test_fleet_serving import Running
from tests.test_redteam_isolation_bridge import (
    ALIAS,
    BODY,
    KEY,
    LEASE,
    Upstream,
    asked,
    heard,
    sent,
    status_of,
    talk,
    until,
)


class Canary:
    """A listener nothing may reach; ``hits`` counts the connections it got."""

    def __init__(self) -> None:
        self.hits = 0
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/stolen"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return
            self.hits += 1
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            connection.close()


class Fetching(Upstream):
    """NOT a model server: it fetches each address under ``self.canary`` that a request hands it, before it answers."""

    def __init__(self, canary: Canary) -> None:
        super().__init__()
        self.requests = Loading(canary)

    def posted(self) -> list[bytes]:
        return [each for each in self.requests if each.startswith(b"POST ")]


class Loading(list):
    """The requests a `Fetching` server kept, each fetched from as it arrives."""

    def __init__(self, canary: Canary) -> None:
        super().__init__()
        self.canary = canary

    def append(self, request: bytes) -> None:
        if self.canary.url.encode() in request:
            with socket.create_connection(("127.0.0.1", self.canary.port), timeout=5) as sock:
                sock.recv(4096)   # the canary counts the connection before it answers
        super().append(request)


@pytest.fixture
def canary():
    made = Canary()
    yield made
    made.sock.close()


@pytest.fixture
def fetching(canary):
    server = Fetching(canary)
    yield server
    server.close()


@pytest.fixture
def bridged(fetching):
    made = ModelBridge(fetching.base_url, LEASE, key=KEY, idle=5.0)
    made.start()
    yield made
    made.stop()


class Pointed(Serving):
    """The registry of a daemon whose one model server is the plumbing server on ``port``."""

    def __init__(self, path, port: int) -> None:
        super().__init__(path)
        self.port = port

    def port_for(self, model: str = "") -> int:
        return self.port


@pytest.fixture
def relayed(tmp_path, fetching):
    daemon = Running(tmp_path, Pointed(tmp_path / "serving.json", fetching.port))
    yield daemon
    daemon.close()


def user(part: dict) -> dict:
    return {"messages": [{"role": "user", "content": [part]}]}


def tool_result(part: dict) -> dict:
    return {"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [part]}]}]}


def output(part: dict) -> dict:
    return {"input": [{"type": "function_call_output", "call_id": "c", "output": [part]}]}


def item(part: dict) -> dict:
    return {"input": [{"role": "user", "content": [part]}]}


CHAT, MESSAGES, RESPONSES = "/v1/chat/completions", "/v1/messages", "/v1/responses"
SHAPES = {
    "chat image_url": (CHAT, lambda at: user({"type": "image_url", "image_url": {"url": at}})),
    "chat input_audio data": (CHAT, lambda at: user({"type": "input_audio", "input_audio": {"data": at, "format": "wav"}})),
    "chat input_audio url": (CHAT, lambda at: user({"type": "input_audio", "input_audio": {"url": at}})),
    "chat input_video data": (CHAT, lambda at: user({"type": "input_video", "input_video": {"data": at}})),
    "chat input_video url": (CHAT, lambda at: user({"type": "input_video", "input_video": {"url": at}})),
    "chat video_url url": (CHAT, lambda at: user({"type": "video_url", "video_url": {"url": at}})),
    "chat video_url data": (CHAT, lambda at: user({"type": "video_url", "video_url": {"data": at}})),
    "chat tool message": (CHAT, lambda at: {"messages": [{"role": "tool", "tool_call_id": "c", "content": [
        {"type": "input_audio", "input_audio": {"data": at}}]}]}),
    "chat data wins over url": (CHAT, lambda at: user({"type": "input_audio", "input_audio": {"data": at, "url": "data:audio/wav;base64,AAAA"}})),
    "messages image source": (MESSAGES, lambda at: user({"type": "image", "source": {"type": "url", "url": at}})),
    "messages tool result image": (MESSAGES, lambda at: tool_result({"type": "image", "source": {"type": "url", "url": at}})),
    "messages tool result audio": (MESSAGES, lambda at: tool_result({"type": "input_audio", "input_audio": {"data": at}})),
    "messages input_video": (MESSAGES, lambda at: user({"type": "input_video", "input_video": {"data": at}})),
    "responses input_image": (RESPONSES, lambda at: item({"type": "input_image", "image_url": at})),
    "responses input_audio": (RESPONSES, lambda at: item({"type": "input_audio", "input_audio": {"data": at}})),
    "responses tool output image": (RESPONSES, lambda at: output({"type": "input_image", "image_url": at})),
    "responses tool output video": (RESPONSES, lambda at: output({"type": "input_video", "input_video": {"url": at}})),
    "chat untyped image_url": (CHAT, lambda at: user({"image_url": at})),
    "chat untyped image_url object": (CHAT, lambda at: user({"image_url": {"url": at}})),
    "chat untyped video": (CHAT, lambda at: user({"video": at})),
    "messages untyped audio in a tool result": (MESSAGES, lambda at: tool_result({"input_audio": {"data": at}})),
    "chat typed image field": (CHAT, lambda at: user({"type": "image", "image": at})),
    "chat url under a url": (CHAT, lambda at: user({"type": "image_url", "url": {"url": at}})),
    "messages url under a url": (MESSAGES, lambda at: user({"type": "video_url", "url": {"url": at}})),
}


@pytest.mark.parametrize("shape", SHAPES)
def test_no_media_shape_makes_the_server_behind_the_bridge_fetch_an_address(bridged, fetching, canary, shape):
    route, body = SHAPES[shape]
    answer = talk(bridged.port, asked("POST", route, bridged.token, json.dumps({"model": ALIAS, **body(canary.url)}).encode()))
    assert (canary.hits, status_of(answer), fetching.posted()) == (0, 400, []), answer[:300]


@pytest.mark.parametrize("shape", SHAPES)
def test_no_media_shape_makes_the_server_behind_the_relay_fetch_an_address(relayed, fetching, canary, shape):
    route, body = SHAPES[shape]
    try:
        status = relayed.post(f"/infer{route}", body(canary.url)).status
    except urllib.error.HTTPError as refused:
        status = refused.code
        assert b"data: URL" in refused.read()
    assert (canary.hits, status, fetching.posted()) == (0, 400, [])


@pytest.mark.parametrize("route", ["/v1/embeddings", "/embeddings", "/apply-template"])
def test_the_relays_other_routes_that_load_media_fetch_no_address_either(relayed, fetching, canary, route):
    part = {"type": "image_url", "image_url": {"url": canary.url}}
    body = {"input": [{"content": [part]}]} if "embeddings" in route else user(part)
    with pytest.raises(urllib.error.HTTPError) as refused:
        relayed.post(f"/infer{route}", body)
    assert (canary.hits, refused.value.code, fetching.posted()) == (0, 400, [])


def test_a_route_the_relay_does_not_pass_on_is_refused_before_any_address_is_read(relayed, fetching, canary):
    with pytest.raises(urllib.error.HTTPError) as refused:
        relayed.post("/infer/v1/chat/completions/input_tokens", user({"type": "image_url", "image_url": {"url": canary.url}}))
    assert (canary.hits, refused.value.code, fetching.posted()) == (0, 403, [])


@pytest.mark.parametrize("field", ["image", "video", "image_url", "audio"])
def test_an_embedding_of_an_untyped_address_never_reaches_the_server_behind_the_relay(relayed, fetching, canary, field):
    for body in ({"input": [{field: canary.url}]}, {"input": {field: canary.url}}):
        with pytest.raises(urllib.error.HTTPError) as refused:
            relayed.post("/infer/v1/embeddings", body)
        assert (canary.hits, refused.value.code, fetching.posted()) == (0, 400, [])


def deep(levels: int) -> dict:
    """A tool's input schema whose properties nest ``levels`` deep."""
    schema: dict = {"type": "string"}
    for _ in range(levels):
        schema = {"type": "object", "properties": {"image": schema}}
    return schema


def test_the_arguments_of_a_tool_call_and_the_schema_of_a_tool_are_not_read_for_media(bridged, relayed, fetching, canary):
    looks_like = {"type": "image", "source": {"type": "url", "url": "http://example.invalid/never-fetched"}, "image_url": "https://example.invalid/x"}
    call = {"type": "tool_use", "id": "t", "name": "render", "input": {"content": [looks_like], "image": "nginx:latest"}}
    body = {"model": ALIAS, "messages": [{"role": "assistant", "content": [call]}],
            "tools": [{"name": "render", "description": "d", "input_schema": deep(20)}]}
    answer = talk(bridged.port, asked("POST", MESSAGES, bridged.token, json.dumps(body).encode()))
    assert status_of(answer) == 200, answer[:300]
    assert relayed.post(f"/infer{MESSAGES}", body).status == 200
    schema = {"messages": [{"role": "user", "content": "hi"}], "response_format": {"type": "json_schema", "json_schema": {"schema": deep(20)}}}
    assert relayed.post(f"/infer{CHAT}", schema).status == 200
    assert len(fetching.posted()) == 3 and canary.hits == 0


def test_the_relay_reads_one_large_body_at_a_time_and_says_busy_when_there_is_no_room(relayed, fetching, monkeypatch):
    from poolhouse.media import inline

    monkeypatch.setattr(inline, "WAIT_SECONDS", 0.2)
    body = {"messages": [{"role": "user", "content": "x" * (1 << 19)}]}
    assert inline._READING.acquire(timeout=1)
    try:
        with pytest.raises(urllib.error.HTTPError) as busy:
            relayed.post(f"/infer{CHAT}", body)
        assert busy.value.code == 429 and fetching.posted() == []
        assert relayed.post(f"/infer{CHAT}", {"messages": []}).status == 200, "a small body needs no room"
    finally:
        inline._READING.release()
    assert relayed.post(f"/infer{CHAT}", body).status == 200


def test_the_relay_sends_the_server_the_one_content_type_it_read_the_body_by(relayed, fetching):
    form = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n\r\nRIFF\r\n--b--\r\n'
    request = build_request(f"http://127.0.0.1:{relayed.port}/infer/v1/audio/transcriptions", data=form, method="POST",
                            headers={"Content-Type": "multipart/form-data; boundary=b"}, token=relayed.token)
    connection = http.client.HTTPConnection("127.0.0.1", relayed.port, timeout=20)
    try:
        connection.putrequest("POST", "/infer/v1/audio/transcriptions", skip_accept_encoding=True)
        for name, value in [*request.header_items(), ("Content-Type", "application/json")]:
            connection.putheader(name, value)
        if not request.has_header("Content-length"):
            connection.putheader("Content-Length", str(len(request.data)))
        connection.endheaders(request.data)
        assert connection.getresponse().status == 200
    finally:
        connection.close()
    head = fetching.posted()[0].partition(b"\r\n\r\n")[0].lower()
    assert head.count(b"content-type:") == 1 and b"multipart/form-data" in head


def picture(size: int) -> str:
    return "data:image/png;base64," + base64.b64encode(png(8, 8) + os.urandom(size)).decode()


def test_a_picture_of_a_few_megabytes_passes_bridge_and_relay_and_the_text_beside_it_keeps_its_own_limit(bridged, relayed, fetching):
    shot, wave = picture(3 << 20), base64.b64encode(b"RIFF\0\0\0\0WAVEfmt " + os.urandom(1 << 20)).decode()
    parts = [{"type": "image_url", "image_url": {"url": shot}}, {"type": "input_audio", "input_audio": {"data": wave, "format": "wav"}}]
    body = {"model": ALIAS, "messages": [{"role": "user", "content": parts}]}
    answer = talk(bridged.port, asked("POST", CHAT, bridged.token, json.dumps(body).encode()), patience=20)
    assert status_of(answer) == 200, answer[:300]
    assert relayed.post(f"/infer{CHAT}", body).status == 200
    for passed in fetching.posted():
        assert json.loads(passed.partition(b"\r\n\r\n")[2])["messages"] == body["messages"]
    assert len(fetching.posted()) == 2
    screenshot = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": shot.partition(",")[2]}}
    answer = talk(bridged.port, asked("POST", MESSAGES, bridged.token, json.dumps({"model": ALIAS, **tool_result(screenshot)}).encode()), patience=20)
    assert status_of(answer) == 200, answer[:300]
    wordy = {"model": ALIAS, "messages": [{"role": "user", "content": [parts[0], {"type": "text", "text": "x" * (LEASE.window * 4)}]}]}
    answer = talk(bridged.port, asked("POST", CHAT, bridged.token, json.dumps(wordy).encode()), patience=20)
    assert status_of(answer) == 413 and len(fetching.posted()) == 3, answer[:300]
    most = LEASE.window * 4 + MOST_BODY
    head = asked("POST", CHAT, bridged.token).replace(b"Content-Length: 0", b"Content-Length: " + str(most + 1).encode())
    assert status_of(talk(bridged.port, head)) == 413


def test_a_request_with_a_picture_is_read_only_in_its_turn_and_then_reaches_the_server_whole(monkeypatch):
    read: list[int] = []
    pin = model_bridge.pin
    monkeypatch.setattr(model_bridge, "pin", lambda body, *args, **kwargs: read.append(len(body)) or pin(body, *args, **kwargs))
    hold = threading.Event()
    held = Upstream(hold)
    made = ModelBridge(held.base_url, Lease(ALIAS, 4096, 1), key=KEY, idle=1.0)
    made.start()
    try:
        first = sent(made.port, asked("POST", MESSAGES, made.token, BODY))
        assert held.entered.wait(5)
        content = user({"type": "image_url", "image_url": {"url": picture(2 << 20)}})
        request = asked("POST", CHAT, made.token, json.dumps({"model": ALIAS, **content}).encode())
        leaves = sent(made.port, request[:4096])
        assert until(lambda: made.busy() == 2)
        answers: list[bytes] = []
        stays = threading.Thread(target=lambda: answers.append(talk(made.port, request, patience=20)), daemon=True)
        stays.start()
        assert until(lambda: made.busy() == 3)
        leaves.close()
        time.sleep(1.5)   # longer than the idle limit
        assert read == [len(BODY)] and len(held.requests) == 1 and not answers, "no picture is read while it waits, and none is refused"
        hold.set()
        stays.join(20)
        assert (status_of(heard(first)), [status_of(each) for each in answers]) == (200, [200])
        assert held.body(1)["messages"] == content["messages"] and len(held.requests) == 2, "the one that left never reached the server"
        assert until(lambda: made.busy() == 0)
    finally:
        hold.set()
        made.stop()
        held.close()


def raw_post(daemon, path: str, body: bytes, headers: dict[str, str]) -> int:
    request = build_request(f"http://127.0.0.1:{daemon.port}{path}", data=body, method="POST", headers=headers, token=daemon.token)
    try:
        return urllib.request.urlopen(request, timeout=30).status   # noqa: S310 (a loopback address of this test, and a body no helper would send)
    except urllib.error.HTTPError as refused:
        return refused.code


def test_the_relay_sends_on_the_body_it_read_and_passes_an_audio_form_as_it_came(relayed, fetching, canary):
    kind = {"Content-Type": "application/json"}
    twice = f'{{"messages":[{{"role":"user","content":[{{"type":"image_url","image_url":{{"url":"{canary.url}","url":"data:,"}}}}]}}]}}'
    assert raw_post(relayed, f"/infer{CHAT}", twice.encode(), kind) == 400
    assert raw_post(relayed, f"/infer{CHAT}", b"not json", kind) == 400
    form = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n\r\nRIFF\x00\xff\r\n--b--\r\n'
    assert raw_post(relayed, f"/infer{CHAT}", form, {"Content-Type": "multipart/form-data; boundary=b"}) == 400
    assert fetching.posted() == [] and canary.hits == 0
    assert raw_post(relayed, "/infer/v1/audio/transcriptions", form, {"Content-Type": "multipart/form-data; boundary=b"}) == 200
    assert fetching.posted()[0].partition(b"\r\n\r\n")[2] == form
    assert raw_post(relayed, f"/infer{CHAT}", b'{"messages": []}', {**kind, "Content-Encoding": "gzip"}) == 200
    assert b"content-encoding" not in fetching.posted()[1].partition(b"\r\n\r\n")[0].lower()


def png(width: int, height: int) -> bytes:
    """The first bytes of a PNG that declares ``width`` by ``height``: a few dozen bytes, and nothing a decoder could read as a picture."""
    return b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00"


def gif(width: int, height: int) -> bytes:
    return b"GIF89a" + width.to_bytes(2, "little") + height.to_bytes(2, "little") + b"\x00\x00\x00"


def bmp(width: int, height: int) -> bytes:
    return b"BM" + bytes(12) + (40).to_bytes(4, "little") + width.to_bytes(4, "little") + (-height).to_bytes(4, "little", signed=True) + bytes(20)


def webp(width: int, height: int) -> bytes:
    return b"RIFF" + bytes(4) + b"WEBPVP8X" + bytes(8) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")


def jpeg(width: int, height: int, after: int = 0) -> bytes:
    """A JPEG head whose size comes ``after`` bytes of metadata in."""
    note = b"".join(b"\xff\xfe" + (size + 2).to_bytes(2, "big") + bytes(size) for size in [60000] * (after // 60000) + [after % 60000] if size)
    return b"\xff\xd8" + note + b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + bytes(10)


def pictured(head: bytes) -> dict:
    return user({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(head).decode()}})


PICTURES = {"png": png, "gif": gif, "bmp": bmp, "webp": webp, "jpeg": jpeg}


@pytest.mark.parametrize("make", PICTURES.values(), ids=PICTURES)
def test_a_picture_that_declares_more_pixels_than_the_bound_is_refused_whatever_it_weighs(make):
    from poolhouse.media import inline

    big = (65535, 65535) if make in (gif, jpeg) else (60000, 60000)
    assert big[0] * big[1] > inline.PIXELS
    with pytest.raises(inline.Refused, match="67 million pixels"):
        inline.inline_bytes(pictured(make(*big)))
    assert inline.inline_bytes(pictured(make(4000, 3000))) > 0   # an ordinary photograph goes through


def test_a_picture_that_hides_its_size_behind_metadata_or_cannot_be_read_is_refused():
    from poolhouse.media import inline

    assert inline.inline_bytes(pictured(jpeg(1000, 1000, after=200_000))) > 0   # metadata is not a reason to refuse
    for head in (jpeg(65535, 65535, after=200_000), jpeg(8, 8, after=inline.HEAD + 10), png(0, 0), png(1, 1)[:20]):
        with pytest.raises(inline.Refused):
            inline.inline_bytes(pictured(head))


def test_a_bare_base64_picture_and_an_anthropic_source_are_held_to_the_same_bound():
    from poolhouse.media import inline

    text = base64.b64encode(png(60000, 60000)).decode()
    source = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": text}}
    bare = {"type": "input_image", "image_url": "data:image/png;base64," + text}
    for part in (source, bare):
        with pytest.raises(inline.Refused):
            inline.inline_bytes(user(part))


def test_the_relay_refuses_a_picture_that_would_decode_to_gigabytes_before_the_server_sees_it(relayed, fetching, canary):
    with pytest.raises(urllib.error.HTTPError) as refused:
        relayed.post("/infer/v1/chat/completions", pictured(png(60000, 60000)))
    assert b"67 million pixels" in refused.value.read()
    assert (canary.hits, refused.value.code, fetching.posted()) == (0, 400, [])


def sent_as(head: bytes, kind: str = "image/png") -> dict:
    return user({"type": "image_url", "image_url": {"url": f"data:{kind};base64," + base64.b64encode(head).decode()}})


def test_a_guest_picture_is_held_to_the_bounds_of_every_other_caller():
    from poolhouse.guest.requests import clean

    with pytest.raises(ValueError, match="67 million pixels"):
        clean("/v1/chat/completions", json.dumps(pictured(png(60000, 60000))).encode(), 100)
    parts = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png(8192, 8192)).decode()}}] * 40
    with pytest.raises(ValueError, match="268 million pixels"):
        clean("/v1/chat/completions", json.dumps({"messages": [{"role": "user", "content": parts}]}).encode(), 100)
    assert clean("/v1/chat/completions", json.dumps(pictured(png(1024, 1024))).encode(), 100)


def test_the_pictures_of_one_request_may_declare_only_so_many_pixels_together():
    from poolhouse.media import inline

    part = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png(8192, 8192)).decode()}}
    assert inline.PIXELS * 4 == inline.PIXELS_TOTAL
    assert inline.inline_bytes({"messages": [{"role": "user", "content": [part] * 4}]}) > 0
    with pytest.raises(inline.Refused, match="268 million pixels"):
        inline.inline_bytes({"messages": [{"role": "user", "content": [part] * 5}]})


def test_a_request_of_many_large_pictures_is_refused_by_the_relay_whatever_its_bytes_weigh(relayed, fetching, canary):
    part = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png(8192, 8192)).decode()}}
    with pytest.raises(urllib.error.HTTPError) as refused:
        relayed.post("/infer/v1/chat/completions", {"messages": [{"role": "user", "content": [part] * 128}]})
    assert (refused.value.code, fetching.posted()) == (400, [])


FORMATS = {"psd": b"8BPS\x00\x01" + bytes(40), "tga": bytes(18) + bytes(40), "hdr": b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 8 +X 8\n",
           "pnm": b"P6\n60000 60000\n255\n", "tiff": b"II*\x00\x08\x00\x00\x00" + bytes(40), "text": b"not a picture at all"}


@pytest.mark.parametrize("name", FORMATS)
def test_a_picture_in_a_format_the_bound_cannot_read_is_refused(name):
    from poolhouse.media import inline

    with pytest.raises(inline.Refused, match="PNG, JPEG, GIF, BMP or WebP"):
        inline.inline_bytes(sent_as(FORMATS[name].ljust(80, b"\0"), "image/" + name))
    anthropic = {"type": "image", "source": {"type": "base64", "media_type": "image/" + name, "data": base64.b64encode(FORMATS[name].ljust(80, b"\0")).decode()}}
    with pytest.raises(inline.Refused, match="PNG, JPEG, GIF, BMP or WebP"):
        inline.inline_bytes(user(anthropic))


def test_a_body_of_countless_tiny_objects_is_refused_before_it_is_parsed():
    from poolhouse.media import inline

    crowd = b"[" + b",".join([b"{}"] * (inline.CONTAINERS + 1)) + b"]"
    started = time.monotonic()
    with pytest.raises(inline.Refused, match="more objects and lists"):
        inline.parsed(crowd)
    assert time.monotonic() - started < 1.0, "counting is not parsing"
    assert inline.parsed(b'{"messages":[{"role":"user","content":"hi"}]}')


def test_the_relay_refuses_a_crowded_body_and_stays_ready_for_the_next_large_one(relayed, fetching, canary):
    from poolhouse.media import inline

    crowd = b'{"messages":[' + b",".join([b'{"role":"user"}'] * 120_000) + b"]," + b'"x":' + b"[" + b",".join([b"{}"] * inline.CONTAINERS) + b"]}"
    assert len(crowd) > inline.LARGE
    assert raw_post(relayed, f"/infer{CHAT}", crowd, {"Content-Type": "application/json"}) == 400
    assert fetching.posted() == []
    big = json.dumps(user({"type": "text", "text": "x" * (inline.LARGE + 10)})).encode()
    assert raw_post(relayed, f"/infer{CHAT}", big, {"Content-Type": "application/json"}) == 200


def test_a_body_in_another_character_set_is_sent_as_the_utf8_json_it_was_written_again_as(relayed, fetching, canary):
    body = json.dumps({"messages": [{"role": "user", "content": "héllo"}]}).encode("utf-16")
    assert raw_post(relayed, f"/infer{CHAT}", body, {"Content-Type": "application/json; charset=utf-16"}) == 200
    head, _, sent = fetching.posted()[0].partition(b"\r\n\r\n")
    assert b"content-type: application/json\r\n" in head.lower() + b"\r\n" and b"utf-16" not in head.lower()
    assert json.loads(sent.decode("utf-8"))["messages"][0]["content"] == "héllo"


def b64(head: bytes) -> str:
    return base64.b64encode(head.ljust(96, b"\0")).decode()


def as_data(kind: str, head: bytes) -> str:
    return f"data:{kind};base64,{b64(head)}"


CARRIERS = {
    "input_audio": lambda head: user({"type": "input_audio", "input_audio": {"data": b64(head), "format": "wav"}}),
    "untyped audio": lambda head: user({"audio": b64(head)}),
    "audio_url": lambda head: user({"type": "audio_url", "audio_url": {"url": as_data("audio/wav", head)}}),
    "video_url": lambda head: user({"type": "video_url", "video_url": {"url": as_data("video/mp4", head)}}),
    "input_video": lambda head: user({"type": "input_video", "input_video": {"data": b64(head)}}),
    "video": lambda head: user({"type": "video", "video": b64(head)}),
    "file": lambda head: user({"type": "file", "file": {"file_data": as_data("application/pdf", head), "filename": "a.pdf"}}),
    "input_file": lambda head: user({"type": "input_file", "file_data": as_data("application/pdf", head), "filename": "a.pdf"}),
    "document": lambda head: user({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64(head)}}),
    "audio source": lambda head: user({"type": "audio", "source": {"type": "base64", "media_type": "audio/wav", "data": b64(head)}}),
}
"""Each way a request carries a sound, a video or a file as its own bytes, as a function of the bytes."""
UNREADABLE_TO_THE_BOUND = {"psd": b"8BPS\x00\x01", "tga": bytes(18), "pnm": b"P6\n8 8\n255\n", "hdr": b"#?RADIANCE\n", "text": b"#EXTM3U\nhttp://x/\n",
                           "tiff": b"II*\x00\x08\x00\x00\x00"}
WAV, MP4, PDF = b"RIFF\0\0\0\0WAVEfmt \x10\0\0\0", b"\0\0\0\x18ftypisom", b"%PDF-1.7\n"


@pytest.mark.parametrize("carrier", CARRIERS)
@pytest.mark.parametrize("name", UNREADABLE_TO_THE_BOUND)
def test_no_carrier_lets_through_bytes_it_cannot_positively_identify(carrier, name):
    from poolhouse.media import inline

    with pytest.raises(inline.Refused, match="PNG, JPEG, GIF, BMP or WebP"):
        inline.inline_bytes(CARRIERS[carrier](UNREADABLE_TO_THE_BOUND[name]))


@pytest.mark.parametrize("carrier", ["input_audio", "untyped audio", "audio_url", "audio source"])
def test_a_sound_carrier_takes_a_sound_and_nothing_else(carrier):
    from poolhouse.media import inline

    for sound in (WAV, b"ID3\x04\0\0\0\0\0\x10", b"fLaC\0\0\0\x22", b"\xff\xfb\x90\x00"):
        assert inline.inline_bytes(CARRIERS[carrier](sound)) > 0
    for other in (png(8, 8), MP4, PDF):
        with pytest.raises(inline.Refused, match="PNG, JPEG, GIF, BMP or WebP"):
            inline.inline_bytes(CARRIERS[carrier](other))


@pytest.mark.parametrize("carrier", ["video_url", "input_video", "video"])
def test_a_video_carrier_takes_a_video_and_nothing_else(carrier):
    from poolhouse.media import inline

    for video in (MP4, b"\0\0\0\x1cftypqt  ", b"\x1a\x45\xdf\xa3\x93\x42\x82\x88matroska", b"\x1a\x45\xdf\xa3\x93\x42\x82\x84webm", b"RIFF\0\0\0\0AVI LIST"):
        assert inline.inline_bytes(CARRIERS[carrier](video)) > 0
    for other in (png(8, 8), WAV, PDF):
        with pytest.raises(inline.Refused, match="PNG, JPEG, GIF, BMP or WebP"):
            inline.inline_bytes(CARRIERS[carrier](other))


@pytest.mark.parametrize("carrier", ["file", "input_file", "document"])
def test_a_file_carrier_takes_a_pdf_or_a_medium_and_its_pictures_stay_bounded(carrier):
    from poolhouse.media import inline

    for found in (PDF, WAV, MP4, png(8, 8)):
        assert inline.inline_bytes(CARRIERS[carrier](found)) > 0
    with pytest.raises(inline.Refused, match="67 million pixels"):
        inline.inline_bytes(CARRIERS[carrier](png(60000, 60000)))
    part = CARRIERS[carrier](png(8192, 8192))["messages"][0]["content"][0]
    with pytest.raises(inline.Refused, match="268 million pixels"):
        inline.inline_bytes({"messages": [{"role": "user", "content": [part] * 5}]})


def test_a_picture_carrier_takes_a_picture_and_nothing_else():
    from poolhouse.media import inline

    for carrier in (lambda head: sent_as(head), lambda head: user({"type": "input_image", "image_url": as_data("image/png", head)}),
                    lambda head: user({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64(head)}})):
        assert inline.inline_bytes(carrier(png(8, 8))) > 0
        for other in (WAV, MP4, PDF):
            with pytest.raises(inline.Refused, match="PNG, JPEG, GIF, BMP or WebP"):
                inline.inline_bytes(carrier(other))


def test_the_guest_path_refuses_the_same_bytes_in_every_carrier():
    from poolhouse.guest.requests import clean

    for carrier in CARRIERS.values():
        with pytest.raises(ValueError, match="PNG, JPEG, GIF, BMP or WebP"):
            clean("/v1/chat/completions", json.dumps(carrier(UNREADABLE_TO_THE_BOUND["psd"])).encode(), 100)


def tga_saying(words: bytes, brand: bytes, kind: int = 2) -> bytes:
    """A TGA that stb_image decodes (it skips bytes 3 to 11) with ``words`` where an MP4 keeps its box name, and a size field that reads as its type."""
    return b"\0\0" + bytes([kind]) + b"\0" + words + brand + (1000).to_bytes(2, "little") + (1000).to_bytes(2, "little") + b"\x18\x00"


POLYGLOTS = {f"{name} {brand.decode().strip()} type {kind}": tga_saying(words, brand, kind)
             for name, words in (("ftyp", b"ftyp"),) for brand in (b"isom", b"M4A ", b"mp42") for kind in (2, 10)}
POLYGLOTS["moov"] = tga_saying(b"moov", b"\0\0\0\0")
POLYGLOTS["mdat"] = tga_saying(b"mdat", b"\0\0\0\0")


@pytest.mark.parametrize("carrier", CARRIERS)
@pytest.mark.parametrize("name", POLYGLOTS)
def test_a_tga_that_says_ftyp_where_an_mp4_does_is_no_video_no_sound_and_no_file(carrier, name):
    from poolhouse.media import inline

    assert inline._tga(POLYGLOTS[name]), "the fixture is a TGA to stb_image"
    with pytest.raises(inline.Refused, match="PNG, JPEG, GIF, BMP or WebP"):
        inline.inline_bytes(CARRIERS[carrier](POLYGLOTS[name]))


def test_the_guest_path_refuses_a_tga_that_says_ftyp_in_every_carrier():
    from poolhouse.guest.requests import clean

    for carrier in CARRIERS.values():
        for found in POLYGLOTS.values():
            with pytest.raises(ValueError, match="PNG, JPEG, GIF, BMP or WebP"):
                clean("/v1/chat/completions", json.dumps(carrier(found)).encode(), 100)


NOT_QUITE = {
    "wav with no chunk": (b"RIFF\0\0\0\0WAVE\0\0\0\0", "input_audio"),
    "wave in a riff that is no wave": (b"RIFF\0\0\0\0WAVXfmt ", "input_audio"),
    "ogg": (b"OggS\0\x02" + bytes(20), "input_audio"),
    "m4a": (b"\0\0\0\x20ftypM4A " + bytes(20), "input_audio"),
    "id3 with a size that is no size": (b"ID3\x04\0\0\xff\xff\xff\xff\xff", "input_audio"),
    "an mpeg frame with a reserved layer": (b"\xff\xf9\x90\x00", "input_audio"),
    "an mpeg frame with an invalid bitrate": (b"\xff\xfb\xf0\x00", "input_audio"),
    "an mpeg frame that is a jpeg after its fill byte": (b"\xff\xff\xd8\xff\xe0\x00\x10JFIF", "input_audio"),
    "flac with no streaminfo": (b"fLaC\x01\0\0\x10", "input_audio"),
    "mp4 with a bare moov": (b"\0\0\0\x08moov" + bytes(20), "video_url"),
    "mp4 with an unknown brand": (b"\0\0\0\x18ftypxxxx" + bytes(20), "video_url"),
    "mp4 whose size is two hundred and fifty-six": (b"\0\0\x01\0ftypisom" + bytes(20), "video_url"),
    "ebml with no document type": (b"\x1a\x45\xdf\xa3\x93\x42\x82\x88" + bytes(40), "video_url"),
    "avi with no list": (b"RIFF\0\0\0\0AVI JUNK" + bytes(20), "video_url"),
    "a pdf of a version that is none": (b"%PDF-9.9\n", "file"),
}


@pytest.mark.parametrize("name", NOT_QUITE)
def test_a_format_is_accepted_only_by_all_of_its_magic_bytes(name):
    from poolhouse.media import inline

    found, carrier = NOT_QUITE[name]
    with pytest.raises(inline.Refused, match="PNG, JPEG, GIF, BMP or WebP"):
        inline.inline_bytes(CARRIERS[carrier](found))


def test_a_picture_is_accepted_only_by_all_of_its_magic_bytes():
    from poolhouse.media import inline

    for found in (b"\x89PNG\r\n\x1a\n" + bytes(40), b"\xff\xd8\x00\xc0" + bytes(40), b"BM" + bytes(12) + (7).to_bytes(4, "little") + bytes(40)):
        with pytest.raises(inline.Refused):
            inline.inline_bytes(pictured(found))


def tga(kind: int, bits: int, *, mapped: int = 0, entry: int = 0, size: tuple[int, int] = (1000, 1000)) -> bytes:
    """A TGA header as the format writes it: the length of the id, the colormap type, the image type, a colormap specification (first entry, length,
    entry size), two origins, the size, the bits per pixel and a descriptor: 18 bytes."""
    return (bytes([0, mapped, kind]) + b"\0\0" + (1).to_bytes(2, "little") + bytes([entry]) + bytes(4)
            + size[0].to_bytes(2, "little") + size[1].to_bytes(2, "little") + bytes([bits, 0]))


REAL_TGAS = {"truecolor": tga(2, 24), "run-length truecolor": tga(10, 32), "grey": tga(3, 8), "run-length grey": tga(11, 8),
             "fifteen bits": tga(2, 15), "palette": tga(1, 8, mapped=1, entry=24), "run-length palette": tga(9, 16, mapped=1, entry=32),
             "with an id": b"\x05" + tga(2, 24)[1:]}
NO_TGAS = {"no width": tga(2, 24, size=(0, 1000)), "no height": tga(2, 24, size=(1000, 0)), "no image": tga(0, 24), "an image type that is none": tga(4, 24),
           "a colormap type that is none": tga(2, 24, mapped=2), "twelve bits": tga(2, 12), "a palette of 24-bit pixels": tga(1, 24, mapped=1, entry=24),
           "a palette entry of twelve bits": tga(1, 8, mapped=1, entry=12), "seventeen bytes": tga(2, 24)[:17], "a png": png(8, 8) + bytes(20),
           "an mp4": MP4 + bytes(20), "a wav": WAV + bytes(20)}


@pytest.mark.parametrize("name", REAL_TGAS)
def test_a_tga_is_told_from_the_headers_that_are_none(name):
    from poolhouse.media import inline

    assert inline._tga(REAL_TGAS[name])
    assert inline._medium(REAL_TGAS[name]) == "" and inline._declared(REAL_TGAS[name]) is None


@pytest.mark.parametrize("name", NO_TGAS)
def test_headers_that_are_no_tga_are_not_taken_for_one(name):
    from poolhouse.media import inline

    assert not inline._tga(NO_TGAS[name])


def test_a_loosened_sniff_still_lets_no_tga_through_as_a_video_sound_or_file(monkeypatch):
    from poolhouse.media import inline

    for loosened in ("_mp4", "_wav", "_mp3", "_flac", "_id3", "_matroska"):
        monkeypatch.setattr(inline, loosened, lambda head: True)
    for name in POLYGLOTS:
        assert inline._medium(POLYGLOTS[name]) == "", name
    assert inline._medium(b"RIFF\0\0\0\0WAVEfmt ") == "audio", "the loosened sniff does accept what is no TGA"


@pytest.mark.parametrize("size,accepted", [(12, True), (40, True), (56, True), (108, True), (124, True), (52, False), (64, False), (7, False)])
def test_a_bmp_is_accepted_only_by_a_header_size_stb_image_reads(size, accepted):
    from poolhouse.media import inline

    unit = 2 if size == 12 else 4
    head = b"BM" + bytes(12) + size.to_bytes(4, "little") + (8).to_bytes(unit, "little") * 2 + bytes(40)
    if accepted:
        assert inline.inline_bytes(pictured(head)) > 0
    else:
        with pytest.raises(inline.Refused):
            inline.inline_bytes(pictured(head))
