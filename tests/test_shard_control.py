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



def test_executor_control_process_does_not_signal_a_bystander(tmp_path):
    import subprocess
    import sys
    import time
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    marker = tmp_path / "started"
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "USERPROFILE": str(home), "POOLHOUSE_HOME": str(tmp_path / "state"),
           "PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    code = ("import pathlib,sys,threading; sys.path.insert(0,sys.argv[1]); "
            "from poolhouse.fleet.shard_exec import watch_control; e=threading.Event(); "
            "pathlib.Path(sys.argv[2]).write_text('ready'); watch_control(sys.stdin.buffer,e); "
            "raise SystemExit(0 if e.is_set() else 1)")
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    executor = subprocess.Popen([sys.executable, "-E", "-c", code, str(root / "src"), str(marker)],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    try:
        deadline = time.monotonic() + 10
        while not marker.exists():
            assert executor.poll() is None, "control process exited before starting"
            assert time.monotonic() < deadline, "control process did not start"
            time.sleep(0.02)
        executor.stdin.write(b"cancel\n")
        executor.stdin.flush()
        assert executor.wait(timeout=5) == 0
        assert bystander.poll() is None
    finally:
        if executor.poll() is None:
            executor.terminate()
            executor.wait(timeout=5)
        if executor.stdin is not None:
            executor.stdin.close()
        if bystander.poll() is None:
            bystander.terminate()
            bystander.wait(timeout=5)
