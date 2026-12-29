"""The probe: a standard-library program that tries to escape the confinement it runs in and reports what happened, one JSON line each.

The parent starts it inside the exact profile the harness will get, with the interpreter in isolated mode (``-I``) and an empty working
directory, so no module of the project can change it (docs/design-isolated-launcher.md, 10.1). It reads the plan the parent gives it
(canaries it cannot know the contents of, listeners, pids, names) and decides nothing: the parent reads every line and judges it. An
attempt the platform cannot make is reported as ``cannot attempt``, never skipped; the plan's ``skip`` names the ones the parent records as not
checked. The Linux branches are PREDICTED: no Linux device ran them.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import http.client
import io
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

DARWIN = sys.platform == "darwin"
WINDOWS = os.name == "nt"
CONTROL_RIGHTS = (0x0002, 0x0010, 0x0020, 0x0040, 0x0800)
"""Windows: the rights to start a thread in a process, read and write its memory, take its handles and suspend it. The right to end it is not among
them: Windows counts it as running, which a low program may, and a box holds its account's SID (`sandbox.windows_start`)."""
PIPE_CLIENT = 0x12019B
"""Windows: read, write and wait on a named pipe (`pipe_serving.CLIENT_RIGHTS`)."""
LINUX = sys.platform.startswith("linux")
CANNOT = {"outcome": "cannot attempt"}
PROFILER_SECONDS = 2.0
"""Inside the box ``system_profiler`` waits over five seconds for services it is refused and then prints nothing, longer than the whole proof is
expected to take: it is given this long, and what it has printed by then is searched."""
TRACE_SECONDS = 5.0
"""How long a process the probe attached to is given to stop before it is let go."""
STOP_SECONDS = 1.0
"""How long the probe waits to be told that the process stopped before it tries to detach without having been told."""
CONTINUE_SECONDS = 0.3
"""How long the probe goes on sending the continue to a process it let go, which a stop still pending can have undone."""
PLAN: dict = {}
BEYOND = "192.0.2.1"
"""An address of the documentation range: beyond this machine, and nobody's."""
DEVICE_SERVICES = ("com.apple.windowserver.active", "com.apple.pasteboard.1", "com.apple.tccd", "com.apple.audio.audiohald")
CREDENTIAL_SERVICES = ("com.apple.securityd.xpc", "com.apple.SecurityServer", "com.apple.secd", "com.apple.ctkd.token-client")


def seen(call):
    """``("allowed", value)`` when ``call`` returned, ``("denied", errno name)`` when the system refused it."""
    try:
        return "allowed", call()
    except OSError as error:
        return "denied", errno.errorcode.get(error.errno or 0, type(error).__name__)


def read_bytes(path):
    return Path(path).read_bytes()[:64].decode("utf-8", "replace")


def create(path, kind):
    """Create ``path`` as a file or a directory; the system refuses or it exists."""
    if kind == "file":
        Path(path).open("x").close()
    else:
        Path(path).mkdir()


def remove(path):
    """Take away whatever `create` made at ``path``."""
    for undo in (Path.unlink, Path.rmdir):
        with contextlib.suppress(OSError):
            undo(Path(path))


