"""Steps about running tests on another device of the pool: the default, a device that asks first, a run on Linux, and what a device nobody can dial does."""

from __future__ import annotations

from pool_check.device import Device, LocalDevice
from pool_check.report import Skip
from pool_check.world import World, eventually


def send(sender: Device, target: Device, *files: str):
    """`scripts/test --on` as the sender's person would run it (its own tiny tree), against ``target``'s fingerprint."""
    repo = str(sender.root_of_checkout())
    return sender.run(sender.script("send_tests.py", "--repo", repo, "--on", target.fingerprint, "--expect", target.system_name, *files), env=sender.session_env(), timeout=300, check=False)


def name_interpreter(receiver: Device) -> None:
    """The person at ``receiver`` names the Python 3.13 and the checkout that run its shards: the only thing a pool member needs when the node was not started with them."""
    done = receiver.run([*receiver.interpreter(), "-m", "poolhouse.testfarm.consent", "on", "--python", receiver.test_python(), "--repo", str(receiver.root_of_checkout())],
                        env=receiver.session_env(), check=False)
    assert done.returncode == 0, f"{receiver.name}: consent on failed:\n{done.stdout}\n{done.stderr}"


def ask_first(receiver: Device) -> None:
    """The person at ``receiver`` makes it take tests only from the devices they name, one by one."""
    done = receiver.run([*receiver.interpreter(), "-m", "poolhouse.testfarm.consent", "gated"], env=receiver.session_env(), check=False)
    assert done.returncode == 0, f"{receiver.name}: consent gated failed:\n{done.stdout}\n{done.stderr}"


def a_tiny_test_file_runs_on_a_linux_device(world: World) -> None:
    """Tests run on a device of the pool with nothing turned on (a test file that asserts it is Linux passes there); a device that asks first refuses one nobody named."""
    world.fresh()
    world.pool_of(world.devices)
    sender, receiver = world.first, world.others[0]
    receiver.prepare_checkout()
    name_interpreter(receiver)
    after = eventually(lambda: (lambda r: r if r.returncode == 0 else None)(send(sender, receiver)), 120, f"the tiny test file to pass on {receiver.name}")
    out = after.stdout + after.stderr
    assert "2 passed" in out and "ran on " in out, f"the run did not say it ran on the device:\n{out[-1500:]}"
    stranger = world.others[1] if world.count > 2 else None
    if stranger is not None:
        ask_first(receiver)
        refused = send(stranger, receiver)
        assert refused.returncode != 0, f"{stranger.name}, which {receiver.name} never named, ran tests there:\n{refused.stdout}"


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
