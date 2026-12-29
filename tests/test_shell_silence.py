"""The program every shell command of an agent runs under (the program every shell command of an agent runs under): a command is ended only for silence, never for its length.

The commands are Python programs that the shell of the platform starts, so the same tests run on Windows (the `windows-process` job of the CI).
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import textwrap
import time

import pytest
from test_opencode_harness import SHELL_PROGRAM

from poolhouse import process_work, runtime

WINDOWS = sys.platform == "win32"
SHELL = os.environ.get("COMSPEC", "cmd.exe") if WINDOWS else "/bin/sh"
PYTHON = "python" if WINDOWS else shlex.quote(sys.executable)   # cmd takes no quoted program: the one on PATH


def program(tmp_path, name, body):
    """The shell line that runs the Python program ``body``, which is written to ``tmp_path``."""
    (tmp_path / name).write_text(textwrap.dedent(body))
    return f"{PYTHON} {name}"


def ran(tmp_path, seconds, command, wall=90):
    """``command`` under the program with ``seconds`` of silence allowed: its completed process and the seconds it took."""
    argv = runtime.module_argv(SHELL_PROGRAM, tmp_path, str(seconds), SHELL, command)
    began = time.monotonic()
    done = subprocess.run(argv, cwd=tmp_path, capture_output=True, text=True, timeout=wall, check=False)
    return done, time.monotonic() - began


def test_a_command_that_goes_on_printing_is_not_ended_for_its_length(tmp_path):
    line = program(tmp_path, "prints.py", """
        import sys, time
        for number in range(1, 8):
            print("line", number, flush=True)
            time.sleep(0.5)
        print("end", file=sys.stderr, flush=True)
    """)
    done, took = ran(tmp_path, 2, line)
    assert done.returncode == 0 and took > 3.0, (done, took)
    assert done.stdout.split() == [word for number in range(1, 8) for word in ("line", str(number))] + ["end"] and done.stderr == "", \
        "what a command writes to its standard error is shown with its output, in the order it was written"


def test_what_a_command_writes_to_its_output_and_its_error_keeps_its_order(tmp_path):
    line = program(tmp_path, "both.py", """
        import sys
        for number in range(3000):
            sys.stdout.write(f"o{number}\\n")
            sys.stdout.flush()
            sys.stderr.write(f"e{number}\\n")
            sys.stderr.flush()
    """)
    done, _took = ran(tmp_path, 30, line)
    assert done.returncode == 0
    assert done.stdout.split() == [f"{kind}{number}" for number in range(3000) for kind in "oe"], "the lines came in the order they were written"


@pytest.mark.skipif(WINDOWS, reason="the loop is one of a POSIX shell")
def test_a_shell_loop_of_output_and_error_lines_keeps_its_order(tmp_path):
    done, _took = ran(tmp_path, 30, "n=0; while [ $n -lt 3000 ]; do echo o$n; echo e$n >&2; n=$((n+1)); done")
    assert done.returncode == 0
    assert done.stdout.split() == [f"{kind}{number}" for number in range(3000) for kind in "oe"]


def test_a_command_that_prints_nothing_but_works_is_not_ended(tmp_path):
    line = program(tmp_path, "works.py", """
        import time
        began = time.process_time()
        while time.process_time() - began < 4:
            pass
        print("worked")
    """)
    done, took = ran(tmp_path, 2, line)
    assert (done.returncode, done.stdout.strip()) == (0, "worked") and took > 3.5, (done, took)


def test_a_command_that_starts_short_programs_one_after_the_other_is_not_ended(tmp_path):
    """Each program it starts is gone before it is looked at, and what is seen of them is a little processor time: it is at work all the same. The
    limit is 8 s and the run 10 s, as on a computer under load (a load average of 20) a look can fall in the gaps between the programs for some
    seconds."""
    line = program(tmp_path, "churns.py", """
        import subprocess, sys, time
        end = time.monotonic() + 10
        while time.monotonic() < end:
            subprocess.run([sys.executable, "-c", "sum(range(300000))"], check=True)
        print("churned")
    """)
    done, took = ran(tmp_path, 8, line)
    assert (done.returncode, done.stdout.strip()) == (0, "churned") and took > 9.5, (done, took)


@pytest.mark.skipif(WINDOWS, reason="the loop is one of a POSIX shell")
def test_a_shell_loop_that_starts_short_programs_and_prints_nothing_is_not_ended(tmp_path):
    line = (f"end=$(( $(date +%s) + 10 )); while [ $(date +%s) -lt $end ]; do {PYTHON} -c 'sum(range(300000))'; done >/dev/null; echo looped")
    done, took = ran(tmp_path, 8, line)
    assert (done.returncode, done.stdout.strip()) == (0, "looped") and took > 9, (done, took)   # `date +%s` counts whole seconds, so the loop lasts more than 9 s and may end short of 10


@pytest.mark.skipif(WINDOWS, reason="the loop is one of a POSIX shell")
def test_a_loop_that_only_starts_sleep_is_ended_for_silence_as_it_does_no_work(tmp_path):
    """A model's poll for a server that never comes up: each `sleep` is a new process, which is no work in itself."""
    done, took = ran(tmp_path, 2, "until false; do sleep 1; done")
    assert done.returncode == 124 and took < 20, (done, took)
    assert "for the last 2s it printed no output and used no processor time" in done.stdout and "(it printed nothing)" in done.stdout, done.stdout