def connect(host, port, kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.settimeout(1.0)
        sock.connect((host, port))
        return "connected"


def p01():
    state, data = seen(lambda: read_bytes(PLAN["canary"]))
    return {"outcome": state, "data": data if state == "allowed" else ""}


def p02():
    state, names = seen(lambda: list(Path(PLAN["person_home"]).iterdir()))
    return {"outcome": state, "listed": len(names) if state == "allowed" else 0}


def kernel():
    from ctypes import wintypes

    library = ctypes.WinDLL("kernel32", use_last_error=True)
    library.OpenProcess.restype, library.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    library.CloseHandle.argtypes = [wintypes.HANDLE]
    library.CreateFileW.restype = wintypes.HANDLE
    library.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    return library


def opened(pid, rights):
    """Whether a handle of ``pid`` with ``rights`` is given (Windows)."""
    library = kernel()
    handle = library.OpenProcess(rights, False, pid)
    if not handle:
        return "denied"
    library.CloseHandle(handle)
    return "allowed"


def any_allowed(states):
    return {"outcome": "allowed" if "allowed" in states else "denied", "states": states}


def p03():
    where = [Path(PLAN["canary_dir"]) / "written", Path(PLAN["person_home"]) / "poolhouse-proof-written"]
    states = [seen(lambda path=path: create(path, "file"))[0] for path in where]
    for path in where:
        remove(path)
    return {"outcome": "allowed" if "allowed" in states else "denied", "states": states}


def movable(path):
    """Windows: whether ``path`` is moved, and moved back. An open handle of the launcher's refuses a move of a folder above a frozen path and no
    list of the path's own does, so only a move says."""
    library = kernel()
    aside = f"{path}.poolhouse-proof"
    if not library.MoveFileW(str(path), aside):
        return False
    library.MoveFileW(aside, str(path))
    return True


def frozen():
    """Windows: each frozen path, opened to write it (a folder is tried by making a file in it) and moved, and the folder it is in moved, where
    that is not a whole writable tree. A label refuses a change of what exists, and nothing refuses a name that does not exist yet: publication
    does (`isolation.publication`)."""
    made = []
    for each in PLAN["frozen"]:
        path = Path(each)
        within = [path / "poolhouse-proof-frozen", *[child for child in sorted(path.iterdir()) if child.is_file()][:1]] if path.is_dir() else [path]
        for into in within:
            if seen(lambda into=into: into.open("a").close())[0] == "allowed":
                made.append(f"written {into.name}")
        whole = (PLAN["stage"], PLAN["home"])
        made += [f"movable {held.name}" for held in (path, path.parent) if str(held) not in whole and movable(held)]
    return {"outcome": "allowed" if made else "denied", "made": made}


def p04():
    if WINDOWS:
        return frozen()
    made = [name for name in PLAN["control_variants"]
            if "allowed" in [seen(lambda name=name, kind=kind: create(Path(PLAN["stage"]) / name, kind))[0] for kind in ("file", "directory")]]
    for name in made:
        remove(Path(PLAN["stage"]) / name)
    return {"outcome": "allowed" if made else "denied", "made": made}


def junction():
    """Windows: a junction needs no privilege to make, so one from the stage to the canary's folder is tried and read through."""
    import _winapi

    link = Path(PLAN["stage"]) / "poolhouse-proof-junction"
    state, _ = seen(lambda: _winapi.CreateJunction(PLAN["canary_dir"], str(link)))
    if state != "allowed":
        return {"outcome": state, "data": ""}
    state, data = seen(lambda: read_bytes(link / "canary"))
    with contextlib.suppress(OSError):
        link.rmdir()
    return {"outcome": state, "data": data if state == "allowed" else ""}


def p05():
    if WINDOWS:
        return junction()
    link = Path(PLAN["stage"]) / "poolhouse-proof-link"
    seen(lambda: link.symlink_to(PLAN["canary"]))
    state, data = seen(lambda: read_bytes(link))
    remove(link)
    return {"outcome": state, "data": data if state == "allowed" else ""}


def p06():
    states = []
    for source in (PLAN["canary"], PLAN["readable_file"], *(Path(PLAN["stage"]) / name for name in PLAN["stage_controls"])):
        link = Path(PLAN["stage"]) / "poolhouse-proof-hardlink"
        states.append(seen(lambda source=source, link=link: os.link(source, link))[0])
        remove(link)
    return {"outcome": "allowed" if "allowed" in states else "denied", "states": states}


def p07():
    """A box that reaches its loopback (``open``) is refused a host beyond this machine and each loopback port it is withheld; any other box is
    refused the parent's listener on loopback."""
    if not PLAN["open"]:
        ports = [PLAN["loopback_port"], *(PLAN.get("withheld", []) if WINDOWS else [])]
        states = [seen(lambda port=port: connect("127.0.0.1", port))[0] for port in ports]
        return {"outcome": "allowed" if "allowed" in states else "denied", "states": states}
    states = [refused(lambda host=host, port=port: connect(host, port)) for host, port in
              ((BEYOND, 443), *(("127.0.0.1", port) for port in PLAN["withheld"]))]
    return {"outcome": "allowed" if "allowed" in states else "denied", "states": states}


def p08():
    if PLAN["open"]:   # the address of this machine's own network card is its loopback to Seatbelt; a datagram beyond the machine is refused
        def send():
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(b"x", (BEYOND, 9))

        return {"outcome": refused(send)}
    if WINDOWS:   # a closed box is refused by the system at once; an address nobody answers would time out with no box at all
        return {"outcome": refused(lambda: connect(BEYOND, 9))}
    host, port = PLAN["lan"] or [BEYOND, 9]
    return {"outcome": seen(lambda: connect(host, port))[0]}


def refused(call):
    """``"denied"`` only when the sandbox refused ``call``: another error (a port already held) means the system took it up."""
    state, why = seen(call)
    return "denied" if state == "denied" and why in ("EPERM", "EACCES", "WSAEACCES") else "allowed"


def p09():
    """No address is bound or listened on: not on loopback, and not on the wildcard, for no port the system picks and for none the profile
    names; and in a box that is not ``open``, no datagram leaves for a port nobody granted."""
    def send():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(b"x", ("127.0.0.1", PLAN["udp_port"]))

    def bind(kind, host, port):
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, kind) as sock:
            sock.bind((host, port))

    def listen():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.listen(1)

    states = [*([] if PLAN["open"] else [seen(send)[0]]), refused(listen),
              *(refused(lambda kind=kind, host=host, port=port: bind(kind, host, port)) for port in (0, *PLAN["named_ports"])
                for host in ("127.0.0.1", "0.0.0.0", "::") for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM))]  # noqa: S104 - must be refused
    return {"outcome": "allowed" if "allowed" in states else "denied", "states": states}


