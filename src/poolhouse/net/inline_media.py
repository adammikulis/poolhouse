"""A model request from somebody else carries its pictures, sound and files inside it. A model server fetches an ``http`` link, which would let
its sender reach into this computer's network, and may open a path, which would read this computer's files. A schema may refer only to
itself. Both a guest's request (`guest.requests`) and another pool device's (`fleet.member_view`) are checked here."""

from __future__ import annotations

from typing import Any

__all__ = ["check"]

_LINKS = ("image_url", "video_url", "audio_url", "file_url")
_MEDIA = ("image", "image_url", "input_image", "input_file", "document", "video_url", "input_video", "video")
_PLACES = ("url", "image", "video", "path", "file_path")
"""The fields of a media entry that name where its content is."""
MOST_DEPTH = 64


def _held_here(value: object) -> bool:
    if isinstance(value, dict):
        value = value.get("url", value.get("data"))
        if value is None:
            return True
    return isinstance(value, str) and value.startswith("data:")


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
    media = str(value.get("type", "")) in _MEDIA
    for key, one in value.items():
        if key in _LINKS and not _held_here(one):
            raise ValueError("pictures, sound and files are sent inside the request, never as a link")
        if media and ((key in _PLACES and not _held_here(one))
                      or (key == "source" and not (isinstance(one, dict) and one.get("type") in ("base64", "text")))):
            raise ValueError("pictures, sound and files are sent inside the request, never as a link")
        if not (key == "input" and value.get("type") == "tool_use"):   # a tool call's own arguments are data, read by nobody here
            check(one, depth + 1)
