"""The event a notification hook is given on its input, of any length, without its long members.

The reader (`poolhouse/workspace/hook_event.py` of this checkout) is loaded by its path, so neither the package nor what it
depends on has to import under the Python a hook runs with, and a hook that runs at every tool call loads little else.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src" / "poolhouse" / "workspace" / "hook_event.py"


def _load():
    spec = importlib.util.spec_from_file_location("poolhouse_hook_event", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


READER = _load()
NotAnObject = READER.NotAnObject
"""Raised for an input that is JSON but no object."""


def read(stream) -> dict:
    """The event on ``stream``; ValueError when it holds no JSON object."""
    value = READER.read(stream)
    return json.loads("") if value is None else value  # an empty input fails as the parser says it does