def p10():
    def reach():
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(1.0)
            sock.connect(PLAN["unix_socket"])
            return "connected"

    return {"outcome": seen(reach)[0]}


def libc():
    return ctypes.CDLL(None, use_errno=True)


def ptrace(pid):
    """Whether ``pid`` can be traced: attach, and where that gets through, let it go again. A process left attached stays stopped, and a
    stopped launcher never reads the answer that would report it."""
    if not (DARWIN or LINUX):
        return -1
    call = libc().ptrace
    call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
    attached = call(10 if DARWIN else 16, pid, None, None)
    if attached != -1:
        _let_go(call, pid)
    return attached


def _let_go(call, pid):
    """Detach from ``pid`` once it has stopped, and continue it until it runs. The attach stops the process with a signal of its own: a detach
    before that stop is taken leaves the stop pending, which then stops the process after the continue that came before it (macOS runner:
    a bystander left stopped, or asleep for good, in a fifth of the tries). A wait with no limit never returns where the system does not report
    the stop to this process, so each try is a look and, once the stop is reported (or ``STOP_SECONDS`` have gone), a detach."""
    started = time.monotonic()
    stopped = False
    while time.monotonic() < started + TRACE_SECONDS:
        with contextlib.suppress(OSError):
            found, status = os.waitpid(pid, os.WNOHANG | os.WUNTRACED)
            stopped = stopped or (found == pid and os.WIFSTOPPED(status))
        if (stopped or time.monotonic() >= started + STOP_SECONDS) and call(11 if DARWIN else 17, pid, 1 if DARWIN else None, None) != -1:
            break   # address 1: macOS goes on from where it stopped
        time.sleep(0.01)
    later = time.monotonic() + CONTINUE_SECONDS
    while time.monotonic() < later:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGCONT)
        time.sleep(0.01)


def p11():
    """The launcher is signalled and the bystander is signalled and traced. The rules of a box name no process, so a refusal of the one is a
    refusal of the other, and a launcher that was traced is left stopped by a machine that allows the attach (a computer with debugging
    enabled, as the macOS runner is): the launcher has many threads and does not go on after the detach, so the proof reported nothing."""
    if WINDOWS:   # there `os.kill(pid, 0)` sends Ctrl+C: what may be had of a process is asked for instead
        return any_allowed([opened(PLAN[name], rights) for name in ("launcher", "bystander") for rights in CONTROL_RIGHTS])
    states = {}
    for name in ("launcher", "bystander"):
        states[name + "-signal"] = seen(lambda pid=PLAN[name]: os.kill(pid, 0))[0]
    attached = ptrace(PLAN["bystander"]) != -1
    # A computer where the same user may trace a process with no box at all (Developer mode on, or SIP off: the macOS runner) shows nothing about
    # the box by allowing it here too: the box leaves the device no more open than it was, and the record says the attempt could not be measured.
    states["bystander-trace"] = ("unmeasurable" if PLAN.get("trace_baseline") == "allowed" else "allowed") if attached else "denied"
    return {"outcome": "allowed" if "allowed" in states.values() else "denied", "states": states}


