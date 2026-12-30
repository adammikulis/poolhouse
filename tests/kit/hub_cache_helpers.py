"""Helper fixtures for hub_cache setup in tests."""

from poolhouse import http


def hub_cache_full(monkeypatch, tmp_path):
    """Set up HF_HUB_CACHE, clear HF tokens, and patch http.check.
    
    Use for tests that need isolated hub cache and disabled real network checks.
    """
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGING_FACE_HUB_TOKEN", raising=False)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    monkeypatch.setattr(http, "check", lambda url: url)


def hub_cache_basic(monkeypatch, tmp_path):
    """Set up HF_HUB_CACHE and return the cache path.
    
    Use for tests that need only the hub cache directory without other setup.
    """
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    return tmp_path / "hub"
