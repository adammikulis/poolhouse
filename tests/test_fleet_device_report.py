"""What a machine says about its hardware and how busy it is: the stdlib report, a richer probe merged over it, and psutil or none."""

from __future__ import annotations

import sys

import pytest

from poolhouse.fleet.device import device_report, resolve_report, stdlib_device_report
from poolhouse.fleet.jobs import DaemonError


# -- the device report seam ----------------------------------------------
def test_the_stdlib_report_says_nothing_about_accelerators(tmp_path):
    """A device-tier package cannot import a framework to ask. Guessing is worse than
    silence: placement reads "no GPU" as "not a training box", so an unverified negative
    would park every run on the wrong machine."""
    out = stdlib_device_report()

    assert out["cpus"] >= 1
    assert out["arch"]
    assert out["backends"] == []
    assert "cuda" not in out
    assert "gpu" not in out


def test_a_richer_probe_is_merged_over_the_stdlib_facts():
    merged = device_report(lambda: {"cuda": True, "gpu": "RTX 3090 Ti"})

    assert merged["gpu"] == "RTX 3090 Ti"
    assert merged["cpus"] >= 1, "the stdlib facts must survive the merge"


def test_a_probe_that_raises_costs_detail_not_the_daemon():
    def boom() -> dict:
        raise RuntimeError("no driver")

    out = device_report(boom)

    assert out["cpus"] >= 1


def _fake_metal_smi(monkeypatch, gpu_power):
    import types

    from poolhouse.fleet import accelerator

    fake = types.ModuleType("metal_smi")
    fake.gpu_power = gpu_power
    monkeypatch.setitem(sys.modules, "metal_smi", fake)
    monkeypatch.setattr(accelerator, "_last_power", {"at": 0.0, "reading": {}})
    return accelerator


def test_the_gpu_power_sample_is_kept_rather_than_taken_per_caller(monkeypatch):
    """`metal_smi.gpu_power` blocks for over a second, and a beacon reply, /health and
    /props all ask for it."""
    taken: list[int] = []

    def sample() -> dict:
        taken.append(1)
        return {"gpu_power_w": len(taken)}

    accelerator = _fake_metal_smi(monkeypatch, sample)

    assert accelerator.gpu_power()["gpu_power_w"] == 1
    assert accelerator.gpu_power()["gpu_power_w"] == 1
    assert len(taken) == 1
    assert accelerator.gpu_power(max_age_s=0.0)["gpu_power_w"] == 2

    fake = sys.modules["metal_smi"]
    fake.temperatures = lambda: {}
    fake.system_gpu_stats = lambda: {}
    accelerator.apple_telemetry()
    accelerator.apple_telemetry()
    assert len(taken) == 2, "the report must read the kept sample, not take its own"


def test_a_kept_power_sample_cannot_be_edited_by_its_caller(monkeypatch):
    accelerator = _fake_metal_smi(monkeypatch, lambda: {"gpu_power_w": 12.0})

    accelerator.gpu_power()["gpu_power_w"] = 999.0

    assert accelerator.gpu_power()["gpu_power_w"] == 12.0


def test_a_report_spec_resolves_to_its_callable():
    fn = resolve_report("poolhouse.fleet.device:stdlib_device_report")
    assert fn is stdlib_device_report


@pytest.mark.parametrize("spec, why", [
    ("no_colon_here", "expected"),
    ("poolhouse.fleet.device:nope", "cannot load"),
    ("poolhouse.nonexistent:report", "cannot load"),
])
def test_a_bad_report_spec_says_what_is_wrong(spec, why):
    """A typo in a systemd unit must fail at boot with the reason, not silently leave a
    GPU box advertising itself as a bare CPU."""
    with pytest.raises(DaemonError, match=why):
        resolve_report(spec)


def test_the_package_registers_a_probe_that_can_see_the_card():
    """Without this probe the daemon reports only what the standard library sees,
    and the first-run wizard tells every machine it has no GPU."""
    from poolhouse.fleet import accelerator
    from poolhouse.fleet.device import registered_reports

    assert registered_reports()[0] is accelerator.report
    assert "accelerator" in resolve_report("poolhouse.fleet.accelerator:report")()


class TestWhatAMachineIsDoing:
    """The card showed what a machine is, never what it was doing."""

    def test_the_report_carries_memory_in_use_and_how_busy_it_is(self):
        from poolhouse.fleet.device import stdlib_device_report

        got = stdlib_device_report()
        assert got["ram_gb"] > 0
        assert "ram_used_gb" in got, got
        assert 0 <= got["ram_used_gb"] <= got["ram_gb"]
        assert "cpu_pct" in got, got
        assert 0 <= got["cpu_pct"] <= 100

    def test_the_first_reading_does_not_come_from_psutil(self, monkeypatch):
        """psutil's first cpu_percent has nothing to compare against and answers
        0.0, which would report a working machine as asleep."""
        import sys

        import poolhouse.fleet.device as mod

        psutil = sys.modules.get("psutil")
        if psutil is None:
            import psutil
        monkeypatch.setattr(psutil, "cpu_percent", lambda **k: 0.0)
        monkeypatch.setattr(mod.os, "getloadavg", lambda: (8.0, 8.0, 8.0))
        monkeypatch.setattr(mod.os, "cpu_count", lambda: 16)

        was, mod._cpu_primed = mod._cpu_primed, False
        try:
            first = mod._cpu_busy_pct()
            second = mod._cpu_busy_pct()
        finally:
            mod._cpu_primed = was

        assert first == 50.0, f"the first reading was psutil's 0.0, not the load ({first})"
        assert second == 0.0, "after priming it should be psutil's own number"

    def test_it_still_answers_without_psutil(self, monkeypatch):
        """poolhouse pool does not ask for psutil; it is a bonus."""
        import builtins

        import poolhouse.fleet.device as mod

        real = builtins.__import__

        def no_psutil(name, *a, **k):
            if name == "psutil":
                raise ImportError("not installed")
            return real(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", no_psutil)
        got = mod.stdlib_device_report()
        assert got["ram_gb"] > 0
        assert got.get("cpu_pct") is not None
        assert got.get("ram_used_gb") is not None

    def test_windows_gets_its_memory_from_the_system_call(self, monkeypatch):
        """os.sysconf does not exist there, so a Windows machine reported no memory
        at all -- not just no usage, no total either."""
        import poolhouse.fleet.device as mod
        from poolhouse.hub import memory

        def no_sysconf(*a, **k):
            raise AttributeError("no sysconf on this platform")

        import builtins

        real = builtins.__import__

        def no_psutil(name, *a, **k):
            if name == "psutil":
                raise ImportError("not installed")
            return real(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", no_psutil)
        monkeypatch.setattr(memory.os, "sysconf", no_sysconf)
        monkeypatch.setattr(memory, "_windows_memory",
                            lambda: (16 * 2**30, int(9.5 * 2**30)))

        assert memory.total_memory() == 16 * 2**30
        assert mod._ram_used_gb(16.0) == 6.5

    def test_the_windows_call_is_not_made_on_anything_else(self):
        import sys

        from poolhouse.hub import memory

        if sys.platform != "win32":
            assert memory._windows_memory() is None

    def test_memory_in_use_is_never_more_than_there_is(self):
        from poolhouse.fleet.device import stdlib_device_report

        got = stdlib_device_report()
        assert got["ram_used_gb"] <= got["ram_gb"]
