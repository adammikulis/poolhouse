"""The ``sitecustomize`` of a Python run in a closed Windows box (`sandbox.windows_container`), written into the agent home by the launcher.

An AppContainer may make a named pipe only under ``\\\\.\\pipe\\LOCAL\\``, so the private pipes `asyncio` and `multiprocessing` make are named there.
And a folder made with mode 0o700 (`tempfile.mkdtemp`) is given to its owner alone, which leaves the box out of the folder it just made, so
that mode is not asked for: the box's folders already belong to it and the account. Standard library only.
"""

from __future__ import annotations

import os

PIPES = "\\\\.\\pipe\\"
PRIVATE = PIPES + "python-pipe-"
"""How `asyncio` names the pipes of a child it starts."""


def _local(name: str) -> str:
    return PIPES + "LOCAL\\" + name[len(PIPES):]


def _install() -> None:
    import _winapi
    import multiprocessing.connection

    named, opened, mkdir, arbitrary = _winapi.CreateNamedPipe, _winapi.CreateFile, os.mkdir, multiprocessing.connection.arbitrary_address

    def create_named_pipe(name, *rest):
        return named(_local(name) if name.startswith(PRIVATE) else name, *rest)

    def create_file(name, *rest):
        return opened(_local(name) if name.startswith(PRIVATE) else name, *rest)

    def open_mkdir(path, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
        mkdir(path, 0o777 if mode == 0o700 else mode, dir_fd=dir_fd)

    def address(family: str):
        made = arbitrary(family)
        return _local(made) if family == "AF_PIPE" else made

    _winapi.CreateNamedPipe, _winapi.CreateFile, os.mkdir = create_named_pipe, create_file, open_mkdir
    multiprocessing.connection.arbitrary_address = address


if os.name == "nt":
    _install()
