"""The executor control pipe cancels a shard without signaling a process ID."""
import os
import threading

from poolhouse.fleet import shard_exec


def test_control_pipe_requests_cancellation_without_a_process_signal():
    read_fd, write_fd = os.pipe()
    cancel = threading.Event()
    with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb") as writer:
        thread = threading.Thread(target=shard_exec.watch_control, args=(reader, cancel))
        thread.start()
        writer.write(b"cancel\n")
        writer.flush()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert cancel.is_set()
