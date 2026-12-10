"""``/ui/features``: the settings screen's list of experimental features, from a real daemon."""

from __future__ import annotations

import pytest
from test_fleet_ui import Serving

from poolhouse import features


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("POOLHOUSE_HOME", str(tmp_path / "home"))
    s = Serving(tmp_path)
    try:
        yield s
    finally:
        s.close()


def test_the_route_lists_every_feature_with_stage_risk_and_state(daemon):
    status, body, _ = daemon.call("/ui/features")
    assert status == 200
    by_name = {row["name"]: row for row in body["features"]}
    assert set(by_name) == set(features.FEATURES)
    assert by_name["test-runner-extras"]["stage"] == "experimental" and by_name["test-runner-extras"]["risk"]
    assert {row["name"] for row in body["features"] if row["enabled"]} == {"daily-checks"}, "only what the device does by itself is on"


def test_the_route_reads_the_daemons_own_settings_file(daemon):
    features.switch("test-runner-extras", True, root=str(daemon.ui.settings_path.parent))
    _, body, _ = daemon.call("/ui/features")
    assert {row["name"] for row in body["features"] if row["enabled"]} == {"daily-checks", "test-runner-extras"}


def test_the_route_changes_nothing(daemon):
    status, _, _ = daemon.call("/ui/features", method="POST", body={"name": "test-runner-extras", "enabled": True})
    assert status != 200 and not features.enabled("test-runner-extras", str(daemon.ui.settings_path.parent))


def test_the_page_carries_the_component_on_the_settings_screen(daemon):
    from poolhouse.fleet.page import render

    page = render()
    assert page.count("<feature-flags>") == 1 and 'customElements.define("feature-flags"' in page
