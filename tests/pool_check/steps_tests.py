"""Steps about running tests on another device of the pool: the default, a device that asks first, a run on Linux, and what a device nobody can dial does."""

from __future__ import annotations

from pool_check.device import Device, LocalDevice
from pool_check.report import Skip
from pool_check.world import World, eventually


def send(sender: Device, target: Device, *files: str):
    """`poolhouse test --on` as the sender's person would run it (its own tiny tree), against ``target``'s fingerprint. The target is given an
    environment for received tests first (`runner_env`): without one it says it is preparing and installs the whole ``test`` extra."""
    target.run(target.script("runner_env.py"))
    repo = str(sender.root_of_checkout())
    return sender.run(sender.script("send_tests.py", "--repo", repo, "--on", target.fingerprint, "--expect", target.system_name, *files), env=sender.session_env(), timeout=300, check=False)


def turn_off(receiver: Device) -> None:
    """The person at ``receiver`` opts it out of taking and sending tests."""
    done = receiver.run([*receiver.interpreter(), "-m", "poolhouse.testfarm.consent", "off"], env=receiver.session_env(), check=False)
    assert done.returncode == 0, f"{receiver.name}: consent off failed:\n{done.stdout}\n{done.stderr}"


def a_tiny_test_file_runs_on_a_linux_device(world: World) -> None:
    """Tests run on a device of the pool with nothing turned on, in both directions (a test file that asserts which system it is on passes there); a device turned off refuses them."""
    world.fresh()
    world.pool_of(world.devices)
    sender, receiver = world.first, world.others[0]
    sender.prepare_checkout()
    receiver.prepare_checkout()
    for asker, host in ((sender, receiver), (receiver, sender)):
        after = eventually(lambda asker=asker, host=host: (lambda r: r if r.returncode == 0 else None)(send(asker, host)), 120, f"the tiny test file to pass on {host.name}")
        out = after.stdout + after.stderr
        assert "2 passed" in out and "ran on " in out, f"the run on {host.name} did not say it ran on the device:\n{out[-1500:]}"
    turn_off(receiver)
    refused = send(sender, receiver)
    assert refused.returncode != 0, f"{sender.name} ran tests on {receiver.name} after it was turned off:\n{refused.stdout}"


def a_member_nobody_can_dial_is_named_with_the_fix(world: World) -> None:
    """Asking for tests on a member the sender has no way to dial ends with the reason and what to do, not a hang or a bare error."""
    if world.count < 3:
        raise Skip("needs a member the sender never dialed (three devices)")
    world.fresh()
    world.pool_of(world.devices)
    sender, far = world.first, world.others[-1]
    assert isinstance(sender, LocalDevice)
    got = send(sender, far)
    text = got.stdout + got.stderr
    assert got.returncode != 0
    assert "address" in text or "reach" in text, f"the failure does not say the member cannot be reached:\n{text[-1500:]}"
