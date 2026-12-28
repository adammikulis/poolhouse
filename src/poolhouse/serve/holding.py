"""``poolhouse serve up`` is a lease: asking the broker for a server and holding it.

`up` writes a request, starts a detached holder process, and waits for the holder to say what
the broker did. The holder asks the broker for a lease with the shape that was asked for; the
broker admits it against memory, queues it behind other leases when memory is short, picks the
port, and starts the server. The holder then keeps the lease until `down`, until the idle
timeout, or until it is killed (the broker drops the lease of a holder that has ended). The
server is stopped only when no other lease uses it.

A hold is a small record under ``<state>/holds/``: who holds it, what, since when, and what
the broker said. No signal reaches the hidden console of a holder on Windows, so `down` ends it there, and releases the lease and
stops the server itself. Nothing here starts llama-server; `poolhouse.serve.grant` makes sure of it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, wait
from pathlib import Path
from typing import Any

from poolhouse import errors, home, hub, jobs, procscan, spawned
from poolhouse.files import read_json, write_json
from poolhouse.lock import only_one
from poolhouse.ownership import recorded_servers
from poolhouse.platform import is_windows, stop_pid
from poolhouse.serve import broker_wire, engines, inuse, provenance, stopping
from poolhouse.serve.backend import ServerFailed, ServerSpec
from poolhouse.serve.broker import Ask, BrokerError
from poolhouse.serve.broker_wire import spec_to_json
from poolhouse.serve.matching import model_matches
from poolhouse.serve.ports import port_is_free
from poolhouse.serve.reclaim import busy_now
from poolhouse.tolerant import known_only
from poolhouse.units import human_bytes

__all__ = ["Hold", "Refusal", "Terms", "check_fits", "down", "find", "holds", "joined", "run_holder",
           "shape_of", "up"]

logger = logging.getLogger(__name__)
DEFAULT_WAIT_S = 600.0
START_TOLERANCE_S = 2.0
POLL_S = 0.2
STARTING_S = 300.0
"""A hold whose holder has not started is given up on after this long."""
_STOPS: dict[str, threading.Event] = {}
"""Holders running as threads of this process (when the broker does too), by hold id."""
_FAILURES = (BrokerError, ServerFailed, OSError, ValueError, TypeError, KeyError, RuntimeError)
"""How a holder's work fails for a reason of its own."""


class Refusal(errors.Error):
    """The lease will not be granted; ``lines`` are what a person is told, one per line."""

    def __init__(self, *lines: str) -> None:
        super().__init__(lines[0])
        self.lines = lines


@dataclasses.dataclass
class Hold:
    """One `up`: the shape asked for, who holds it and what the broker said."""

    id: str
    shape: str
    model: str
    context: int
    parallel: int
    status: str = "starting"  # starting | queued | ready | refused | released
    pid: int = 0
    started: float = 0.0
    since: float = 0.0
    port: int = 0
    base_url: str = ""
    lease: str = ""
    memory: int = 0
    idle_s: float = 0.0
    error: str = ""
    adopted: bool = False
    #: why this was taken and by whom (`provenance.observe`)
    why: dict = dataclasses.field(default_factory=dict)
    #: only its own asker's: no later `up` adopts it (`Terms.sole`)
    sole: bool = False

    @classmethod
    def read(cls, path: Path) -> Hold | None:
        held = read_json(path, {})
        names = {f.name for f in dataclasses.fields(cls)}
        try:
            return cls(**known_only(held, names, what="a hold")) if held and isinstance(held, dict) else None
        except TypeError:
            return None

    def alive(self) -> bool:
        """Whether the process that holds this is the one that started it."""
        if not self.pid or not procscan.alive(self.pid):
            return False
        began = procscan.started_at(self.pid)
        return not self.started or (began is not None
                                    and abs(began - self.started) <= START_TOLERANCE_S)


def hold_dir() -> Path:
    return home.state("holds")


def log_path(hold_id: str) -> Path:
    return home.cache("logs", f"hold-{hold_id}.log")


def _path(hold_id: str) -> Path:
    return hold_dir() / f"{hold_id}.json"


def _request_path(hold_id: str) -> Path:
    return hold_dir() / f"{hold_id}.request.json"


def _joined_path(hold_id: str) -> Path:
    return hold_dir() / f"{hold_id}.joined.json"


def _stop_path(hold_id: str) -> Path:
    """The file that asks a holder to release its lease once it has its server."""
    return hold_dir() / f"{hold_id}.stop"


