"""Another pool device's model request (`fleet.member_view`) may link a picture, sound or file at a public address: `carried` fetches each link and puts
its content inside the request (`httpguard` refuses a private address), so that the model server never fetches anything. What a request may
carry is checked in one place, `media.inline`, for a guest's request, a member's, a coding session's and the chat alike."""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

from poolhouse import httpguard

__all__ = ["carried", "fetched"]

_LINKS = ("image_url", "video_url", "audio_url", "file_url")
_MEDIA = ("image", "image_url", "input_image", "input_file", "document", "video_url", "input_video", "video", "audio_url", "file")
_PLACES = ("url", "image", "video", "path", "file_path", "file")
"""The fields of a media entry that name where its content is."""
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
