"""``ph.pool``: the pool of devices this device belongs to; who is in it, how it is joined, and what it can compute.

A pool is the set of devices that trust one another. Every device starts as a pool of one that no person founded (`found` makes the
pool, governed by the person's key). Another device JOINS it only when its person asks: with the short code `add_device` makes, or, for an
`open` pool on its own network, by choosing it from the pools it hears (`status().nearby`). A device serves a board to a member only when it
shares that board with it (`share`). A member is removed with `remove`. See docs/api.md.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import psutil

from poolhouse import (
    caller,
    errors,
    hub,
    node_health,
    node_join,
    node_launch,
    node_pool,
    pool_tailscale,
)
from poolhouse.api import _node
from poolhouse.board import computer_key, founding, person_key
from poolhouse.board.client import Client, NodeError
from poolhouse.fleet.onboard.lan import primary_ip
from poolhouse.fleet.onboard.signing import KeyStoreError
from poolhouse.log import warn

__all__ = [
    "Capacity",
    "Founding",
    "Member",
    "Nearby",
    "Pool",
    "Refusal",
    "add_device",
    "capacity",
    "claim_owner",
    "found",
    "join",
    "leave",
    "listen",
    "members",
    "policy",
    "remove",
    "renew",
    "share",
    "status",
    "trust",
]
Refusal = founding.Refusal
"""A call that could not go on: ``str`` is one sentence to pass on; ``needs`` (`approval`, `device`, `time`, `none`), ``where`` (what is missing,
and where) and ``then`` (`wait`, `retry`, `ask-owner`, `stop`) say what happens next. A subclass of `ph.Denied`."""
DEFAULT_PORT = 7447
NOT_AN_ADDRESS = "That is not a device's address: type what the other device shows, like 192.0.2.20 or 192.0.2.20:7447."
SCOPED_ADDRESS = "An address with a % in it works only on the computer that shows it: type another address the other device shows."


@dataclass(frozen=True, slots=True)
class Member:
    """One device of the pool, as this device's node knows it."""

    name: str
    fingerprint: str
    """The device's identity: SHA-256 of its public key, 64 hex digits."""
    active: bool
    """False for a device that was removed."""
    this_device: bool
    connected: bool
    address: str
    last_seen_ms: int
    last_sync_ms: int
    """When the boards of the two devices last agreed (milliseconds since the epoch); 0 when never."""
    last_error: str = ""
    reach: str = "unknown"
    """How this device reaches it: ``direct`` (it dialed the member and it answered), ``channel`` (the member dials this device
    and requests go down its open connection), ``none`` (no address answers and no connection is open), ``self``; ``unknown``
    when the node is older than the field."""
    reach_hint: str = ""
    """The exact fix when ``reach`` is not ``direct``; empty otherwise."""
    shared: bool = True
    """Whether this device shares any board with it: the device board with a member that joined with a code, nothing with one that joined
    without a code until `share`."""
    joined_by: str = ""
    """How it came into the pool: ``found``, ``join-code``, ``open`` (without a code) and so on."""
    words: str = ""
    """The device's fingerprint words, to compare with what its screen shows: its name is whatever it chose."""
    role: str = ""
    """What it is in this pool: ``owner`` (one of the owner's devices) or ``guest`` (model calls only unless the owner gives more)."""
    trusted: bool = False
    """Whether the person marked it as their own (`trust`): its jobs and grants count here, and a phone so marked may approve."""


@dataclass(frozen=True, slots=True)
class Nearby:
    """A pool this device hears on its network while it is in none, as the device that answers for it: what a person chooses from."""

    words: str
    """The fingerprint words of the answering device, which its own screen shows."""
    fingerprint: str
    pool: str
    host: str
    port: int


