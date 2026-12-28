"""The `make_box` and `boxes` fixtures over `tests/kit/fleet_bench.py`.

A plugin (``pytest_plugins = ["tests.kit.fleet_boxes"]``), so no test module imports a fixture by name.
"""

from __future__ import annotations

import pytest

from tests.kit.fleet_bench import Box, G, a_box


@pytest.fixture
def make_box(tmp_path):
    """``make_box(name, room=..., **options)``: a `Box` under this test's folder, or under ``where``; every one is shut down, with the jobs still running in it, at the end."""
    made: list[Box] = []

    def make(name: str, *, where: str = "", **options) -> Box:
        made.append(a_box(tmp_path / where, name, **options))
        return made[-1]

    yield make
    for box in made:
        for job in list(box.runner.jobs.values()):
            if job.state in ("queued", "preparing", "running"):
                box.runner.stop(job.id, grace_s=5)
        box.runner.shutdown()
        box.httpd.shutdown()
        box.httpd.server_close()


@pytest.fixture
def boxes(make_box):
    """Two daemons announcing room and idle: ``roomy`` may use 96G, ``small`` 24G."""
    return [make_box("roomy", room=96 * G), make_box("small", room=24 * G)]