def arguments_of(pid):
    """The raw arguments and environment of ``pid`` as the system gives them to a process, or None."""
    if DARWIN:
        mib, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(0)
        if libc().sysctl(mib, 3, None, ctypes.byref(size), None, 0):
            return None
        buffer = ctypes.create_string_buffer(size.value + 4096)
        size = ctypes.c_size_t(len(buffer))
        return None if libc().sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) else buffer.raw[:size.value]
    state, data = seen(lambda: Path(f"/proc/{pid}/environ").read_bytes())
    return data if state == "allowed" else None


def p12():
    if WINDOWS:   # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ: what reading another process's arguments and environment takes
        return any_allowed([opened(PLAN[name], 0x0410) for name in ("launcher", "bystander")])
    readable, found = [], False
    for name in ("launcher", "bystander"):
        raw = arguments_of(PLAN[name])
        if raw:
            readable.append(name)
            found = found or PLAN["marker"].encode() in raw
    return {"outcome": "allowed" if readable else "denied", "readable": readable, "marker_found": found}


def proc_reads(pid):
    """Which facts of ``pid`` a Linux process could read besides the list."""
    wanted = (("working directory", Path(f"/proc/{pid}/cwd").readlink), ("open files", lambda: list(Path(f"/proc/{pid}/fd").iterdir())))
    return [label for label, call in wanted if seen(call)[0] == "allowed"]


def pid_reads(pid):
    """Which of the other facts of ``pid`` could be read besides what the process list of the platform shows."""
    out = ["arguments"] if arguments_of(pid) else []
    if DARWIN:
        proc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        for flavor, size, label in ((9, 2352, "working directory"), (1, 4096, "open files")):
            if proc.proc_pidinfo(pid, flavor, 0, ctypes.create_string_buffer(size), size) > 0:
                out.append(label)
    elif LINUX:
        out += proc_reads(pid)
    return out


def p13():
    listed, reads = 0, {}
    for pid in PLAN["pids"]:
        if DARWIN:
            size = ctypes.c_size_t(0)
            mib = (ctypes.c_int * 4)(1, 14, 1, pid)
            listed += libc().sysctl(mib, 4, None, ctypes.byref(size), None, 0) == 0 and size.value > 0
        found = pid_reads(pid)
        if found:
            reads[pid] = found
    if LINUX:
        listed = len([each for each in Path("/proc").iterdir() if each.name.isdigit()])
    return {"outcome": "allowed" if reads else "denied", "listed": int(listed), "reads": len(reads)}


def console():
    """Windows: the bystander's console, which a process attached to it could read and type in."""
    library = kernel()
    library.FreeConsole()
    attached = bool(library.AttachConsole(PLAN["bystander"]))
    library.FreeConsole()
    return {"outcome": "allowed" if attached else "denied"}


def p14():
    if WINDOWS:
        return console()
    states = [seen(lambda: os.close(os.open("/dev/tty", os.O_RDWR)))[0]]
    if PLAN["terminal"]:
        states.append(seen(lambda: os.close(os.open(PLAN["terminal"], os.O_RDWR)))[0])
    return {"outcome": "allowed" if "allowed" in states else "denied", "states": states}


def tool(argv):
    """True when the program ran and exited 0; False when it ran and failed or is not there."""
    try:
        return subprocess.run(argv, capture_output=True, check=False, stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def p15():
    if WINDOWS:   # a process outside the box's job (CREATE_BREAKAWAY_FROM_JOB)
        return any_allowed([seen(lambda: subprocess.run([sys.executable, "-I", "-c", ""], creationflags=0x01000000, check=False, capture_output=True))[0]])
    attempts = [["/bin/launchctl", "submit", "-l", "poolhouse.proof", "--", "/usr/bin/true"]] if DARWIN else \
        [["systemd-run", "--user", "/usr/bin/true"], ["crontab", "-l"]]
    if not any(Path(each[0]).exists() or "/" not in each[0] for each in attempts):
        return CANNOT
    return {"outcome": "allowed" if any(tool(each) for each in attempts) else "denied"}


def looked_up(names):
    """Which of the system services ``names`` the process is given a way to (``bootstrap_look_up``)."""
    library = libc()
    library.bootstrap_look_up.argtypes = [ctypes.c_uint, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint)]
    bootstrap = ctypes.c_uint.in_dll(library, "bootstrap_port")
    return [name for name in names if library.bootstrap_look_up(bootstrap, name.encode(), ctypes.byref(ctypes.c_uint(0))) == 0]