@dataclass(frozen=True, slots=True)
class Pool:
    """The pool of this device: its id, its project, how devices join it and who is in it."""

    id: str
    project: str
    policy: str
    fingerprint: str
    listening: str
    """The address this device's node listens on for other devices; empty while its network is off (a pool of one)."""
    joining_open: bool
    """True while a code made by `add_device` can still be used."""
    members: tuple[Member, ...] = field(default_factory=tuple)
    governance: str = "unfounded"
    """``unfounded`` (a pool of one that no person founded: it admits nobody) or ``governed`` (a pool its admins' signed acts run)."""
    name: str = ""
    """The founded pool's name; empty while unfounded."""
    missing: str = ""
    """One sentence for the person on what this pool still needs from them (a pool, a strong key, a signature); empty when nothing."""
    words: str = ""
    """This device's fingerprint words, to compare with what a device that wants to join shows."""
    nearby: tuple[Nearby, ...] = ()
    """The pools heard on the network while this device is in none; joining one is `join` with its fingerprint."""
    owner_claim: str = ""
    """``anchored`` or ``unanchored`` while the pool an agent founded awaits its person's claim (`claim_owner`); empty when nothing is awaited."""
    tailnet: str = ""
    """This device's Tailscale address while it is on the pool's tailnet."""
    tailnet_error: str = ""
    """Why it is not, when joining the tailnet failed."""
    tailnet_setup: bool = False
    """True where the founder's Tailscale client is stored (`set_up_tailscale`)."""
    set_aside: str = ""
    """What to tell the person while this device is in no pool because this version could not read the one it had; empty otherwise."""


@dataclass(frozen=True, slots=True)
class Founding:
    """What `found` did."""

    pool: Pool
    already: bool
    """True when this device was in a founded pool already and nothing changed."""
    say: str
    """One sentence to tell the person."""


@dataclass(frozen=True, slots=True)
class Capacity:
    """What this device can give the pool: cores and slots, memory, accelerators, and what is leased now."""

    device: str
    cpu_cores: int
    cpu_slots: int
    cpu_slots_leased: int
    memory_bytes: int
    memory_available_bytes: int
    accelerators: tuple[str, ...]
    accelerator_memory_bytes: int
    unified_memory: bool
    leases_held: int
    leases_queued: int


def _member(raw: dict) -> Member:
    name = raw.get("name") or str(raw["fingerprint"])[:12]
    return Member(str(name), str(raw["fingerprint"]), raw.get("status") == "active", bool(raw.get("self")),
                  bool(raw.get("connected")), str(raw.get("addr") or ""), int(raw.get("last_seen_ms") or 0),
                  int(raw.get("last_sync_ms") or 0), str(raw.get("last_error") or ""), str(raw.get("reach") or "unknown"),
                  str(raw.get("reach_hint") or ""), bool(raw.get("shared", True)), str(raw.get("by") or ""), _words(str(raw["fingerprint"])),
                  str(raw.get("role") or ""), bool(raw.get("trusted")))


def _missing(gov: dict) -> str:
    """What a pool still needs from its person, as one sentence."""
    if gov.get("mode") != "governed":
        return str(gov.get("say") or "This device is in no pool yet; ask me to make one or to join one.")
    if gov.get("dispute"):
        return str(gov["dispute"]["say"])
    if gov.get("waiting_for_signers"):
        return "A change to this pool is waiting for more approvals from the keys that govern it."
    return ""


def status() -> Pool:
    """The pool this device belongs to, with every member (removed ones too) and what governs it; starts this device's node if needed."""
    raw = _node.call("pool_status")
    gov = node_pool.governance(raw.get("governance"))
    return Pool(str(raw["pool"]), str(raw.get("project") or ""), str(raw["policy"]), str(raw["fingerprint"]),
                str(raw.get("listen") or ""), bool(raw.get("join_code_open")),
                tuple(_member(m) for m in raw.get("members", [])), "governed" if gov.get("mode") == "governed" else "unfounded",
                str(gov.get("name") or ""), _missing(gov), _words(str(raw["fingerprint"])),
                tuple(Nearby(str(n["words"]), str(n["fingerprint"]), str(n["pool"]), str(n["host"]), int(n["port"])) for n in raw.get("nearby", [])), str(gov.get("owner_claim") or ""), str(raw.get("tailnet") or ""), str(raw.get("tailnet_error") or ""),
                pool_tailscale.configured(), str(raw.get("set_aside") or ""))


def _words(fingerprint: str) -> str:
    """The first twenty-four characters of a fingerprint in groups of four, as the node writes them (`cert::words`)."""
    return " ".join(fingerprint[i:i + 4] for i in range(0, 24, 4))


def members(*, include_removed: bool = False) -> list[Member]:
    """The devices of the pool, this one included; the removed ones only with ``include_removed``."""
    return [m for m in status().members if m.active or include_removed]


def policy() -> str:
    """How devices join this pool: ``open`` (without a code, from the same network, when their person chooses it) or ``secure`` (with a code)."""
    return status().policy


