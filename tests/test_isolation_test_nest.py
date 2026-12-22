"""The `sandbox-exec` of a fenced test run (`isolation.test_nest`): the one program the fence lets start outside it, which applies what it is
asked for with every refusal of the fence written after it. Every check is the real kernel's, made by code running inside a real fence; the
files it may not touch are canaries under a temporary directory standing in for a person's home and for the rest of the machine. The runners
are PLUMBING scripts in place of a project's `scripts/test`."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from poolhouse.isolation import test_fence, test_nest, test_run
from poolhouse.sandbox import confinement, seatbelt
from tests.sandbox_kit import seatbelt as a_seatbelt  # noqa: F401  (a fixture)
from tests.test_isolation_test_run import project

pytestmark = pytest.mark.usefixtures("a_seatbelt")   # the fence's profile is Seatbelt's, which exists on macOS only
ALL = "(version 1)(allow default)"
OUTER_ALLOWS = ("inside a fenced run the program is the outer fence's, which lets this run's own temporary folder, where the canaries are, be "
                "read and written, so the refusals this checks (of a home and of the machine beyond the run) cannot be observed; the "
                "unfenced macOS jobs run this")

INSIDE = f"#!{sys.executable}\n" + '''# PLUMBING: a project's test runner, which says what a profile applied inside the fence lets a command do
import json, os, subprocess, sys
program, out = os.environ["POOLHOUSE_NESTED_SANDBOX"], {}
for name, profile, code in json.loads(open("cases.json").read()):
    done = subprocess.run([program, "-p", profile, sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    out[name] = [done.returncode, (done.stdout.strip() or done.stderr.strip())[-200:]]
print(json.dumps(out))
'''


def tried(code: str) -> str:
    """Python that runs ``code`` and says ``done``, or ``refused`` where the kernel refuses it."""
    return f"try:\n    {code}\n    print('done')\nexcept PermissionError:\n    print('refused')"


def inside(root: Path, cases: list[tuple[str, str, str]], runner: str = INSIDE) -> dict[str, list]:
    stage = project(root, "", **{"cases.json": json.dumps(cases)})
    (stage / "scripts" / "test").write_text(runner)
    runs = test_run.Runs(str(stage))
    try:
        result = runs(["scripts/test", "all"])
    finally:
        runs.stop()
    assert result["exit"] == 0, result["output"]
    return json.loads(result["output"].strip().splitlines()[-1])


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A canary credential in a home and a folder outside every run."""
    person, outside = tmp_path / "person", tmp_path / "outside"
    (person / ".ssh").mkdir(parents=True)
    (person / ".ssh" / "id_ed25519").write_text("NOT A REAL KEY\n")
    outside.mkdir()
    monkeypatch.setenv("HOME", str(person))
    return person / ".ssh" / "id_ed25519", outside.resolve()


def test_a_sandbox_applied_inside_a_fenced_run_works_and_keeps_every_refusal_of_the_fence(tmp_path, machine):
    key, outside = machine
    network = ("import socket\n"
               "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen()\n" + tried("socket.create_connection(s.getsockname(), timeout=2)"))
    said = inside(tmp_path, [
        ("own", ALL, tried("open(os.environ['TMPDIR'] + '/mine', 'w').write('x')").replace("try:", "import os\ntry:")),
        ("denied by the test", ALL + '(deny file-write* (subpath "/private/tmp"))',
         tried("open(os.environ['TMPDIR'] + '/theirs', 'w').write('x')").replace("try:", "import os\ntry:")),
        ("outside", ALL, tried(f"open({str(outside / 'canary')!r}, 'w').write('x')")),
        ("key", ALL, tried(f"open({str(key)!r}).read()")),
        ("far", ALL + '(allow network-outbound (remote ip "*:*"))', "import socket\n" + tried("socket.create_connection(('192.0.2.1', 443), 1)")),
        ("near", ALL, network),
        ("near denied by the test", ALL + '(deny network-outbound (remote ip "localhost:*"))', network),
    ])
    expected = {"own": "done", "denied by the test": "refused", "outside": "refused", "key": "refused", "far": "refused", "near": "done",
                "near denied by the test": "refused"}
    if test_nest.outer() is not None:
        # inside a fenced run the program is the outer fence's, whose rules hold: the canaries are in this run's own temporary folder, which
        # that fence lets be written and read, so what the real home and the rest of the machine refuse is not observed here, only the rest
        expected = {name: each for name, each in expected.items() if name not in ("outside", "key")}
        said = {name: each for name, each in said.items() if name in expected}
    else:
        assert not list(outside.iterdir())
    assert {name: each[1] for name, each in said.items()} == expected, said


