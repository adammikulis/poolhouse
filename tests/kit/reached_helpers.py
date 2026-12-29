"""Sentinel exception for tests that mark where execution reached."""


class Reached(Exception):
    """A side effect the test expected to reach."""