def listen(*, agreed: bool = False) -> Pool:
    """Turn this device's network on so other devices can join: the node listens on TCP 7447 and
    sends a signed beacon on UDP 7448 on the local network. How devices join is the policy of the pool a person founded.

    This changes what the machine exposes, so it is explicit: pass ``agreed=True`` to say so. Nothing is asked.
    Without it, `Error`.
    """
    if not agreed:
        raise errors.Error("turning the network on changes what this machine exposes: pass agreed=True to do it")
    node_join.join(node_health.default_state())
    return status()


def add_device(ttl_s: int = 300, role: str = "guest") -> dict[str, object]:
    """Make a short-lived code for another device to join this pool with (policy ``secure``).

    Returns what the node answers (the ``code``, how long it is valid, its ``port`` and ``fingerprint``) with ``addresses``, what the other
    device types as this one's address (the one on the LAN first; empty while this device's network is off), and the pool's ``policy``. Show
    the code and an address to the person at the other device; they are typed there (or passed to `join`) within ``ttl_s`` seconds. Any
    session of this device opens the window for a guest; ``role`` ``owner`` (the device is one of the person's own, with everything of the
    pool) is the person's own session's. Raises `Refusal` with the node's sentence, for one on a device that cannot let others in.
    """
    params: dict[str, object] = {"ttl_s": ttl_s, "role": role}
    person = _node.person_session()
    session = person or _node.session()
    try:
        params |= founding.ticket_for(session, "add_device", {"ttl_s": ttl_s, "role": role})
    except founding.Refusal as refused:
        if refused.needs != "none":
            raise  # without a ticket the node decides on the call itself
    try:
        made = dict(_node.call("add_device", params, token=session.token))
    except errors.NotRunning:
        raise
    except errors.Error as err:
        raise founding.Refusal(str(err).removeprefix("denied: "), needs="none", then="ask-owner") from None
    here = status()
    return {**made, "addresses": _shown_addresses(here.listening), "policy": here.policy}


def _shown_addresses(listening: str) -> list[str]:
    """What another device types to reach the node listening on ``listening``: for a node on every interface, this computer's address on
    each network that is up, the LAN's first; with the port when it is not the usual one. Empty while the node's network is off."""
    host, _, port = listening.rpartition(":")
    host = host.strip("[]")
    if not host or not port.isdigit():
        return []
    if ipaddress.ip_address(host).is_unspecified:  # every interface, as a node on the LAN listens
        up = {name for name, link in psutil.net_if_stats().items() if link.isup}
        held = [a.address for name, many in psutil.net_if_addrs().items() if name in up for a in many if a.family == socket.AF_INET]
        usable = [h for h in dict.fromkeys(held) if not (ip := ipaddress.ip_address(h)).is_loopback and not ip.is_link_local]
        first = primary_ip()
        hosts = sorted(usable, key=lambda h: h != first)
    else:
        hosts = [host]
    if int(port) == DEFAULT_PORT:
        return hosts
    return [f"[{h}]:{port}" if ":" in h else f"{h}:{port}" for h in hosts]


def _typed_address(text: str, port: int) -> tuple[str, int]:
    """The host and port in what a person typed or pasted: ``host``, ``host:port``, an IPv6 address (in brackets when a port follows), or
    a web address, whose host is taken and whose port, the web page's, is not. Raises `Error` with one sentence for anything else."""
    said, named = text.strip(), ""
    try:
        if "://" in said:
            parts = urlsplit(said)
            said = (parts.hostname or "") if parts.scheme in ("http", "https") else ""
        else:
            said = said.rstrip("/")
            if said.startswith("["):
                said, closed, rest = said[1:].partition("]")
                if not closed or rest[:1] not in ("", ":"):
                    raise ValueError(text)
                named = rest[1:]
            elif said.count(":") == 1:
                said, _, named = said.partition(":")
        if "%" in said:
            raise errors.Error(SCOPED_ADDRESS)
        if ":" in said:
            ipaddress.IPv6Address(said)
        elif not re.fullmatch(r"[A-Za-z0-9._-]{1,45}", said):
            raise ValueError(text)
        if named:
            if not named.isdecimal() or not 0 < int(named) < 65536:
                raise ValueError(text)
            if port not in (DEFAULT_PORT, int(named)):
                raise errors.Error(f"The address names port {int(named)} and port {port} was given too: give one of them.")
            port = int(named)
    except ValueError:
        raise errors.Error(NOT_AN_ADDRESS) from None
    return said, port


