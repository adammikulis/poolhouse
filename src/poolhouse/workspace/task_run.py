"""Execution context for one task run."""

from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple


class Run(NamedTuple):
    """The project and persistence controls of a task run."""

    project: Path
    stopped: Callable[[], bool]
    checkpoint: Callable[[dict[str, Any]], Any]
    boundary: Callable[[dict[str, Any], dict[str, Any]], Any]
