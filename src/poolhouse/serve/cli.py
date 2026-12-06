"""``poolhouse-serve`` -- see what is serving, put a model up, take one down.

Every subcommand parses its arguments and prints; the work is in `poolhouse.serve.ops`, and
each command group's own parsing lives beside it: `status_cli`, `lifecycle_cli` (up, down,
escalate, build), `slots_cli`, `profile_cli`, `fit_cli`, `machine_cli` (memory, limits, reclaim),
`broker_cli` (broker, queue), `lease_cli` (leases, history), `strata.proof` (strata-proof).
"""

from __future__ import annotations

from poolhouse.command import Group, flag
from poolhouse.serve import (
    broker_cli,
    decision_launch,
    fit_cli,
    lease_cli,
    lifecycle_cli,
    llamacpp_cli,
    machine_cli,
    plan_cli,
    profile_cli,
    slots_cli,
    status_cli,
    warm_cli,
)
from poolhouse.serve.strata import proof as strata_proof

__all__ = ["COMMANDS", "main"]

COMMANDS = Group(
    "poolhouse-serve",
    "See which model is being served on this machine, put one up, take it down.")
main = COMMANDS.run

COMMANDS.add(
    "status", status_cli.cmd_status,
    help="what is serving, what its draft head is keeping, and what a lease would do",
    options=status_cli.OPTIONS)

COMMANDS.add(
    "up", lifecycle_cli.cmd_up,
    help="serve a model, or adopt the one already serving it",
    options=lifecycle_cli.OPTIONS_UP, allow_abbrev=False)

COMMANDS.add(
    "hold", lifecycle_cli.cmd_hold,
    help="the process `up` starts to hold its lease; not run by hand",
    options=[flag("id", help="the lease id `up` wrote")])

COMMANDS.add(
    "profile", profile_cli.cmd_profile,
    help="the settings a model scored best with for each workload: what to serve "
         "it with, and how to ask it",
    options=profile_cli.OPTIONS)

COMMANDS.add(
    "fit", fit_cli.cmd_fit,
    help="how many people fit at a given context, from measured KV numbers",
    options=fit_cli.OPTIONS)

COMMANDS.add(
    "plan", plan_cli.cmd_plan,
    help="where a model's tensors go on a machine -- card, RAM, disk -- from its GGUF "
         "headers alone",
    options=plan_cli.OPTIONS)

COMMANDS.add(
    "warm", warm_cli.cmd_warm,
    help="record which ranges of a model a run left in the page cache, and read them ahead",
    options=warm_cli.OPTIONS)

COMMANDS.add(
    "strata-proof", strata_proof.cmd_prove,
    help="serve a model with the Strata engine and record its live proof: speed, long-context recall, tool calls, "
         "conversation reuse, thinking, refused pictures, drafting",
    options=strata_proof.OPTIONS)

COMMANDS.add(
    "memory", machine_cli.cmd_memory,
    help="how much a model may use here, and whether that survives a reboot",
    options=machine_cli.OPTIONS_MEMORY)

COMMANDS.add(
    "limits", machine_cli.cmd_limits,
    help="how much of this machine poolhouse may take",
    options=machine_cli.OPTIONS_LIMITS)

COMMANDS.add(
    "reclaim", machine_cli.cmd_reclaim,
    help="stop the servers nobody is using",
    options=machine_cli.OPTIONS_RECLAIM)

COMMANDS.add(
    "down", lifecycle_cli.cmd_down,
    help="free the card: end every lease on the servers named, whoever holds it, and stop them",
    options=lifecycle_cli.OPTIONS_DOWN)

COMMANDS.add(
    "escalate", lifecycle_cli.cmd_escalate,
    help="grow the slots a running server holds, keeping every live conversation",
    options=lifecycle_cli.OPTIONS_ESCALATE)

COMMANDS.add(
    "slots", slots_cli.cmd_slots,
    help="save a running server's slot caches to disk, or restore them; a dump from a "
         "different model, context, slot count or build is refused",
    options=slots_cli.OPTIONS)

COMMANDS.add(
    "build", lifecycle_cli.cmd_build,
    help="build llama-server from llama.cpp's own master (or download the newest "
         "release), and switch to it once it is verified",
    options=lifecycle_cli.OPTIONS_BUILD)

COMMANDS.add(
    "llama-cpp", llamacpp_cli.cmd_llama_cpp,
    help="follow upstream llama.cpp: which llama-server is in use, build a newer one from "
         "source in the sandbox, switch to it only after a smoke test, roll back, pin, prune",
    options=llamacpp_cli.OPTIONS)

COMMANDS.add(
    "broker", broker_cli.cmd_broker,
    help="run the one process on this machine every model server is asked for",
    options=broker_cli.OPTIONS_BROKER)

COMMANDS.add(
    "broker-owned", decision_launch.serve_owned,
    help="the broker started through its owning daemon's private launch pipe")

COMMANDS.add(
    "queue", broker_cli.cmd_queue,
    help="the servers the broker holds, who holds each, and who is waiting",
    options=broker_cli.OPTIONS_QUEUE)

COMMANDS.add(
    "leases", lease_cli.cmd_leases,
    help="every server the broker holds, and for each holder why it was taken, by whom and from where",
    options=lease_cli.OPTIONS_LEASES)

COMMANDS.add(
    "history", lease_cli.cmd_history,
    help="the leases that have ended: model, reason, requester, branch, when and for how long",
    options=lease_cli.OPTIONS_HISTORY)


if __name__ == "__main__":
    raise SystemExit(main())