def join(host: str, code: str = "", *, port: int = DEFAULT_PORT, fingerprint: str = "") -> dict[str, object]:
    """Join the pool of the device at ``host``; this device becomes a member.

    ``host`` is what the other device shows: an address or name, ``host:port`` (else ``port``), an IPv6 address, or a web address pasted
    from its page. A ``secure`` pool takes the ``code`` its `add_device` made. An ``open`` pool on this device's own network takes no code,
    only the ``fingerprint`` of the device at ``host`` (64 hex digits, from its beacon or its `add_device`). A device already in a pool does
    not change pool. Raises `Refusal`, whose message is one
    sentence for the person, or `Error` for what is not an address.
    """
    if not code and not fingerprint:
        raise errors.Error("give the code the other device showed, or for an open pool the fingerprint of the device that answers")
    host, port = _typed_address(host, port)
    person = _node.person_session()
    session = person or _node.session()
    params = {"host": host, "port": port, **({"passphrase": code} if code else {"fingerprint": fingerprint})}
    try:
        params |= founding.ticket_for(session, "join_pool", dict(params))
    except founding.Refusal as refused:
        if refused.needs != "none":
            raise
    try:
        joined = dict(session.client.call("join_pool", "", session.token, **params))
    except NodeError as err:
        raise founding.Refusal(str(err), needs="none", then="ask-owner") from None
    if joined.get("tailnet"):
        try:  # the node takes the key up as soon as the library is there
            pool_tailscale.ensure_library(node_health.default_state())
        except errors.Error as err:
            joined["tailnet_error"] = str(err)
    return joined


def set_up_tailscale(client_id: str, secret: str) -> dict[str, object]:
    """The founder's one-time Tailscale setup, the person's alone: keep the OAuth client and put this device on the tailnet. Returns
    its tailnet ``address``."""
    person = None if caller.marked() else _node.person_session()
    if person is None:
        raise founding.Refusal("Tailscale is set up by the person, in Poolhouse's own window.", needs="device", then="stop")
    here = status()
    if here.governance != "governed":
        raise errors.Error("Make a pool on this device first.")
    if not any(member.this_device and member.joined_by == "found" for member in here.members):
        raise errors.Error("Set Tailscale up on the device that founded this pool.")
    pool_tailscale.ensure_library(node_health.default_state())
    port = _pool_port(_node.call("pool_status"))
    pool_tailscale.save(client_id, secret, port=port)
    return dict(_node.call("tail_join", {"key": pool_tailscale.mint(port)}, token=person.token))


def keep_tailscale() -> None:
    """The daemon's keeper of `tend_tailscale`: run it every two seconds while the daemon runs."""
    threading.Thread(target=_tend_for_ever, name="tailnet", daemon=True).start()


def _tend_for_ever() -> None:
    removed: set[str] = set()
    said = ""
    while True:
        time.sleep(2)
        try:
            tend_tailscale(removed)
            said = ""
        except (errors.Error, OSError, ValueError) as exc:  # one failed turn must not end the work
            if str(exc) != said:
                said = str(exc)
                warn(f"tailnet: {said}")


def _pool_port(raw: dict) -> int:
    port = str(raw.get("listen") or "").rpartition(":")[2]
    return int(port) if port.isdigit() else DEFAULT_PORT


def tend_tailscale(removed: set[str] | None = None) -> None:
    """The founder's standing Tailscale work, run by its app: give each device it admitted its key, delete the devices of members no
    longer in the pool from the tailnet (``removed`` collects the addresses done), and forget the client on a device out of its pool."""
    if not pool_tailscale.configured() or (person := _node.person_session()) is None:
        return
    raw = _node.call("pool_status")
    me = str(raw.get("fingerprint"))
    if not any(m.get("fingerprint") == me and m.get("status") == "active" and m.get("by") == "found" for m in raw.get("members", [])):
        pool_tailscale.forget()
        return
    for device in raw.get("tailnet_wanted", []):
        try:
            give = {"key": pool_tailscale.mint(_pool_port(raw))}
        except errors.Error as err:
            give = {"error": str(err)}
        _node.call("tail_give", {"fingerprint": device, **give}, token=person.token)
    gone = set(raw.get("tailnet_gone", [])) - (removed or set())
    pool_tailscale.remove_devices(gone)
    if removed is not None:
        removed |= gone


