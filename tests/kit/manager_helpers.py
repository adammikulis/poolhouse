"""Plain functions that more than one serve test file defined identically."""
from pathlib import Path

from poolhouse.serve.backend import ServerBackend
from poolhouse.serve.manager import ServerManager


def manager(tmp_path: Path, backend: ServerBackend) -> ServerManager:
    return ServerManager(backend, state_file=tmp_path / "servers.json")