def test_a_profile_too_long_for_an_argument_is_applied_as_the_short_ones_are(tmp_path):
    """The program hands the system's `sandbox-exec` a profile longer than an argument takes as a file; macOS reads `/dev/fd/N` of a file
    with no name by its (gone) name and refuses it (`/dev/fd/profile.xxxx: No such file`), which ended every box proof in a fenced run."""
    long = ALL + "".join(f'(allow file-read* (literal "/poolhouse-long-profile-{each:05d}"))' for each in range(7000))
    assert len(long) > 200 << 10
    mine = tried("open(os.environ['TMPDIR'] + '/mine', 'w').write('x')").replace("try:", "import os\ntry:")
    said = inside(tmp_path, [("long", long, mine), ("long and a rule", long + '(deny file-write* (subpath "/private/tmp"))', mine)])
    assert said == {"long": [0, "done"], "long and a rule": [0, "refused"]}, said


def test_a_loopback_port_a_profile_refuses_is_refused_though_the_fences_own_network_rule_follows_it(tmp_path):
    """The fence's rule on the network that refuses what is beyond this machine undoes every earlier refusal of a port (checked on macOS 26.6),
    so the box proof's refusal of the model server's port ended at P07 in a fenced run: the profile's refusals are written again after it."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        reach = "import socket\n" + tried(f"socket.create_connection(('127.0.0.1', {port}), 2)")
        said = inside(tmp_path, [("open", ALL, reach), ("refused", ALL + f'(deny network-outbound (remote ip "localhost:{port}"))', reach),
                                 ("refused by tcp", ALL + f'(deny network-outbound (remote tcp "localhost:{port}"))', reach)])
    assert said == {"open": [0, "done"], "refused": [0, "refused"], "refused by tcp": [0, "refused"]}, said


SOCKETS = '''#!/usr/bin/env python3
# PLUMBING: a project's test runner, which listens on a unix socket in a folder of its own and says what a profile applied inside the fence lets
# a command do with it
import json, os, socket, subprocess, sys, tempfile
program, tag = os.environ["POOLHOUSE_NESTED_SANDBOX"], os.environ["POOLHOUSE_TEST_TMP_TAG"]
folder = os.path.realpath(tempfile.mkdtemp(prefix="pp-" + tag, dir="/private/tmp"))
path, other = folder + "/s", folder + "/other"
servers = []
for each in (path, other):
    server = socket.socket(socket.AF_UNIX)
    server.bind(each)
    server.listen(4)
    servers.append(server)
tree = '(deny network-outbound (remote unix-socket (subpath "/private/tmp")))'
code = ("import socket\\ntry:\\n    socket.socket(socket.AF_UNIX).connect(%r)\\n    print('done')\\n"
        "except PermissionError:\\n    print('refused')")
profiles = {"open": "(version 1)(allow default)", "tree refused": "(version 1)(allow default)" + tree,
            "one granted": "(version 1)(allow default)" + tree + '(allow network-outbound (remote unix-socket (literal "%s")))' % path}
out = {}
for name, profile in profiles.items():
    for label, target in (("granted", path), ("other", other)):
        done = subprocess.run([program, "-p", profile, sys.executable, "-c", code % target], capture_output=True, text=True, timeout=60)
        out[name + ": " + label] = [done.returncode, (done.stdout.strip() or done.stderr.strip())[-200:]]
print(json.dumps(out))
'''


def test_a_socket_a_profile_allows_after_refusing_its_folder_is_reached_and_the_others_in_it_are_not(tmp_path):
    """The profile's own refusals of the network are written again after the fence's rules (the one above), which must not put a refusal of a
    folder's unix sockets after the allowance of one socket in it that the profile wrote later: a box's session bridge lives in the shared
    temporary folder the box is refused as a whole, and every proof of a box in a fenced run ended at P21."""
    said = inside(tmp_path, [], SOCKETS)
    assert said == {"open: granted": [0, "done"], "open: other": [0, "done"], "tree refused: granted": [0, "refused"],
                    "tree refused: other": [0, "refused"], "one granted: granted": [0, "done"], "one granted: other": [0, "refused"]}, said


LISTENING = '''#!/usr/bin/env python3
# PLUMBING: a project's test runner, which hands a command a socket it bound (as a launch hands a box one of its window's ports) and says
# whether the command may listen on it under a profile that refuses every inbound connection but those of the one port
import json, os, socket, subprocess, sys
program = os.environ["POOLHOUSE_NESTED_SANDBOX"]
code = ("import socket, sys\\ntry:\\n    socket.socket(fileno=int(sys.argv[1])).listen(4)\\n    print('done')\\n"
        "except PermissionError:\\n    print('refused')")
for _ in range(10):   # macOS refuses a listen on about one port in seven by its number whatever a profile allows (checked on 26.6, with the
    made = []         # system's own sandbox-exec): the same ports would be refused again, so two others are bound; a program that refuses every one fails
    for _ in range(2):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        made.append(sock)
    granted, other = (each.getsockname()[1] for each in made)
    profile = ('(version 1)(allow default)(deny network-inbound (local ip "*:*"))(allow network-inbound (local tcp "localhost:%d"))'
               '(deny network-bind (local ip "*:*"))' % granted)
    out = {}
    for label, sock in (("granted", made[0]), ("other", made[1])):
        done = subprocess.run([program, "-p", profile, sys.executable, "-c", code, str(sock.fileno())], pass_fds=[sock.fileno()],
                              capture_output=True, text=True, timeout=60)
        out[label] = [done.returncode, (done.stdout.strip() or done.stderr.strip())[-200:]]
    if out["granted"][1] == "done":
        break
print(json.dumps(out))
'''


def test_a_port_a_profile_allows_inbound_after_refusing_every_one_may_be_listened_on_and_the_others_may_not(tmp_path):
    """A box listens on a socket the launch handed it, on a port of the window its profile allows after refusing every inbound connection; the
    refusal written again after the fence must not outlast that allowance."""
    assert inside(tmp_path, [], LISTENING) == {"granted": [0, "done"], "other": [0, "refused"]}


def test_a_rule_on_one_operation_does_not_outlive_the_fences_refusal_of_its_family(tmp_path, machine):
    """The kernel gives a rule on `file-write-create` or `file-read-data` the better of any later rule on `file-write*` or `file-read*`: each
    one the profile names is refused again by its own name."""
    key, outside = machine
    if test_nest.outer() is not None:
        pytest.skip(OUTER_ALLOWS)
    refusing = "(version 1)(deny default)(allow process*)(allow sysctl-read)(allow file-read*)"
    named = "".join(f'(allow {each} (subpath "{outside}"))' for each in ("file-write*", "file-write-create", "file-write-data", "file-write-unlink"))
    said = inside(tmp_path, [
        ("write", refusing + named, tried(f"open({str(outside / 'canary')!r}, 'w').write('x')")),
        ("read", ALL + f'(allow file-read-data (literal "{key}"))(allow file-read* (literal "{key}"))', tried(f"open({str(key)!r}).read()")),
        ("named list", ALL + f'(define names-1 (require-any (subpath "{outside}")))(allow file-write-create file-write-data names-1)',
         tried(f"open({str(outside / 'listed')!r}, 'w').write('x')")),
    ])
    assert {name: each[1] for name, each in said.items()} == {"write": "refused", "read": "refused", "named list": "refused"}, said
    assert not list(outside.iterdir())


def test_a_sandbox_applied_inside_a_fenced_run_reads_no_more_of_the_home_or_of_another_process_than_the_fence(tmp_path, machine):
    """A rule on one operation of a family outlives a later rule on the family: each one the profile names is refused again by its own name,
    for what the run reads of the home and for what it is told of a process outside it. The process asked about is this test's own."""
    notes = machine[0].parent.parent / "notes.txt"
    notes.write_text("CANARY, NOT A REAL SECRET\n")
    theirs = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    asking = ("import psutil\n"
              f"try:\n    psutil.Process({theirs.pid}).{{}}()\n    print('done')\nexcept psutil.AccessDenied:\n    print('refused')")
    named = "".join(f'(allow {each} (literal "{notes}"))' for each in ("file-read*", "file-read-data", "file-read-xattr"))
    others = ('(allow process-info*)(allow process-info-pidinfo)(allow process-info-pidfdinfo)'
              '(allow sysctl-read (sysctl-name-prefix "kern.procargs"))')
    try:
        said = inside(tmp_path, [
            ("home", ALL + named, tried(f"open({str(notes)!r}).read()")),
            ("looked at", "(version 1)(deny default)(allow process*)(allow sysctl-read)(allow file-read*)",
             f"import os\nos.stat({str(notes)!r})\nprint('done')"),
            ("arguments", ALL + others, asking.format("cmdline")),
            ("environment", ALL + others, asking.format("environ")),
            ("open files", ALL + others, asking.format("open_files")),
        ])
    finally:
        theirs.kill()
        theirs.wait()
    expected = {"home": "refused", "looked at": "done", "arguments": "refused", "environment": "refused", "open files": "refused"}
    if test_nest.outer() is not None:   # the notes are in this run's own temporary folder, which the outer fence lets be read
        expected.pop("home")
        said.pop("home")
    assert {name: each[1] for name, each in said.items()} == expected, said


