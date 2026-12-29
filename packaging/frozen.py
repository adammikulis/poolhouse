"""Collect project modules and dynamic plugin metadata for frozen bundles."""

from importlib.metadata import distribution
from pathlib import Path


def collect_project():
    """Return project plugin metadata and Python module names."""
    from PyInstaller.utils.hooks import collect_entry_point

    installed = distribution("poolhouse")
    modules = set()
    datas = []
    for file in installed.files or ():
        if file.parts[0] != "poolhouse" or file.suffix == ".pyc" or "__pycache__" in file.parts:
            continue
        if file.parts[1:2] == ("_tail",):   # the source a wheel builds the Tailscale library from: a bundle carries the built one
            continue
        if file.suffix != ".py":
            # every other file of the wheel: a module reads its data beside itself, and a bundle without one dies at import
            if file.name not in ("built-from", "source-checkout"):   # the spec writes the first; the second names this machine
                datas.append((str(installed.locate_file(file)), str(Path(*file.parts[:-1]))))
            continue
        parts = list(file.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        if all(part.isidentifier() for part in parts):
            modules.add(".".join(parts))
            # Source inspection and bootstrap extraction use real __file__ paths.
            datas.append((str(installed.locate_file(file)), str(Path(*file.parts[:-1]))))
    modules.update(entry.module for entry in installed.entry_points)
    groups = sorted({entry.group for entry in installed.entry_points
                     if entry.group.startswith("poolhouse.")})
    for group in groups:
        plugin_data, plugin_modules = collect_entry_point(group)
        datas.extend(plugin_data)
        modules.update(plugin_modules)
    return datas, sorted(modules)
