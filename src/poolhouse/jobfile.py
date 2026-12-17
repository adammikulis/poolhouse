"""The one file format of a job written down in a repository: a TOML file at ``docs/jobs/ID.toml`` whose fields are those of one
dataclass, and whose ``kind`` says which (docs/design-job-rename.md).

Every job file names its ``kind``, a ``title`` and the ``check`` that must hold for a run to be `done`; the rest are the fields of its
kind (a job of kind `agent` adds the row it works, its prompt and the files it may change; a job of kind `sequence` adds its steps).
`read` checks a file against the dataclass of its kind and `render` writes one back, so a file read and written is the same file.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import MISSING, fields
from typing import Any

__all__ = ["COMMON", "read", "render"]

COMMON = ("kind", "title", "check")
"""The fields every job file holds, whatever its kind."""


def read[Spec](ident: str, text: str, cls: type[Spec], *, kind: str) -> Spec:
    """The job ``ident`` of kind ``kind`` whose file holds ``text``, as ``cls``; ValueError saying what is wrong with the file."""
    held: dict[str, Any] = tomllib.loads(text)
    if held.get("kind") != kind:
        raise ValueError(f"kind is {held.get('kind')!r}, and this reads jobs of kind {kind!r}" if "kind" in held else "missing field(s): kind")
    known = {each.name: each for each in fields(cls) if each.name != "id"}  # type: ignore[arg-type]
    if missing := [name for name in COMMON if name not in known]:
        raise TypeError(f"{cls.__name__} lacks the fields every job file has: {', '.join(missing)}")
    if extra := sorted(set(held) - set(known)):
        raise ValueError(f"unknown field(s): {', '.join(extra)}")
    if missing := sorted(name for name, each in known.items() if each.default is MISSING and name not in held):
        raise ValueError(f"missing field(s): {', '.join(missing)}")
    values: dict[str, Any] = {}
    for name, value in held.items():
        shape = str(known[name].type)
        if shape.startswith("tuple"):
            if not isinstance(value, list) or not all(isinstance(each, str) for each in value):
                raise ValueError(f"{name} is a list of texts")
            values[name] = tuple(value)
        else:
            wanted = {"str": str, "int": int, "bool": bool}[shape]
            if type(value) is not wanted:
                raise ValueError(f"{name} is a {wanted.__name__}")
            values[name] = value
    return cls(ident, **values)  # type: ignore[call-arg]


def render(spec: Any) -> str:
    """``spec`` as the text of its file: every field that is not its default. A JSON string or list of strings is a TOML one."""
    lines = []
    for each in fields(spec):
        value = getattr(spec, each.name)
        if each.name == "id" or (value == each.default and each.name not in COMMON):
            continue
        shown = list(value) if isinstance(value, tuple) else value
        lines.append(f"{each.name} = {json.dumps(shown, ensure_ascii=False)}")
    return "\n".join(lines) + "\n"
