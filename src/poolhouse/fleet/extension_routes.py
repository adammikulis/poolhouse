"""Installed UI extensions run after Fleet's normal API authorization."""

import functools
import tomllib
from importlib import metadata
from pathlib import Path

from poolhouse.paths import source_checkout

GROUP = "poolhouse.ui_routes"


@functools.cache
def _declared(checkout: Path) -> dict[str, dict[str, str]]:
    """The entry point groups ``checkout``'s ``pyproject.toml`` declares, read once a process as its modules are."""
    return tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))["project"].get("entry-points", {})


def entry_points(*, group: str) -> list[metadata.EntryPoint]:
    """The extensions registered under ``group``: the installed ones, except that a source checkout's own are those its
    ``pyproject.toml`` declares, since the metadata of an editable install stays as it was when it was installed."""
    found = list(metadata.entry_points(group=group))
    checkout = source_checkout()
    if checkout is None:
        return found
    others = [entry for entry in found if entry.dist is None or entry.dist.name != "poolhouse"]
    return [*others, *(metadata.EntryPoint(name, value, group) for name, value in _declared(checkout).get(group, {}).items())]


def load(name: str):
    """The route function an installed extension registered under ``name``."""
    found = [entry for entry in entry_points(group=GROUP) if entry.name == name]
    if len(found) != 1:
        raise RuntimeError(f"install one {name} UI extension")
    return found[0].load()


class ExtensionRoutes:
    def route(self) -> bool:
        for entry in entry_points(group=GROUP):
            base = f"/ui/{entry.name}"
            if self.path == base or self.path.startswith(base + "/"):
                if not self.ui.credentialed(self.cookie):
                    self.ui.record("person.refused", reason="extension-without-credential",
                                   source=self.client_ip, route=entry.name)
                    self.send(403, {"error": "open poolhouse from its own window, or run: poolhouse open"})
                    return True
                return bool(entry.load()(self))
        return super().route()