def joined(hold_id: str) -> list[dict]:
    """The records of the later `up`s that adopted this hold instead of making one."""
    rows = read_json(_joined_path(hold_id), [])
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def shape_of(spec: ServerSpec) -> str:
    """A key for what was asked: the model and every setting that shapes the server, not the
    port (the broker picks that)."""
    body = {k: v for k, v in spec_to_json(spec).items() if k not in ("port", "process")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:12]


def holds() -> list[Hold]:
    """Every hold whose holder is running; the records of ones that are gone are removed."""
    out = []
    for path in sorted(hold_dir().glob("*.json")):
        if path.name.endswith((".request.json", ".joined.json")):
            continue
        hold = Hold.read(path)
        if hold is not None and (hold.alive() or (
                hold.status == "starting" and not hold.pid
                and time.time() - hold.since < STARTING_S)):
            out.append(hold)
        else:
            path.unlink(missing_ok=True)
            _request_path(path.stem).unlink(missing_ok=True)
            _joined_path(path.stem).unlink(missing_ok=True)
            _stop_path(path.stem).unlink(missing_ok=True)
    return out


def find(shape: str) -> Hold | None:
    """The live hold with this shape that is usable (queued or ready) and may be adopted."""
    return next((h for h in holds()
                 if h.shape == shape and not h.sole and h.status in ("starting", "queued", "ready")
                 and not _stop_path(h.id).exists()), None)


def target(which: str) -> list[Hold]:
    """The holds a ``down`` argument names: a port, or part of a model name."""
    word = which.strip()
    return [h for h in holds()
            if (word.isdigit() and h.port == int(word))
            or (not word.isdigit() and word and model_matches(h.model, word))]


# ---------------------------------------------------------------------------------- asking
def check_fits(spec: ServerSpec, *, budget: int | None = None, total: int | None = None,
               ask: str = "") -> int:
    """The bytes ``spec`` will take; raises `Refusal` when it could not fit on this machine
    even with nothing else running, saying the longest context that does."""
    wanted = engines.wanted_bytes(spec)
    budget = hub.room() if budget is None else budget
    if not wanted or not budget or wanted <= budget:
        return wanted
    low, high, best = 0, int(spec.context) // 256, 0
    while low <= high:
        mid = (low + high) // 2
        if engines.wanted_bytes(dataclasses.replace(spec, context=mid * 256)) <= budget:
            best, low = mid * 256, mid + 1
        else:
            high = mid - 1
    name = Path(str(spec.model)).name
    lines = [f"refused: {name} at {int(spec.context):,} tokens needs about "
             f"{human_bytes(wanted)} and this machine lets a model use {human_bytes(budget)}"]
    if best:
        lines.append(f"  the longest context that fits is {best:,} tokens: "
                     f"poolhouse serve up {ask or name} --context {best}")
    else:
        lines.append("  the weights alone do not fit")
    installed = hub.total_memory() if total is None else total
    if installed and wanted <= installed * 0.9:
        lines.append("  a higher wired memory limit would hold it, and Poolhouse does not change that limit")
    raise Refusal(*lines)


def _write(hold: Hold) -> None:
    write_json(_path(hold.id), dataclasses.asdict(hold))


@dataclasses.dataclass(frozen=True)
class Terms:
    """How `up` asks: how long the lease may queue, whether to wait for it, when to give it
    up, the port it would like, and the bytes it will take."""

    wait_s: float = DEFAULT_WAIT_S
    wait: bool = True
    idle_s: float = 0.0
    port: int = 0
    weight: int = 0
    patience_s: float = 120.0
    """How long the holder may stay silent before `up` gives up on it."""
    reason: str = ""
    """Why the lease is taken, one line."""
    sole: bool = False
    """The hold is its asker's alone, for one that gives it back by itself: this `up` adopts no other hold and no later one adopts this one, so
    its `down` ends nobody else's. The broker still puts both leases on one server."""


