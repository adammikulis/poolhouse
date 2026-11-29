"""Per-run pytest temporary storage and failure diagnostics."""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path


class TestTemp:
    def __init__(self, environment):
        self.environment = environment
        self.previous = environment.get("PYTEST_DEBUG_TEMPROOT")
        self.root = Path(tempfile.mkdtemp(prefix="poolhouse-pytest-"))
        environment["PYTEST_DEBUG_TEMPROOT"] = str(self.root)

    def finish(self, status):
        if self.previous is None:
            self.environment.pop("PYTEST_DEBUG_TEMPROOT", None)
        else:
            self.environment["PYTEST_DEBUG_TEMPROOT"] = self.previous
        if status == 0:
            shutil.rmtree(self.root)
        else:
            print(f"pytest temporary files retained at {self.root}", file=sys.stderr)
