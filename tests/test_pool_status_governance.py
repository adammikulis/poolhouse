"""A missing or malformed governance response must not look like no pool."""
import pytest

from poolhouse import errors
from poolhouse.api import pool


def governed(dispute=None):
    return {"mode": "governed", "name": "home", "epoch": 1, "charter_hash": "a" * 64,
            "admins": [], "floors": {"routine": "computer", "sensitive": "computer", "governance": "computer"}, "approved_from": "this computer", "thresholds": {}, "holds": {}, "pending": None,
            "dispute": dispute, "waiting_for_signers": [], "admission_signers": [], "refused": []}


@pytest.mark.parametrize("governance", [None, {}, [], {"mode": "unexpected"},
                                       {"mode": "unfounded"}, {"mode": "governed"},
                                       {"mode": "unfounded", "say": "none", "admins": []},
                                       {"mode": "unfounded", "say": "  "},
                                       governed({"say": ""}), governed({"say": "  "})])
def test_invalid_governance_is_not_reported_as_unfounded(monkeypatch, governance):
    monkeypatch.setattr(pool._node, "call", lambda *args, **kwargs: {
        "pool": "pool", "policy": "secure", "fingerprint": "device", "governance": governance,
    })
    with pytest.raises(errors.Error):
        pool.status()


def test_explicit_unfounded_and_disputed_governance_are_distinct(monkeypatch):
    raw = {"pool": "pool", "policy": "secure", "fingerprint": "device",
           "governance": {"mode": "unfounded", "say": "No pool yet."}}
    monkeypatch.setattr(pool._node, "call", lambda *args, **kwargs: raw)
    assert pool.status().governance == "unfounded"
    raw["governance"] = governed({"say": "The pool is disputed."})
    status = pool.status()
    assert status.governance == "governed"
    assert status.missing == "The pool is disputed."


@pytest.mark.parametrize("governance", [
    {"mode": "unfounded", "say": "No pool yet.", "future_detail": "available"},
    {**governed({"say": "The pool is disputed."}), "future_detail": "available"},
])
def test_additive_governance_fields_do_not_make_valid_status_unavailable(monkeypatch, governance):
    monkeypatch.setattr(pool._node, "call", lambda *args, **kwargs: {
        "pool": "pool", "policy": "secure", "fingerprint": "device", "governance": governance,
    })
    assert pool.status().governance == governance["mode"]