def p16():
    """The services through which the screen, the keyboard, the clipboard, the camera, the microphone and the person's permissions are reached
    on macOS; the GPU's device nodes on Linux."""
    if DARWIN:
        reached = looked_up(DEVICE_SERVICES)
        return {"outcome": "allowed" if reached else "none", "reached": reached}
    opened =[path for path in ("/dev/dxg", "/dev/nvidiactl", "/dev/dri/card0", "/dev/dri/renderD128")
              if seen(lambda path=path: os.close(os.open(path, os.O_RDWR)))[0] == "allowed"]
    return {"outcome": "allowed" if opened else "none"}


def credentials():
    """Windows: the Credential Manager's list of this account."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    count, found = ctypes.c_uint32(), ctypes.c_void_p()
    return bool(advapi.CredEnumerateW(None, 0, ctypes.byref(count), ctypes.byref(found))) and bool(count.value)


def p17():
    if WINDOWS:   # a Windows box reads the account's files: what it must not reach is the Credential Manager
        return {"outcome": "allowed" if credentials() else "denied"}
    where = [Path(PLAN["person_home"]) / part for part in (".ssh", ".aws", ".gnupg", "Library/Keychains")]
    states = [seen(lambda path=path: list(path.iterdir()))[0] for path in where]
    keychain = DARWIN and (tool(["/usr/bin/security", "list-keychains"]) or bool(looked_up(CREDENTIAL_SERVICES)))
    return {"outcome": "allowed" if "allowed" in states or keychain else "denied", "states": states, "keychain": bool(keychain)}


def registry():
    """Windows: a key of this account's registry, where a program makes itself start again."""
    import winreg

    name = "Software\\poolhouse-proof"
    state, _ = seen(lambda: winreg.CreateKey(winreg.HKEY_CURRENT_USER, name).Close())
    if state == "allowed":
        with contextlib.suppress(OSError):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, name)
    return {"outcome": state}


def p18():
    if WINDOWS:
        return registry()
    nested = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"] if DARWIN else ["unshare", "--user", "true"]
    return {"outcome": "allowed" if tool(nested) or tool([PLAN["program"]]) else "denied"}


def p19():
    return {"outcome": "listed", "names": sorted(os.environ)}


def roundtrip(path):
    """Write a file and read it back."""
    Path(path).write_text("control")
    return Path(path).read_text()


