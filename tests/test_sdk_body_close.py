"""A streamed SDK body whose socket an earlier close already took is closed without an error."""

import asyncio
import socket
import types

from poolhouse.client import sdk


def test_closing_a_body_whose_descriptor_is_already_taken_is_harmless():
    closed = []
    taken = socket.socket()
    socket.close(taken.detach())
    response = types.SimpleNamespace(fp=types.SimpleNamespace(raw=types.SimpleNamespace(_sock=taken)),
                                     close=lambda: closed.append(True))
    asyncio.run(sdk._Body(response).aclose())
    assert closed == [True]
