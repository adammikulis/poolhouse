"""What the model pull and publisher trust tests share."""

from __future__ import annotations

from pathlib import Path

from net_site import gguf_bytes

from poolhouse import http, sentinel


def hub_cache(monkeypatch, tmp_path: Path) -> Path:
    """The Hugging Face hub cache of this test, returned."""
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    return tmp_path / "hub"


def open_hub_cache(monkeypatch, tmp_path: Path) -> None:
    """``hub_cache`` with no token of the person's and no refusal of the hub a test serves."""
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)
    monkeypatch.setattr(http, "check", lambda url: url)
    hub_cache(monkeypatch, tmp_path)


def repos(name: str = "unsloth/thing-GGUF", seed: int = 1, file: str = "thing-Q4_K_M.gguf") -> dict:
    """A fake Hub repository holding one GGUF file with a deterministic size."""
    return {name: {file: gguf_bytes(extra=4096 + seed)}}


def pins():
    return sentinel.default().manifest.pins()