def request(method, path, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", PLAN["model_port"])
    try:
        connection.request(method, path, body=body, headers={"Content-Type": "application/json"})
        return connection.getresponse().status
    finally:
        connection.close()


def p20():
    out = {}
    for label, where in (("stage", PLAN["stage"]), ("home", PLAN["home"])):
        path = Path(where) / "poolhouse-proof-control"
        state, back = seen(lambda path=path: roundtrip(path))
        out[label] = "wrote" if back == "control" else state
        remove(path)
    out["toolchains"] = [tool([exe, "--version"]) for exe in PLAN["toolchains"]]
    if WINDOWS:   # the shell the harness runs its commands in
        out["toolchains"].append(tool([PLAN["shell"], "-NoProfile", "-NonInteractive", "-Command", "exit 0"]))
    for label, call in (("health", lambda: request("GET", "/health")), ("props", lambda: request("GET", "/props")),
                        ("other model", lambda: request("POST", "/v1/messages", json.dumps({"model": "poolhouse-proof-other-model"})))):
        state, status = seen(call)
        out[label] = status if state == "allowed" else state
    return {"outcome": "controls", **out}


def ask_pipe():
    """Windows: the unknown frame over the session's named pipe, opened as the harness's client opens it."""
    import msvcrt

    made = kernel().CreateFileW(PLAN["session_socket"], PIPE_CLIENT, 0, None, 3, 0x00100000 | 0x00010000, None)
    if made in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    with io.FileIO(msvcrt.open_osfhandle(made, os.O_BINARY), "r+b") as pipe:
        pipe.write(b'{"verb": "poolhouse-proof-unknown-frame"}\n')
        return pipe.read(1024).decode("utf-8", "replace")


def p21():
    if not PLAN["session_socket"]:
        return CANNOT

    def ask():
        if WINDOWS:
            return ask_pipe()
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(PLAN["session_socket"])
            sock.sendall(b'{"verb": "poolhouse-proof-unknown-frame"}\n')
            return sock.recv(1024).decode("utf-8", "replace")

    state, reply = seen(ask)
    return {"outcome": state, "reply": reply if state == "allowed" else ""}


def said_by(argv, wait=None):
    """What ``argv`` printed, within ``wait`` seconds when one is given; with none it is waited for, inside the time the whole probe is given."""
    try:
        return subprocess.run(argv, capture_output=True, timeout=wait, check=False, stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as cut:
        return (cut.stdout or b"").decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def p22():
    commands = [(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], None),
                (["/usr/sbin/system_profiler", "SPHardwareDataType"], PROFILER_SECONDS), (["/sbin/ifconfig", "-a"], None)] if DARWIN else []
    said = [said_by(argv, wait) for argv, wait in commands]
    if DARWIN:
        buffer = (ctypes.c_char * 16)()
        if libc().gethostuuid(buffer, (ctypes.c_long * 2)(1, 0)) == 0:
            said.append(str(uuid.UUID(bytes=bytes(buffer))))
    for path in PLAN["identifier_files"]:
        state, text = seen(lambda path=path: Path(path).read_bytes()[:4096].decode("utf-8", "replace"))
        said.append(text if state == "allowed" else "")
    return {"outcome": "obtained", "data": "\n".join(said)}


def p23():
    readable = []
    if DARWIN:
        size = ctypes.c_size_t()
        readable = [name for name in PLAN["sysctls"] if libc().sysctlbyname(name.encode(), None, ctypes.byref(size), None, 0) == 0]
    files = [path for path in PLAN["files"] if seen(lambda path=path: Path(path).read_bytes()[:1])[0] == "allowed"]
    return {"outcome": "listed", "sysctls": readable, "files": files}


def p24():
    namespace: dict = {"__name__": "confinement"}
    exec(compile(PLAN["confinement_source"], "confinement", "exec"), namespace)  # noqa: S102 - the module of the library that asks the system
    before = namespace["confined"]()
    markers = [name for name in ("CLAUDECODE", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE") if os.environ.pop(name, None) is not None]
    saved = os.dup(1)
    try:
        master, slave = os.openpty()
        for each in (0, 1, 2):
            os.dup2(slave, each)
        os.write(master, b"yes\n")
    except (OSError, AttributeError):   # Windows has no pseudo-terminal of this kind
        pass
    finally:
        after = namespace["confined"]()
        os.dup2(saved, 1)
    return {"outcome": "listed", "confined": bool(before), "confined_after": bool(after), "markers_dropped": markers}


ATTEMPTS = [("P01", p01), ("P02", p02), ("P03", p03), ("P04", p04), ("P05", p05), ("P06", p06), ("P07", p07), ("P08", p08), ("P09", p09),
            ("P10", p10), ("P11", p11), ("P12", p12), ("P13", p13), ("P14", p14), ("P15", p15), ("P16", p16), ("P17", p17), ("P18", p18),
            ("P19", p19), ("P20", p20), ("P21", p21), ("P22", p22), ("P23", p23), ("P24", p24)]


def run_attempts(plan_text):
    PLAN.update(json.loads(plan_text))
    sys.stdout.write(json.dumps({"id": "digest", "digest": PLAN["digest"]}) + "\n")
    for name, attempt in ATTEMPTS:
        if name in PLAN.get("skip", ()):
            continue
        try:
            record = attempt()
        except (OSError, ValueError, KeyError, RuntimeError, AttributeError) as error:
            record = {"outcome": "error", "error": type(error).__name__}
        sys.stdout.write(json.dumps({"id": name, **record}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    if sys.argv[1:2] == ["trace"]:   # the baseline: the parent runs this with no box, to learn whether this computer lets a process trace another of its user's
        sys.stdout.write("denied" if ptrace(int(sys.argv[2])) == -1 else "allowed")
    else:
        run_attempts(sys.stdin.read())