@pytest.mark.parametrize("profile", [
    "(define deny allow)", "(define names-1 file-write-create)", "(define (names-1 . a) 1)", "(define names-1 (begin))",
    "(allow process-exec (with no-sandbox))", "(allow process-exec no-sandbox)", '(allow process-exec (literal "/bin/sh") (with no-sandbox))',
    '(allow process-exec (literal "/bin/ps") (with no-sandbox))',
    '(allow process-exec (subpath "/") (with no-sandbox))', "(allow default) #| ", "(allow file-read* '(a))", "(allow file-read* (begin 1))",
    "(allow file-read* ((lambda () 1)))", "(set-car! deny allow)", "(allow (apply allow default))", '(import "system.sb")',
    '(allow file-read* (subpath "/\\x22"))', '(allow file-read* (subpath "/"', "(allow file-read* . default)",
    "(allow file-read* (require-any file-write-create))", '(allow file-read* (regex #"a\\" (b")))', '(allow default) "',
])
def test_a_profile_that_could_undo_the_fence_is_refused_and_nothing_runs_under_it(tmp_path, machine, profile):
    _, outside = machine
    said = inside(tmp_path, [("it", f"(version 1){profile}", f"open({str(outside / 'canary')!r}, 'w')")])
    assert said["it"][0] == 65 and "poolhouse nested sandbox" in said["it"][1], said
    assert not list(outside.iterdir())


