"""A model request from somebody else carries its pictures, sound and files inside it. A model server fetches an ``http`` link, which would
let its sender reach into this computer's network, and may open a path, which would read this computer's files. A schema may refer only to
itself. A guest's request (`guest.requests`) is checked (`check`); another pool device's (`fleet.member_view`) has each public link fetched
first and put inside it (`carried`), then is checked the same way."""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

from poolhouse import httpguard

__all__ = ["carried", "check", "fetched", "untyped"]

_LINKS = ("image_url", "video_url", "audio_url", "file_url")
_MEDIA = ("image", "image_url", "input_image", "input_file", "document", "video_url", "input_video", "video", "audio_url", "file")
_PLACES = ("url", "image", "video", "path", "file_path", "file")
"""The fields of a media entry that name where its content is."""
_SOUND = ("input_audio", "audio")
_LOOSE = ("image", "images", "audio", "audios", "video", "videos")
"""Fields a model server takes media from outside a typed part."""
_DATA = ("image_data", "audio_data", "multimodal_data")
"""Fields that hold media wherever a request has them."""
MOST_DEPTH = 64
MOST_MEDIA = 20 * 1024 * 1024
"""Bytes one linked picture, sound or file may have."""
MOST_LINKS = 16

Fetch = Callable[[str], "tuple[str, bytes]"]
"""``(content type, content)`` of a link."""


def fetched(url: str) -> tuple[str, bytes]:
    """The content of the public link ``url``: `httpguard` refuses a private, loopback or link-local address, at every redirect, and no
    credential is sent."""
    got = httpguard.fetch(url, limits=httpguard.Limits(max_bytes=MOST_MEDIA, deadline_s=30.0))
    if got.status != 200:
        raise ValueError("a linked picture, sound or file could not be fetched")
    return got.headers.get("content-type", "application/octet-stream").split(";")[0].strip(), got.body


def _web(value: object) -> bool:
    return isinstance(value, str) and value.lower().startswith(("http://", "https://"))


def carried(value: Any, fetch: Fetch = fetched) -> Any:
    """``value`` (a decoded request) with the content of each web link of a media entry put inside it. What is no web link is left for
    `check` to judge, so a path is never opened here."""
    count = 0

    def held(url: str) -> tuple[str, str]:
        nonlocal count
        count += 1
        if count > MOST_LINKS:
            raise ValueError("the request links too many files")
        try:
            kind, content = fetch(url)
        except (httpguard.Refused, OSError) as exc:
            raise ValueError("a linked picture, sound or file could not be fetched from a public address") from exc
        return kind, base64.b64encode(content).decode()

    def data(url: str) -> str:
        kind, text = held(url)
        return f"data:{kind};base64,{text}"

    def walk(each: Any, depth: int) -> Any:
        if depth > MOST_DEPTH:
            raise ValueError("the request is nested too deeply")
        if isinstance(each, list):
            return [walk(one, depth + 1) for one in each]
        if not isinstance(each, dict):
            return each
        media = str(each.get("type", "")) in _MEDIA
        out = {}
        for key, one in each.items():
            if (key in _LINKS or (media and key in _PLACES)) and _web(one):
                out[key] = data(one)
            elif (key in _LINKS or (media and key in _PLACES)) and isinstance(one, dict) and _web(one.get("url")):
                out[key] = {**one, "url": data(one["url"])}
            elif media and key == "source" and isinstance(one, dict) and one.get("type") == "url" and _web(one.get("url")):
                kind, text = held(one["url"])
                out[key] = {"type": "base64", "media_type": kind, "data": text}
            elif key == "input" and each.get("type") == "tool_use":
                out[key] = one
            else:
                out[key] = walk(one, depth + 1)
        return out

    return walk(value, 0)


def _held_here(value: object) -> bool:
    if isinstance(value, dict):
        if "path" in value or "file_path" in value:
            return False
        value = value.get("url", value.get("data"))
        if value is None:
            return True
    return isinstance(value, str) and value.startswith("data:")


def _encoded(value: object) -> bool:
    """Whether ``value`` is content itself in base64, as a sound part carries it: never a path or a link."""
    if isinstance(value, dict):
        value = value.get("data", value.get("url"))
        if value is None:
            return True
    if not isinstance(value, str):
        return False
    if value.startswith("data:"):
        return True
    if len(value) < 64 or len(value) % 4:
        return False
    try:
        base64.b64decode(value, validate=True)
    except ValueError:
        return False
    return True


def check(value: Any, depth: int = 0) -> None:
    """Raise `ValueError`, quoting nothing of it, when ``value`` (a decoded request) names content anywhere but inside itself."""
    if depth > MOST_DEPTH:
        raise ValueError("the request is nested too deeply")
    if isinstance(value, list):
        for one in value:
            check(one, depth + 1)
        return
    if not isinstance(value, dict):
        return
    if "$ref" in value and isinstance(value["$ref"], str) and not value["$ref"].startswith("#"):
        raise ValueError("a schema may refer only to itself")
    kind = str(value.get("type", ""))
    media = kind in _MEDIA
    for key, one in value.items():
        if key in _LINKS and not _held_here(one):
            raise ValueError("pictures, sound and files are sent inside the request, never as a link")
        if media and ((key in _PLACES and not _held_here(one))
                      or (key == "source" and not (isinstance(one, dict) and one.get("type") in ("base64", "text")))):
            raise ValueError("pictures, sound and files are sent inside the request, never as a link")
        if kind in _SOUND and key in _SOUND and not _encoded(one):
            raise ValueError("sound is sent inside the request, never as a path or a link")
        if key in _DATA and not all(_encoded(row) for row in (one if isinstance(one, list) else [one])):
            raise ValueError("pictures, sound and files are sent inside the request, never as a path or a link")
        if not (key == "input" and value.get("type") == "tool_use"):   # a tool call's own arguments are data, read by nobody here
            check(one, depth + 1)


def untyped(asked: dict) -> None:
    """Raise `ValueError` for media a model server would take outside a typed part: in a message part with no type, or a request's own
    ``images``, ``audio`` or ``image_data``. Each must be the content itself."""
    parts = [part for message in asked.get("messages") or () if isinstance(message, dict) and isinstance(message.get("content"), list)
             for part in message["content"]]
    for held in (asked, *(part for part in parts if isinstance(part, dict) and not part.get("type"))):
        for key in _LOOSE:
            if key not in held:
                continue
            rows = held[key] if isinstance(held[key], list) else [held[key]]
            if not all(_encoded(row) for row in rows):
                raise ValueError("pictures, sound and files are sent inside the request, never as a path or a link")