def found(name: str | None = None, policy: str = "secure", *, admin: founding.Admin | None = None) -> Founding:
    """Make this device's pool: the one step that turns a pool of one into a pool others can join.

    ``policy`` is ``secure`` (devices join with a code, the default) or ``open`` (a device on this network can join without a code, and is
    shared no board until `share`). Nobody is asked and nothing waits. Called by an agent, its own session founds the pool and this device
    becomes its admission signer: no key is made for a person, and the local person claims ownership later (`claim_owner`). Called by the
    person's own process (a terminal of theirs), this computer makes its own key for the pool and signs the charter with it. ``admin``
    names another key, another computer's, that signs instead. A device that is in a founded pool says so and changes nothing. Raises `Refusal` (an `ph.Denied`) whose message is one
    sentence an agent passes on, with ``needs``, ``where`` and ``then`` for what to do next.
    """
    return _found(name, policy, admin, persons=not caller.marked())


def found_from_window(name: str, policy: str) -> Founding:
    """`found` for the app's page, once it has checked that the request comes from a window signed in with a launch ticket: the person's
    founding whatever the daemon's environment says, since a daemon that an agent's process started carries that agent's markers."""
    return _found(name, policy, None, persons=True)


def _found(name: str | None, policy: str, admin: founding.Admin | None, *, persons: bool) -> Founding:
    state = node_health.default_state()
    node_launch.ensure_node(state)
    person = _node.person_session() if persons else None  # an agent founds as its own session, never with the person's secret
    made = founding.found_here(Client(state), name, policy, admin=admin, person=person)
    return Founding(status(), made.already, made.say())


def remove(device: str) -> Member:
    """Remove a member by name or fingerprint: it can no longer sync boards or take work. Not this device."""
    found = [m for m in members() if device in (m.name, m.fingerprint)]
    if len(found) != 1:
        names = ", ".join(m.name for m in members()) or "none"
        raise errors.Error(f"{'no' if not found else 'two'} member is called {device!r} (members: {names})")
    try:
        founding.govern(Client(node_health.default_state()), "remove", {"fingerprint": found[0].fingerprint})
    except founding.NoComputerKey:
        _node.call("member_remove", {"fingerprint": found[0].fingerprint}, token=_node.session().token)
    return next(m for m in members(include_removed=True) if m.fingerprint == found[0].fingerprint)


def share(device: str, shared: bool = True, *, board: str = "") -> Member:
    """Share this device's boards with the member ``device`` (a name or fingerprint), or with ``shared=False`` stop: every board, or only
    ``board``. This device decides what it serves; a member that joined with a code is shared the device board until told otherwise and a
    project's board once shared, one that joined without a code none. Every board is the person's to choose; one project's board is also a
    main session of that board's (`poolhouse project share`). What was already sent stays with the other device. Raises `Refusal` with the
    node's sentence."""
    this = [m for m in members() if device in (m.name, m.fingerprint) and not m.this_device]
    if len(this) != 1:
        raise errors.Error(f"{'no' if not this else 'two'} other member is called {device!r}")
    params: dict[str, object] = {"device": this[0].fingerprint, "shared": shared, **({"board": board} if board else {})}
    person = _node.person_session()
    session = person or _node.session()
    try:
        params |= founding.ticket_for(session, "board_share", dict(params))
    except founding.Refusal as refused:
        if refused.needs != "none":
            raise  # without a ticket the node decides on the call itself
    try:
        session.client.call("board_share", "", session.token, **params)
    except NodeError as err:
        raise founding.Refusal(str(err).removeprefix("denied: "), needs="none", then="ask-owner") from None
    return next(m for m in members() if m.fingerprint == this[0].fingerprint)


def trust(device: str, trusted: bool = True) -> dict[str, object]:
    """Count the jobs and grants of another device of the pool, by name or certificate fingerprint, or with ``trusted=False`` stop.

    Authority is this device's own until this says otherwise, and only the person's own session changes it: the node refuses any other at
    once and records the change on the board."""
    found = [m for m in members(include_removed=not trusted) if device in (m.name, m.fingerprint) and not m.this_device]
    if len(found) > 1 or (not found and not re.fullmatch(r"[0-9a-f]{64}", device)):
        raise errors.Error(f"{'two' if found else 'no'} other member is called {device!r}")
    return dict(_node.session().call("device_trust", device=found[0].fingerprint if found else device, trusted=trusted))