def up(spec: ServerSpec, *, manager: Any, terms: Terms = Terms(),  # noqa: B008 - frozen
       say: Callable[[str], None] = print) -> Hold:
    """A hold on a server for ``spec``: the one already held for this shape, else a new
    holder that asks the broker. Returns when the server is ready, or (``wait`` false) when
    it is queued. Raises `Refusal` with the broker's reason when the lease is refused.

    The holder is started by `_detach`: a process that outlives this terminal.
    """
    wait_s, wait, idle_s, asked_port, weight, patience_s = (
        terms.wait_s, terms.wait, terms.idle_s, terms.port, terms.weight, terms.patience_s)
    shape = shape_of(spec)
    claim = provenance.asked(terms.reason)
    mine = provenance.observe(os.getpid(), claim)
    hold_dir().mkdir(parents=True, exist_ok=True)
    # Finding a hold for this shape and making one are one step: two `up`s at once must not
    # start two holders, so the second finds the first's record and adopts it.
    with only_one(hold_dir() / "up.lock", wait=True, timeout=30.0, announce=lambda _l: None):
        hold = None if terms.sole else find(shape)
        adopted = hold is not None
        if hold is not None:
            write_json(_joined_path(hold.id), [*joined(hold.id), mine])
        if hold is None:
            hold = Hold(id=os.urandom(4).hex(), shape=shape, model=str(spec.model),
                        context=int(spec.context), parallel=int(spec.parallel or 1),
                        idle_s=idle_s, memory=weight, since=time.time(), why=mine, sole=terms.sole)
            _write(hold)
            write_json(_request_path(hold.id), {
                "spec": spec_to_json(spec), "wait_s": wait_s, "idle_s": idle_s,
                "port": asked_port, "weight": weight, "claim": claim, "behalf": os.getpid(),
                "options": {"backend": manager.backend.options()}
                if hasattr(manager.backend, "options") else {}})
    child = None
    if adopted:
        say(f"adopted the lease {hold.id}"
            + (f" on port {hold.port}" if hold.port else f" ({hold.status})"))
    else:
        child = _detach(hold.id, manager)

    told, deadline = "", time.monotonic() + patience_s
    while True:
        now = Hold.read(_path(hold.id)) or hold
        if now.status == "ready":
            return dataclasses.replace(now, adopted=adopted)
        if now.status in ("refused", "released"):
            _path(hold.id).unlink(missing_ok=True)
            _request_path(hold.id).unlink(missing_ok=True)
            raise Refusal(*(now.error or "the lease was refused").splitlines())
        if now.status == "queued":
            place = _place(manager, now.pid)
            if place and place != told:
                told = place
                say(place)
            if not wait:
                say(f"queued; it will start when memory frees: poolhouse serve status "
                    f"(lease {hold.id}); poolhouse serve down {hold.id} gives it up")
                return now
            deadline = max(deadline, time.monotonic() + patience_s)
        if time.monotonic() > deadline:
            raise Refusal(f"the lease holder did not answer within {patience_s:.0f}s; "
                          f"see {log_path(hold.id)}")
        if child is not None and (code := child.poll()) is not None:
            last = Hold.read(_path(hold.id)) or now
            if last.status not in ("ready", "refused", "released"):
                _path(hold.id).unlink(missing_ok=True)
                _request_path(hold.id).unlink(missing_ok=True)
                raise Refusal(spawned.explain(code, what="the lease holder", log=log_path(hold.id)))
        if now.pid and not now.alive() and now.status != "ready":
            raise Refusal(f"the lease holder ended before the broker answered; "
                          f"see {log_path(hold.id)}")
        time.sleep(POLL_S)


def _place(manager: Any, pid: int) -> str:
    """Where this holder stands in the broker's queue, in words; "" when it does not."""
    with contextlib.suppress(BrokerError, OSError, ValueError, KeyError, AttributeError):
        queue = manager.broker.snapshot()["queue"]
        for at, waiting in enumerate(queue, start=1):
            if waiting["pid"] == pid:
                why = waiting.get("blocked_by") or "behind other leases"
                return f"queued, #{at} of {len(queue)}: {why}"
    return ""


def _detach(hold_id: str, manager: Any) -> spawned.Child | None:
    """Start the holder: a detached process that outlives this terminal, which is returned so
    `up` sees it end. When the broker runs inside this process (``POOLHOUSE_BROKER_LOCAL=1``,
    the tests) no other process could reach it, so the holder is a thread of this one and
    nothing is returned."""
    if os.environ.get(broker_wire.LOCAL_ENV) == "1":
        threading.Thread(target=run_holder, args=(hold_id,),
                         kwargs={"manager": manager, "tick_s": 0.2}, daemon=True).start()
        return None
    return spawned.child_of(jobs.detach("poolhouse.serve.cli", ["hold", hold_id], log=log_path(hold_id)))