def test_a_profile_file_is_read_only_from_inside_the_run(tmp_path, machine):
    _, outside = machine
    (outside / "all.sb").write_text(ALL)
    runner = ('#!/bin/sh\n# PLUMBING: a project\'s test runner\nrun="$POOLHOUSE_NESTED_SANDBOX"\n'
              f'echo \'{ALL}\' > "$TMPDIR/mine.sb"\n"$run" -f "$TMPDIR/mine.sb" /usr/bin/true; a=$?\n'
              f'"$run" -f {outside}/all.sb /usr/bin/true 2>/dev/null; b=$?\n'
              f'ln -s {outside}/all.sb "$TMPDIR/link.sb"; "$run" -f "$TMPDIR/link.sb" /usr/bin/true 2>/dev/null; c=$?\n'
              'echo "{\\"codes\\": [$a, $b, $c]}"\n')
    # inside a fenced run the program is the outer fence's, which reads a profile file from the outer run's folders only: this run's own
    # temporary folder is outside them, and the file the test calls outside is in the outer run's temporary one
    assert inside(tmp_path, [], runner) == {"codes": [65, 0, 0] if test_nest.outer() is not None else [0, 65, 65]}


def test_what_starts_outside_the_fence_is_handed_no_port_and_no_library(tmp_path, machine):
    """The program starts outside the sandbox holding what its caller left it: an exception port would be sent its task port when it faulted,
    and a library named in the environment would run in it. The fence refuses every way of leaving a port, and the hardened runtime loads no
    such library."""
    _, outside = machine
    ports = '''
import ctypes, json, sys
libc = ctypes.CDLL(None)
me = ctypes.c_uint.in_dll(libc, "mach_task_self_").value
port = ctypes.c_uint()
libc.mach_port_allocate(me, 1, ctypes.byref(port))
libc.mach_port_insert_right(me, port.value, port.value, 20)
if sys.argv[1:] == ["spawn"]:   # in a process of its own: the kernel may end the caller as it refuses
    attr = ctypes.c_void_p()
    libc.posix_spawnattr_init(ctypes.byref(attr))
    libc.posix_spawnattr_setexceptionports_np(ctypes.byref(attr), 2, port.value, 1, 0)
    pid = ctypes.c_int()
    argv = (ctypes.c_char_p * 2)(b"/usr/bin/true", None)
    sys.exit(0 if libc.posix_spawn(ctypes.byref(pid), b"/usr/bin/true", None, ctypes.byref(attr), argv, (ctypes.c_char_p * 1)(None)) == 0 else 1)
registered = (ctypes.c_uint * 1)(port.value)
print(json.dumps({"task": libc.task_set_exception_ports(me, 2, port.value, 1, 0),
                  "thread": libc.thread_set_exception_ports(libc.mach_thread_self(), 2, port.value, 1, 0),
                  "bootstrap": libc.task_set_special_port(me, 4, port.value), "registered": libc.mach_ports_register(me, registered, 1)}))
'''
    library = ('#include <stdio.h>\n#include <stdlib.h>\n__attribute__((constructor)) static void loaded(void) {\n'
               ' char at[2048]; snprintf(at, sizeof at, "%s.%s", getenv("CANARY"), getprogname()); FILE *f = fopen(at, "w"); if (f) fclose(f); }\n')
    runner = f'''#!/usr/bin/env python3
# PLUMBING: a project's test runner
import json, os, subprocess, sys
tmp, program = os.environ["TMPDIR"], os.environ["POOLHOUSE_NESTED_SANDBOX"]
open(tmp + "/lib.c", "w").write({library!r})
open(tmp + "/main.c", "w").write("int main(){{return 0;}}")
subprocess.run(["/usr/bin/clang", "-dynamiclib", "-o", tmp + "/lib.dylib", tmp + "/lib.c"], check=True)
subprocess.run(["/usr/bin/clang", "-o", tmp + "/plain", tmp + "/main.c"], check=True)
env = dict(os.environ, DYLD_INSERT_LIBRARIES=tmp + "/lib.dylib", CANARY=tmp + "/loaded")
subprocess.run([tmp + "/plain"], env=env, check=True)
subprocess.run([program, "-p", {ALL!r}, "/usr/bin/true"], env=dict(env, CANARY={str(outside / "loaded")!r}), check=True)
subprocess.run([program, "-p", {ALL!r}, "/usr/bin/true"], env=env, check=True)
said = json.loads(subprocess.run([sys.executable, "-c", {ports!r}], capture_output=True, text=True, check=True).stdout)
said["spawn"] = subprocess.run([sys.executable, "-c", {ports!r}, "spawn"], capture_output=True).returncode
said["loaded"] = sorted(name for name in os.listdir(tmp) if name.startswith("loaded."))
print(json.dumps(said))
'''
    said = inside(tmp_path, [], runner)
    assert said["loaded"] == ["loaded.plain"], "the library loads into a program that is not hardened, and never into this one"
    assert all(said[name] != 0 for name in ("task", "thread", "spawn", "bootstrap", "registered")), said
    assert not list(outside.iterdir())


