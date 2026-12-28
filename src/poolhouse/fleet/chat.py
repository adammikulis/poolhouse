"""Where a conversation can be sent, and reading the reply."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from poolhouse.http import ServerError
from poolhouse.hub.capabilities import allows_chat, capabilities as model_capabilities

__all__ = ["ChatError", "Target", "find", "reply_parts", "targets"]

CHAT_PATH = "/v1/chat/completions"


class ChatError(ServerError):
    """The model server a conversation was sent to did not answer with a reply."""


@dataclass(frozen=True, slots=True)
class Target:
    """One model a conversation can be sent to."""

    model: str
    url: str
    token: str = ""
    member: str = ""
    alias: str = ""
    capabilities: dict[str, Any] = field(default_factory=model_capabilities)
    member_client: Callable[[], Any] | None = field(default=None, repr=False, compare=False)
    """For a model on another device, the `fleet.remote.Member` that reaches it over the connection pinned to its certificate."""

    @property
    def local(self) -> bool:
        return not self.member

    def public(self) -> dict[str, Any]:
        return {"model": self.model, "member": self.member, "local": self.local,
                'capabilities': self.capabilities,
                "path": self.alias if self.local and Path(self.alias).is_absolute() else ""}


def _capabilities(value):
    return value if isinstance(value, dict) and 'chat' in value else model_capabilities()


def targets(members: list[dict[str, Any]], serving: Any = None) -> list[Target]:
    """Every model this machine can reach, its own and the ones on the network; a member row's ``token`` is the secret to reach it."""
    out: list[Target] = []
    for served in (serving.live() if serving is not None else []):
        if not allows_chat(getattr(served, 'capabilities', None)):
            continue
        for model in served.models:
            out.append(Target(model=model,
                              url=f"http://127.0.0.1:{served.port}{CHAT_PATH}",
                              capabilities=_capabilities(getattr(served, 'capabilities', None)),
                              alias=next((name for name in served.aliases if Path(name).name == model), model)))
    here = {t.model for t in out}
    for beacon in members:
        if beacon.get("is_self"):
            continue
        base = str(beacon.get("base_url") or "").rstrip("/")
        if not base:
            continue
        for served in (beacon.get("device", {}).get("serving") or []):
            if not allows_chat(served.get('capabilities')):
                continue
            for model in (served.get("models") or []):
                if model in here:
                    continue
                out.append(Target(model=str(model),
                                  url=f"{base}/infer{CHAT_PATH}",
                                  token=str(beacon.get("token") or ""),
                                  member_client=beacon.get("member_client"),
                                  capabilities=_capabilities(served.get('capabilities')),
                                  member=str(beacon.get("name") or "")))
    out.sort(key=lambda t: (not t.local, t.member, t.model))
    return out


def find(available: list[Target], model: str) -> Target | None:
    """Resolve one exact advertised model or resource alias without guessing."""
    if not model:
        return None
    matches = [target for target in available if model in (target.model, target.alias)]
    return matches[0] if len(matches) == 1 else None


def reply_parts(raw: bytes) -> tuple[str, str]:
    """Return content and reasoning from streamed deltas."""
    out = []
    reasoning = []
    for line in raw.decode(errors="replace").splitlines():
        if not line.startswith("data:"):
            continue
        frame = line[5:].strip()
        if not frame or frame == "[DONE]":
            continue
        try:
            parsed = json.loads(frame)
        except ValueError:
            continue
        for choice in parsed.get("choices") or []:
            thought = ((choice.get("delta") or {}).get("reasoning_content")
                       or (choice.get("message") or {}).get("reasoning_content"))
            if thought:
                reasoning.append(str(thought))
            piece = ((choice.get("delta") or {}).get("content")
                     or (choice.get("message") or {}).get("content"))
            if piece:
                out.append(str(piece))
    return "".join(out), "".join(reasoning)
