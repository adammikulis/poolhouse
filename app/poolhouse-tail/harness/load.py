"""Load the built library on this computer and take a fresh node as far as its sign-in link, then close it.

    python app/poolhouse-tail/harness/load.py app/poolhouse-tail/out/macos-arm64/libpoolhousetail.dylib

It asks Tailscale's control server for the link and signs in to nothing. The link adds a node to the account of whoever opens it,
so only its host is printed.
"""
from __future__ import annotations

import ctypes
import json
import sys
import tempfile
import urllib.parse


class Failed(Exception):
    pass


def library(path: str) -> ctypes.CDLL:
    loaded = ctypes.CDLL(path)
    handle, failure = ctypes.c_longlong, ctypes.POINTER(ctypes.c_void_p)
    for name, result, takes in (("start", handle, [ctypes.c_char_p] * 4), ("status", ctypes.c_void_p, [handle]),
                                ("sign_in", ctypes.c_void_p, [handle, ctypes.c_int]), ("interfaces", ctypes.c_void_p, []),
                                ("close", ctypes.c_int, [handle])):
        function = getattr(loaded, f"ph_tail_{name}")
        function.restype, function.argtypes = result, [*takes, failure]
    loaded.ph_tail_free.restype, loaded.ph_tail_free.argtypes = None, [ctypes.c_void_p]
    return loaded


def taken(loaded: ctypes.CDLL, pointer: int) -> str:
    said = ctypes.string_at(pointer).decode()
    loaded.ph_tail_free(pointer)
    return said


def call(loaded: ctypes.CDLL, name: str, *args: object) -> object:
    failure = ctypes.c_void_p()
    result = getattr(loaded, f"ph_tail_{name}")(*args, ctypes.byref(failure))
    if failure:
        raise Failed(f"{name}: {taken(loaded, failure.value)}")
    return result


def main(argv: list[str]) -> int:
    loaded = library(argv[0])
    with tempfile.TemporaryDirectory(prefix="poolhouse-tail-") as state:
        node = call(loaded, "start", state.encode(), b"spike", b"", b"")
        print("started")
        try:
            listed = json.loads(taken(loaded, call(loaded, "interfaces")))["interfaces"]
            print(f"interfaces: {len(listed)} listed, {sum(one['up'] for one in listed)} up")
            status = json.loads(taken(loaded, call(loaded, "sign_in", node, 60_000)))
            print(f"state: {status['state']}; sign-in link: at {urllib.parse.urlsplit(status['sign_in_url']).hostname}")
        finally:
            call(loaded, "close", node)
    print("closed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Failed as failed:
        print(failed, file=sys.stderr)
        raise SystemExit(1) from None
