"""A context variable bound to a value inside a block, and the flag that is set inside one."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from typing import TypeVar

__all__ = ["ScopedFlag", "bound"]

Value = TypeVar("Value")


@contextlib.contextmanager
def bound(variable: ContextVar[Value], value: Value) -> Iterator[None]:
    """``variable`` is ``value`` for the code inside, and as it was before once the block ends."""
    token = variable.set(value)
    try:
        yield
    finally:
        variable.reset(token)


class ScopedFlag:
    """Unset until a `held` block is entered; set inside it, and as it was before once the block ends."""

    def __init__(self, name: str) -> None:
        self._set: ContextVar[bool] = ContextVar(name, default=False)

    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        """Set the flag for the code inside."""
        with bound(self._set, True):
            yield

    def is_set(self) -> bool:
        """Whether the caller is inside a `held` block."""
        return self._set.get()
