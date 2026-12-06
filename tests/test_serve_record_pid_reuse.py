"""A server record whose pid now belongs to another process is not a server, so it takes no memory and is not kept.

Real processes only: the pid used is this test process's own, a live process that is certainly not the server a record
written long ago named. Nothing is served and no model is involved.
"""

from __future__ import annotations

import os
import time

from poolhouse.serve import admission, ledger
from poolhouse.serve.leases import merge_state


def record(**over) -> dict:
    """A record of a server on port 8080 as the manager writes it, naming the pid of this live process."""
    pid = os.getpid()
    return {"port": 8080, "pid": pid, "owner_pid": pid, "pending": False, "model": "old.gguf", "est_mb": 74161,
            "started": time.time() - 5 * 86400, **over}


def test_recycled_pid_is_not_a_live_server():
    assert not admission.live(record())


def test_recycled_pid_holds_no_memory():
    assert ledger.taken({8080: record()}) == 0


def test_the_server_itself_is_live():
    from poolhouse.serve.process import started_at

    assert admission.live(record(started=started_at(os.getpid())))


def test_a_record_of_a_server_that_ended_is_dropped_on_the_next_save():
    kept = merge_state({"8080": record()}, {}, owner_pid=1)
    assert kept == {}
