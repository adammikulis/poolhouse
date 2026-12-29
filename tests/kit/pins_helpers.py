"""The sentinel pins of the state root under test, read through the default sentinel."""

from poolhouse import sentinel


def pins():
    return sentinel.default().manifest.pins()