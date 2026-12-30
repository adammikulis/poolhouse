"""One reputation ledger for tests: a real encrypted store on a temporary path, installed as the
active sentinel observer for the life of the block, then uninstalled and closed."""

import contextlib

from poolhouse.reputation.store import Ledger
from poolhouse.sentinel import observers


@contextlib.contextmanager
def make_ledger(tmp_path, clock):
    held = Ledger(tmp_path / "rep" / "graph.enc", clock=clock, flush_s=0)
    observers.install(held)
    try:
        yield held
    finally:
        observers.uninstall()
        held.close()
