"""Poolhouse: pool every device's compute. One pool, one board per project, agents and people on every device.

    import poolhouse as ph
    ph.pool     the devices you pooled: status, members, join, add_device, remove, policy, sync, capacity
    ph.board    a project's board, shared by every device: send, inbox, dm, thread, wait, notes, claims, links
    ph.leases   this device's lease table: take and give back CPU slots, memory, the GPU, model slots
    ph.test     run tests on pool devices; ph.decide: choose among named options
    ph.models   model files in the Hugging Face hub cache: pull, path;  ph.serve: up, down, status
    ph.client   talk to a served model: Client, Request, is_healthy;  ph.hub: discover, fetch
    ph.Error    the common operational failure base (NotRunning, Denied, Conflict); ph.__version__
Stable within a minor version (docs/api.md); everything else is internal. Importing loads nothing else, and
no code inside poolhouse imports through ``ph``: this is the one facade.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from typing import TYPE_CHECKING, Any

# Windows looks for a bare program name in the current directory, which may be a project somebody else wrote, unless a process
# has this set. Every Poolhouse process imports this package first, and passes the setting to what it starts.
if sys.platform == "win32":
    os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")
    # A console launcher is a zip that Python runs as a script, so it is first on sys.path, where `importlib.metadata` opens it and
    # keeps it open: no update could then replace the launcher of a running process. Nothing is imported from it after its own code.
    if sys.path and sys.path[0].lower().endswith(".exe") and not os.path.normcase(__file__).startswith(os.path.normcase(sys.path[0])):
        sys.path_importer_cache.pop(sys.path.pop(0), None)

from poolhouse.api import NAMESPACES as _NAMESPACES
from poolhouse.errors import Conflict, Denied, Error, NotRunning

if TYPE_CHECKING:  # what a type checker sees; the namespaces load on first use (`__getattr__`)
    from poolhouse import board, client, decide, hub, serve
    from poolhouse.api import leases, models, pool, remote_tests as test

    __version__: str

logging.getLogger(__name__).addHandler(logging.NullHandler())

__all__ = ["Conflict", "Denied", "Error", "NotRunning", "__version__", "board", "client", "decide", "hub", "leases", "models",
           "pool", "serve", "test"]


def __getattr__(name: str) -> Any:
    """Load a namespace (or the version) the first time it is used."""
    if name in _NAMESPACES:
        return importlib.import_module(_NAMESPACES[name])
    if name == "__version__":
        from importlib.metadata import PackageNotFoundError, version

        try:
            found = version("poolhouse")
        except PackageNotFoundError:
            found = "0+unknown"
        globals()["__version__"] = found  # read once: later reads import nothing
        return found
    raise AttributeError(f"module 'poolhouse' has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
