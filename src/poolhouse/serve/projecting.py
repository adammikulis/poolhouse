"""The projector half of a start (`ServerManager`): which one a server is given before it starts."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from poolhouse.ownership import recorded_servers
from poolhouse.serve import admission, guarded, projector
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

    if TYPE_CHECKING:
        def _forget(self, port: int, *, grace_s: float = 5.0) -> None: ...
        def _launched(self, spec: ServerSpec, **given: Any) -> tuple[ServerInfo, ServerSpec]: ...
        def _load(self) -> dict: ...

    def _launch(self, spec: ServerSpec, *, timeout: float, **starting: Any) -> tuple[ServerInfo, ServerSpec]:
        """Start ``spec`` (`_launched`) with the projector it is given, and again with the one chosen for the model's own file when this start has
        just fetched the model and the model ships one."""
        spare = starting.pop("spare", False)
        projected, picked = self._projected(spec)
        try:
            return self._launched(projected, timeout=timeout, given=projector.Asked(spec, picked, spare), **starting)
        except projector.Fetched as got:   # chosen, verified and admitted again with the model's file, as any model on this machine
            self._forget(projected.port)
            return self._launch(replace(spec, model=got.model), timeout=timeout, spare=spare, **starting)

    def _counted(self, given: projector.Asked, spec: ServerSpec, first: ServerSpec) -> dict[str, ServerSpec]:
        """The specs a start is admitted and compared by: ``asked`` for its own memory, ``shared`` for sharing a server (`projector.counted_as`)."""
        return {"asked": projector.counted_as(given.spec, projector.Chosen(spec, given.picked), given.spare),
                "shared": projector.counted_as(given.spec, projector.Chosen(first, given.picked), given.spare)}

    def _differs(self, spec: ServerSpec) -> bool:
        """Whether the server recorded on ``spec.port`` runs another engine, or pictures other than ``spec`` asks for: a server somebody holds is
        never relaunched to add or take away its pictures."""
        entry = self._load().get(str(spec.port)) or {}
        return bool(admission.engine_difference(spec.engine, entry) or projector.unlike(spec, entry))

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
