"""Plumbing only: ``serve()`` resolves ``draft="auto"`` and ``mmproj="auto"`` before leasing.

A manager object that records the spec ``lease`` is given (with ``release``, ``detach`` and
``backend.binary = None``), model and projector files in ``tmp_path``, no server and no network.

Cases:
- ``mmproj="auto"`` leases the ``mmproj-*.gguf`` beside the model, and none when there is none
- ``draft="auto"`` with no head beside a local model leases ``draft=None``, never "auto"
- a named path is passed unchanged
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from poolhouse.serve.backend import ServerInfo, ServerSpec
from poolhouse.serve.manager import serve


class RecordingManager:
    """A manager that records what ``lease`` is asked for and returns a `ServerInfo`."""

    def __init__(self) -> None:
        self.leased: list[ServerSpec] = []
        self.released: list[ServerInfo] = []
        self.detached: list[ServerInfo] = []
        self.backend = self._Backend()

    class _Backend:
        @property
        def binary(self) -> None:
            return None

    def lease(self, spec: ServerSpec, **kwargs) -> ServerInfo:
        self.leased.append(spec)
        return ServerInfo(
            base_url=f"http://127.0.0.1:{spec.port}",
            port=spec.port,
            pid=None,
            backend="test",
            adopted=False,
        )

    def release(self, info: ServerInfo) -> None:
        self.released.append(info)

    def detach(self, info: ServerInfo) -> None:
        self.detached.append(info)


@pytest.fixture
def manager():
    return RecordingManager()


@pytest.fixture
def model_file(tmp_path):
    path = tmp_path / "model.gguf"
    path.write_bytes(b"GGUF" + b"\x00" * 64)
    return path


@pytest.fixture
def projector_file(tmp_path):
    path = tmp_path / "mmproj-BF16.gguf"
    path.write_bytes(b"GGUF" + b"\x00" * 64)
    return path


def test_mmproj_auto_finds_projector(manager, model_file, projector_file):
    """``mmproj="auto"`` leases the ``mmproj-*.gguf`` beside the model."""
    with serve(str(model_file), port=9000, manager=manager, mmproj="auto"):
        pass

    assert len(manager.leased) == 1
    assert manager.leased[0].mmproj == str(projector_file)


def test_mmproj_auto_when_no_projector(manager, model_file):
    """``mmproj="auto"`` leases ``None`` when there is no projector beside the model."""
    with serve(str(model_file), port=9001, manager=manager, mmproj="auto"):
        pass

    assert len(manager.leased) == 1
    spec = manager.leased[0]
    assert spec.mmproj is None


def test_draft_auto_with_no_head(manager, model_file):
    """``draft="auto"`` with no head beside a local model leases ``draft=None``, never "auto"."""
    with serve(str(model_file), port=9002, manager=manager, draft="auto"):
        pass

    assert len(manager.leased) == 1
    spec = manager.leased[0]
    assert spec.draft is None


def test_named_draft_passes_through(manager, model_file, projector_file):
    """A named path is passed unchanged."""
    named_draft = str(projector_file.parent / "draft.gguf")
    named_mmproj = str(projector_file)

    with serve(str(model_file), port=9003, manager=manager,
               draft=named_draft, mmproj=named_mmproj):
        pass

    assert len(manager.leased) == 1
    spec = manager.leased[0]
    assert spec.draft == named_draft
    assert spec.mmproj == named_mmproj


def test_notes_are_said(manager, model_file):
    """The reason a projector was not found reaches ``say``."""
    said: list[str] = []
    with serve(str(model_file), port=9004, manager=manager, mmproj="auto", say=said.append):
        pass

    assert any("no vision projector" in line for line in said)


def test_only_draft_mmproj_and_spec_type_change(manager, model_file, projector_file):
    """Resolving 'auto' leaves every other field of the spec as it was asked."""
    asked = ServerSpec(model=str(model_file), port=9005, context=4096, parallel=3, mmproj="auto")
    with serve(str(model_file), port=9005, manager=manager, context=4096, parallel=3, mmproj="auto"):
        pass

    assert manager.leased == [replace(asked, mmproj=str(projector_file))]


def test_neither_auto_leases_the_spec_as_asked(manager, model_file):
    """A spec that asks for neither is leased as built, with no resolving and no notes."""
    said: list[str] = []
    with serve(str(model_file), port=9006, manager=manager, context=4096, say=said.append):
        pass

    assert manager.leased == [ServerSpec(model=str(model_file), port=9006, context=4096)]
    assert said == []


def test_core_serve_and_fit_answer_draft_auto_before_the_memory_is_admitted(model_file):
    from poolhouse import core

    asked = core._spec(model_file, 4096, 0, {"draft": "auto"})
    assert asked.draft is None, "no head beside the model: the word is not left for the server to open as a file"
    assert core._spec(model_file, 4096, 0, {"draft": "named.gguf"}).draft == "named.gguf"
    assert core._spec(model_file, 4096, 0, {}).draft is None