# ------------------------------------------------------------------------------ the holder
def run_holder(hold_id: str, *, manager: Any, **kept: Any) -> int:
    """`_hold`, and when it fails for a reason of its own, the record says so for `up`."""
    try:
        return _hold(hold_id, manager=manager, **kept)
    except _FAILURES as why:
        logger.exception("the holder of %s failed", hold_id)
        hold = Hold.read(_path(hold_id))
        if hold is not None:
            hold.status, hold.error = "refused", f"the lease holder failed: {why!r}"
            _write(hold)
        return 1


def _hold(hold_id: str, *, manager: Any,
               busy: Callable[[str], bool | None] | None = None,
               stop: threading.Event | None = None,
               tick_s: float = 1.0) -> int:
    """Be the holder of ``hold_id``: ask the broker, say what it answered, keep the lease
    until stopped or idle, release it and stop the server if nobody else uses it. Stopped
    while it still waits, it ends at once and its ask with it."""
    hold = Hold.read(_path(hold_id))
    request = read_json(_request_path(hold_id), {})
    if hold is None or not request:
        return 2
    stop = stop or threading.Event()
    _STOPS[hold_id] = stop
    busy = busy or busy_now
    hold.pid = os.getpid()
    hold.started = procscan.started_at(hold.pid) or time.time()
    hold.status = "queued"
    _write(hold)
    spec = dict(request["spec"])
    ask = Ask(purpose=f"serve:{hold.shape}", models=(str(spec.pop("model")),), pid=hold.pid,
              label=f"poolhouse serve up {Path(hold.model).name}",
              weight=int(request.get("weight") or 0),
              spec={k: v for k, v in spec.items() if k != "port"},
              port=int(request.get("port") or 0), options=request.get("options") or {},
              claim=request.get("claim") or {}, behalf=int(request.get("behalf") or 0))
    try:
        granted = _await_grant(manager, ask, float(request.get("wait_s") or DEFAULT_WAIT_S), stop, tick_s)
    except (BrokerError, OSError, ValueError) as why:
        hold.status, hold.error = "refused", _refused(str(why))
        _write(hold)
        return 1
    if granted is None:
        _drop_records(hold_id)
        return 0
    hold.status, hold.port, hold.base_url = "ready", granted.port, granted.base_url
    hold.lease, hold.since, hold.adopted = granted.lease, time.time(), bool(granted.shared)
    _write(hold)
    idle_s, quiet = float(request.get("idle_s") or 0.0), time.monotonic()
    try:
        while not (_stop_path(hold_id).exists() or stop.wait(tick_s)):
            if _server_gone(manager, granted.port):
                break
            if busy(granted.base_url) is not False:
                quiet = time.monotonic()
            elif idle_s and time.monotonic() - quiet >= idle_s:
                break
    finally:
        _release(manager, granted)
        hold.status = "released"
        _write(hold)
        _drop_records(hold_id)
    return 0


def _drop_records(hold_id: str) -> None:
    """Remove the records of a hold this holder is done with."""
    _path(hold_id).unlink(missing_ok=True)
    _request_path(hold_id).unlink(missing_ok=True)
    _joined_path(hold_id).unlink(missing_ok=True)
    _stop_path(hold_id).unlink(missing_ok=True)
    _STOPS.pop(hold_id, None)


def _await_grant(manager: Any, ask: Ask, wait_s: float, stop: threading.Event, tick_s: float) -> Any:
    """The broker's grant for ``ask``, or None once ``stop`` is set while it still waits. It waits beside the holder, since a call to the broker
    is not interrupted by a signal: the holder then ends, and the broker drops the ask of a process that has ended. A grant that still comes (a
    broker in this process) is let go."""
    answer: Future = Future()

    def waiting() -> None:
        try:
            answer.set_result(manager.broker.lease(ask, timeout=wait_s))
        except _FAILURES as why:
            answer.set_exception(why)

    asking = threading.Thread(target=waiting, daemon=True)
    asking.start()
    while not wait([answer], timeout=tick_s).done:
        if stop.is_set():
            answer.add_done_callback(lambda late: late.exception() is None and _release(manager, late.result()))
            return None
        if not asking.is_alive() and not answer.done():
            raise RuntimeError("the wait for the broker ended with no answer; the holder's log says why")
    return answer.result()


def _server_gone(manager: Any, port: int) -> bool:
    """Whether the server recorded on ``port`` has died, so there is nothing to hold."""
    entry = recorded_servers(manager.state_file).get(port)
    pid = entry.get("pid") if entry else None
    return isinstance(pid, int) and not procscan.alive(pid)


def _refused(why: str) -> str:
    """The broker's words for a refusal, trimmed to what a person needs."""
    return why.replace("\n", " ")