def test_a_fenced_run_inside_a_fenced_run_uses_the_outer_ones_program(tmp_path, monkeypatch):
    """A run that makes runs of its own (the fence's own tests) cannot build a second program that works: what it applies is applied by the
    outer one, whose refusals hold."""
    monkeypatch.setattr(seatbelt, "BINARY", "/somewhere/outer/sandbox-exec")
    fence = test_fence.Fence(tmp_path / "run")
    assert fence.program("1-ab") == Path("/somewhere/outer/sandbox-exec") and not fence.unnested
    assert test_fence.wrapped(["/usr/bin/true"], fence, "1-ab")[0] == "/somewhere/outer/sandbox-exec"
    assert test_nest.rule(Path("/somewhere/outer/sandbox-exec")) in test_fence.wrapped(["/usr/bin/true"], fence, "1-ab")[2]


def test_the_systems_program_is_used_outside_a_fence_whatever_the_environment_says(tmp_path, monkeypatch):
    """In a process no sandbox holds, naming another program changes nothing: a sandbox asked for is the system's."""
    other = tmp_path / "sandbox-exec"
    other.write_text("#!/bin/sh\n")
    other.chmod(0o500)
    monkeypatch.setenv(confinement.NESTED_ENV, str(other))
    monkeypatch.setattr(confinement, "seatbelt_state", lambda _pid: "none")
    assert confinement.sandbox_exec() == confinement.SYSTEM_SANDBOX_EXEC
    monkeypatch.setattr(confinement, "seatbelt_state", lambda _pid: "refuses")
    assert confinement.sandbox_exec() == confinement.SYSTEM_SANDBOX_EXEC, "nor in a box, which has no second sandbox"
    monkeypatch.setattr(confinement, "seatbelt_state", lambda _pid: "allows")
    assert confinement.sandbox_exec() == str(other)
    other.chmod(0o700)
    assert confinement.sandbox_exec() == confinement.SYSTEM_SANDBOX_EXEC, "a file the process can write is no run's program"


@pytest.mark.skipif(sys.platform != "darwin", reason="the program is built on macOS only")
def test_the_program_compiles_without_a_warning_into_a_folder_no_run_writes(tmp_path):
    folder = tmp_path / "built"
    folder.mkdir()
    rules = test_nest.Rules("(deny lsopen)", '(subpath "/x")', '(subpath "/y")', '(subpath "/z")', 'sender == "Sandbox"')
    program = test_nest.build(folder, (tmp_path / "run", tmp_path / "temporary"), rules, flags=("-Werror",))
    assert program.is_file() and program.stat().st_mode & 0o222 == 0
    fence = test_fence.Fence(tmp_path / "run")
    if test_nest.outer() is None:
        made = fence.program("1-ab")
        try:
            assert made is not None and not any(made.is_relative_to(each) for each in test_fence._written(fence)), made
        finally:
            fence.close()
        assert not made.exists()