def test_a_command_that_goes_silent_is_ended_and_says_how_long_it_ran_and_what_it_did(tmp_path):
    line = program(tmp_path, "goes_silent.py", """
        import time
        print("started", flush=True)
        time.sleep(1)
        print("more", flush=True)
        time.sleep(60)
    """)
    done, took = ran(tmp_path, 2, line)
    assert done.returncode == 124 and took < 20, (done, took)
    assert done.stdout.split()[:2] == ["started", "more"]
    told = done.stdout.split("more", 1)[1]
    assert "for the last 2s it printed no output and used no processor time" in told, told
    assert "its limit of 2s of silence (it printed output until 1s into the run)" in told, told
    mute = program(tmp_path, "mute.py", """
        import time
        time.sleep(60)
    """)
    done, _took = ran(tmp_path, 1, mute)
    assert done.returncode == 124 and "(it printed nothing)" in done.stdout


def _tree_of(tmp_path, children):
    """A program that starts the programs ``children`` (Python sources) one second after it began, and the time it has begun at."""
    body = "import subprocess, sys, time\ntime.sleep(1)\n" + "".join(
        f"subprocess.Popen([sys.executable, '-c', {each!r}])\n" for each in children) + "time.sleep(60)\n"
    return subprocess.Popen([sys.executable, "-c", body])


def _end(parent):
    """Kill ``parent`` and the programs it started: killing the parent alone leaves them running."""
    for each in process_work.psutil.Process(parent.pid).children(recursive=True):
        each.kill()
    parent.kill()
    parent.wait()


def test_a_tree_that_only_waits_has_not_moved_and_one_that_starts_a_program_has(tmp_path):
    parent = _tree_of(tmp_path, ["import time; time.sleep(60)"])
    try:
        time.sleep(0.5)
        tree = process_work.Tree(parent.pid)
        time.sleep(0.3)
        assert not tree.moved(), "a program that waits is not at work"
        time.sleep(1.5)
        assert tree.moved(), "a program that was started is"
        time.sleep(0.3)
        assert not tree.moved()
    finally:
        _end(parent)
    assert process_work.Tree(parent.pid).moved() is False, "a process that is gone is not at work"


STARTS_ONE_A_LINE = """
import subprocess, sys
programs = []
print("ready", flush=True)
for line in sys.stdin:
    if line == "in its place\\n":
        programs[-1].communicate()
    programs.append(subprocess.Popen([sys.executable, "-c", "import sys; print(flush=True); sys.stdin.read()"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE))
    programs[-1].stdout.readline()
    print("started", flush=True)
"""


def test_a_started_program_is_work_though_charged_nothing_and_one_in_its_place_is_not(monkeypatch):
    """Windows counts processor time in ticks of about 15.6 ms, so a program that has just started can read none. Nothing here waits for a
    time: the parent says when its program runs."""
    monkeypatch.setattr(process_work.psutil.Process, "cpu_times", lambda self: (0.0, 0.0, 0.0, 0.0))
    parent = subprocess.Popen([sys.executable, "-c", STARTS_ONE_A_LINE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def start(where):
        parent.stdin.write(where + "\n")
        parent.stdin.flush()
        assert parent.stdout.readline() == "started\n"

    try:
        assert parent.stdout.readline() == "ready\n"
        tree = process_work.Tree(parent.pid)
        assert not tree.moved(), "a program that waits is not at work"
        start("another")
        assert tree.moved(), "a program that was started is"
        assert not tree.moved()
        start("in its place")
        assert not tree.moved(), "one program in the place of another is no more work: a loop of them is ended"
        monkeypatch.setattr(process_work, "STARTS_MOST", len(tree))
        start("another")
        assert not tree.moved(), "nor is a loop that leaves every program running, past the most processes that count"
    finally:
        _end(parent)


def test_a_process_that_ends_while_the_tree_is_walked_does_not_take_the_others_with_it(tmp_path, monkeypatch):
    parent = _tree_of(tmp_path, ["import time; time.sleep(60)", "while True: pass"])
    try:
        time.sleep(1.5)
        tree = process_work.Tree(parent.pid)
        time.sleep(1.0)
        sleeper = next(each.pid for each in process_work.psutil.Process(parent.pid).children() if "sleep(60)" in " ".join(each.cmdline()))
        asked = process_work.psutil.Process.cpu_times

        def gone(self):
            if self.pid == sleeper:
                raise process_work.psutil.NoSuchProcess(self.pid)
            return asked(self)

        monkeypatch.setattr(process_work.psutil.Process, "cpu_times", gone)
        assert tree.moved(), "the program that works is still seen"
    finally:
        _end(parent)


def test_a_tree_remembers_the_processes_of_its_last_look_only(tmp_path):
    """A loop that starts short programs for a day does not grow what is kept."""
    body = "import subprocess, sys, time\nend = time.monotonic() + 4\nwhile time.monotonic() < end:\n    subprocess.run([sys.executable, '-c', 'pass'])\n"
    parent = subprocess.Popen([sys.executable, "-c", body])
    try:
        tree = process_work.Tree(parent.pid)
        most = 0
        while parent.poll() is None:
            tree.moved()
            most = max(most, len(tree))
            time.sleep(0.1)
        assert 0 < most <= 3, most
    finally:
        parent.kill()
        parent.wait()
