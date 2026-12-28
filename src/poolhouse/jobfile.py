"""The one file format of a job written down in a repository or shipped with it: a TOML file whose fields are those of one
dataclass, and whose ``kind`` says which (docs/design-job-rename.md).

Every job file names its ``kind`` and a ``title``; the rest are the fields of its kind (a job of kind `agent` adds the row it works,
its prompt, the files it may change and the ``check`` that must hold; a job of kind `sequence` adds its steps, `Sequence`, which
`paired` reads ``smoke:`` and ``then:`` off).
`read` checks a file against the dataclass of its kind and `render` writes one back, so a file read and written is the same file.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import MISSING, dataclass, fields
from typing import Any

__all__ = ["COMMON", "Sequence", "paired", "read", "render"]

COMMON = ("kind", "title")
"""The fields every job file holds, whatever its kind."""


@dataclass(frozen=True, slots=True)
class Sequence:
    """A job of kind `sequence`: its ``steps``, one line each, run one after another. What a line may hold is its runner's."""

    id: str
    title: str
    steps: tuple[str, ...]
    kind: str = "sequence"


def paired(lines: Iterable[tuple[int, str]], what: str) -> Iterator[tuple[int, str, str]]:
    """Each numbered line of ``lines`` as ``(number, role, rest)``: ``then`` under a ``smoke`` whose failure skips it, else ``step``.
    ValueError, naming ``what`` and the number, for one of the two without the other."""
    smoke = 0
    for number, line in lines:
        role = "step"
        for tag in ("smoke", "then"):
            if line.lower().startswith(f"{tag}:"):
                line, role = line[len(tag) + 1:].strip(), tag
        if role == "then" and not smoke:
            raise ValueError(f"{what} {number}: `then:` with no `smoke:` above it")
        if role == "smoke" and smoke:
            raise ValueError(f"{what} {number}: `smoke:` on {what} {smoke} has no `then:` under it")
        smoke = number if role == "smoke" else 0
        yield number, role, line
    if smoke:
        raise ValueError(f"{what} {smoke}: `smoke:` with no `then:` under it")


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