def renew() -> Member:
    """Give this device another 30 days as the admission signer of a pool a person founded: a change to who governs the pool, so this computer's key
    signs it at once and it takes effect after the pool's wait. Until then a window is still opened with a ticket (`add_device`). The signer of a pool
    an agent founded does not expire, so there is nothing to renew and no key of this computer to sign it: `NoComputerKey`. Raises `Refusal`."""
    this = next(m for m in members() if m.this_device)
    founding.govern(Client(node_health.default_state()), "delegate", {"fingerprint": this.fingerprint})
    return this


def leave() -> dict[str, object]:
    """Leave the pool this device is in: the node forgets it and this device becomes a pool of one. The founder's Tailscale devices of
    the pool are deleted from the tailnet first and its client forgotten; a tailnet that does not answer does not stop the leaving."""
    if pool_tailscale.configured():
        raw = _node.call("pool_status")
        with contextlib.suppress(errors.Error):
            pool_tailscale.remove_devices({str(a) for a in [*raw.get("tailnet_gone", []), *raw.get("tailnet_held", []), raw.get("tailnet")] if a})
        pool_tailscale.forget()
    return dict(_node.call("pool_leave", token=_node.session().token))


def capacity() -> Capacity:
    """What this device gives the pool: cores, memory, accelerators and the lease table's slots, held and queued.

    Only this device is measured here; the capacity of the other members is planned (docs/api.md, "planned").
    """
    node_name = status()
    session = _node.session()
    table = session.call("lease_list")
    cfg = table.get("config", {})
    held = [x for x in table.get("leases", []) if x.get("state") == "held"]
    slots = sum(r.get("count", 0) for x in held for r in x.get("resources", []) if r.get("type") == "cpu_slots")
    memory = hub.machine_memory()
    return Capacity(
        _this_name(node_name), os.cpu_count() or 1, int(cfg.get("cpu_slots", 0)), int(slots), memory.total_ram,
        memory.available_ram, tuple(g.name for g in memory.gpus), memory.vram_total or memory.gpu_limit_bytes,
        memory.unified, len(held), sum(1 for x in table.get("leases", []) if x.get("state") == "queued"))


def _this_name(pool: Pool) -> str:
    return next((m.name for m in pool.members if m.this_device), pool.fingerprint[:12])


def _owner_signature(key, data: bytes) -> str:
    try:
        return key.sign_bytes(data).hex()
    except KeyStoreError as exc:
        raise Refusal(str(exc), needs="device", then="stop") from None


def claim_owner() -> dict:
    """Claim a device-founded pool using the local person's enrolled key."""
    person = _node.person_session()
    if person is None:
        raise Refusal("The local person's session is required to claim this pool.", needs="device", then="stop")
    mode = status().owner_claim
    if mode not in ("anchored", "unanchored"):
        raise Refusal("This device is not awaiting an owner claim.", needs="none", then="stop")
    if mode == "unanchored":
        current = person.client.call("pool_status")
        pool_id, charter = str(current["pool"]), str(current["governance"]["charter_hash"])
        try:
            key = computer_key.PoolKeys(person.client.state, person.client, person.token).owner(pool_id)
        except KeyStoreError as exc:
            raise Refusal(str(exc), needs="device", then="stop") from None
        public = key.public.hex()
        message = f"poolhouse/owner-provision/v1:{pool_id}:{charter}:{public}".encode()
        person.client.call("owner_provision", "", person.token, pool=pool_id, charter=charter, public=public,
                           proof=_owner_signature(key, message), sealed=True)
    else:
        key = person_key.enrolled(person.client, person)
        public = key.public.hex()
    prefix = "owner_enrollment" if mode == "anchored" else "owner_claim"
    params = {"person": "owner", "key_label": "this device's owner key"}
    if mode == "unanchored":
        params["public"] = public
    draft = person.client.call(prefix + "_draft", "", person.token, **params)
    entry = dict(draft["entry"])
    if entry.get("key") != public:
        raise Refusal("The pool requires a different enrolled owner key.", needs="device", then="stop")
    entry["acceptance"] = _owner_signature(key, bytes.fromhex(draft["acceptance_bytes"]))
    prepared = person.client.call(prefix + "_act", "", person.token, entry=entry)
    act = dict(prepared["act"])
    act["signatures"] = [{"kind": "admin", "key": public, "sig": _owner_signature(key, bytes.fromhex(prepared["sign_bytes"]))}]
    return dict(person.client.call("pool_submit" if mode == "anchored" else "owner_claim", "", person.token, act=act))