def _release(manager: Any, granted: Any) -> None:
    with contextlib.suppress(BrokerError, OSError):
        manager.broker.release(granted.lease)
        manager.broker.stop(granted.port)


# ------------------------------------------------------------------------------------ down
def down(holds_: list[Hold], *, manager: Any, wait_s: float = 30.0) -> list[tuple[Hold, str, bool]]:
    """Release each hold; for each, what happened to its server in one line, and whether it was left running with nobody
    holding it. A server is said to be stopped only when its process has ended."""
    out = []
    for one in holds_:
        latest = Hold.read(_path(one.id))
        if latest is not None and latest.port:
            one = latest   # it became ready since it was listed
        # read before the release takes them off the record and off the broker's list
        entry = recorded_servers(manager.state_file).get(one.port) or {}
        unstarted = None if one.port else _unstarted(manager, one)
        event = _STOPS.get(one.id)
        if event is not None:
            event.set()
        elif one.pid and one.alive():   # signalled only while its number is still the holder's
            with contextlib.suppress(OSError):
                if unstarted and unstarted[1]:   # a load is not interrupted: the holder releases once its server is up
                    _stop_path(one.id).touch()
                elif is_windows() or unstarted:   # a holder waiting in the queue catches a polite stop and goes on waiting
                    procscan.end([one.pid], grace_s=1.0)
                else:
                    stop_pid(one.pid)
        deadline = time.monotonic() + (0.0 if unstarted and unstarted[1] else wait_s)   # a load is not waited for
        while _path(one.id).exists() and (event is not None or one.alive()) and time.monotonic() < deadline:
            time.sleep(POLL_S)
        if event is None and not one.alive():   # a holder that was ended, or never started, releases nothing and removes no record itself
            for path in (_path(one.id), _request_path(one.id), _joined_path(one.id)):
                path.unlink(missing_ok=True)
            _release_left(manager, one, entry)
        out.append((one, *(unstarted or _ending(manager, one.port, entry))))
    return out


def _release_left(manager: Any, hold: Hold, entry: dict[str, Any]) -> None:
    """Release the lease of an ended holder and stop its server, while the server on record for its port is still the one of ``entry``.
    The broker leaves a server that another lease holds running."""
    now = recorded_servers(manager.state_file).get(hold.port)
    if hold.lease and now and now.get("pid") == entry.get("pid"):
        _release(manager, hold)


def _unstarted(manager: Any, hold: Hold) -> tuple[str, bool]:
    """What releasing a lease with no port yet leaves behind (`down`): nothing while it only queued; once the broker began
    loading a server for it, the load goes on."""
    if not hold.pid:
        return "its holder had not asked for a server yet", False
    try:
        servers = manager.broker.snapshot()["servers"]
        loading = [s["port"] for s in servers if s["loading"] and s["purpose"] == f"serve:{hold.shape}"
                   and any(h["pid"] == hold.pid for h in s["holders"])]
    except (BrokerError, OSError, ValueError, KeyError, AttributeError) as why:
        return f"whether a server is loading for it could not be asked of the broker: {why}", True
    if loading:
        return f"its server is still loading on port {loading[0]} and is not stopped yet; its holder stops it once it is up", True
    return "it was still queued; no server had been started for it", False


def _ending(manager: Any, port: int, entry: dict[str, Any]) -> tuple[str, bool]:
    """What became of the server of the record ``entry`` on ``port`` once its hold was released (`down`)."""
    if users := _users(manager, port):
        return f"still used by {users}; left running", False
    if entry.get("unmanaged"):
        return "poolhouse did not start that server; left running", False
    if not entry.get("pid"):   # nothing names a process to watch, so the port is what is asked
        if port_is_free(port):
            return "no server of it was on record, and nothing is left on its port", False
        return f"something still answers on port {port}, and no record names its process", True
    if (pid := stopping.runs_on(entry)) is None:
        return "server stopped", False
    why = inuse.why_in_use(port, entry, manager.state_file) or "it did not end when its lease was released"
    return f"the server is still running (pid {pid}): {why}", True


def _users(manager: Any, port: int) -> str:
    with contextlib.suppress(BrokerError, OSError, ValueError, KeyError, AttributeError):
        for server in manager.broker.snapshot()["servers"]:
            if server["port"] == port and server["holders"]:
                return ", ".join(f"pid {h['pid']}" + (f" ({h['label']})" if h["label"] else "")
                                 for h in server["holders"])
    return ""
