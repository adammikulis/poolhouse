"""The projector half of a start (`ServerManager`): which one a server is given before it starts."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from poolhouse.ownership import recorded_servers
from poolhouse.serve import guarded, projector
from poolhouse.serve.backend import (
    Lease,
    ServerBackend,
    ServerFailed,
    ServerInfo,
    ServerSpec,
    UnknownFlag,
)
from poolhouse.serve.preflight import PreflightFailed

__all__ = ["Projecting"]

logger = logging.getLogger(__name__)


class Projecting:
    """Mixed into the manager."""

    state_file: Path
    say: Callable[[str], None] | None
    if TYPE_CHECKING:
        def reclaim(self, port: int) -> bool: ...

    def _projected(self, spec: ServerSpec) -> tuple[ServerSpec, bool]:
        """``spec`` as it starts, and whether its projector was picked by default."""
        seen = projector.chosen(spec, recorded_servers(self.state_file))
        if seen.note:
            self._tell(spec, seen.note)
        if seen.picked:
            try:
                guarded.verify(seen.spec.mmproj, state_file=self.state_file, stop=self.reclaim)
            except guarded.SentinelRefused as refused:
                self._tell(spec, f"serving without the vision projector: {refused}")
                seen = projector.Chosen(replace(seen.spec, mmproj=None, vision=False))
        return seen.spec, seen.picked

    def _started(self, backend: ServerBackend, spec: ServerSpec, lease: Lease, picked: bool, **starting: Any) -> ServerInfo:
        """The server ``backend`` starts for ``spec``, naming the projector it loaded; one that will not start with a projector ``picked`` by
        default starts without."""
        try:
            info = backend.start(spec, lease=lease, **starting)
        except (ServerFailed, UnknownFlag, PreflightFailed) as why:
            if not picked:
                raise
            self._tell(spec, f"the server would not start with the vision projector ({str(why).splitlines()[0]}); starting without it, so it reads "
                             "no pictures")
            spec = replace(spec, mmproj=None, vision=False)
            info = backend.start(spec, lease=lease, **starting)
        return replace(info, mmproj=str(spec.mmproj)) if spec.mmproj else info

    def _tell(self, spec: ServerSpec, line: str) -> None:
        (self.say or logger.warning)(f"port {spec.port}: {line}")
