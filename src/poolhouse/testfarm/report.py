"""What a run on another device prints: the lines of a local run, with the device and its platform named first."""

from __future__ import annotations

import re

CONTROLS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")


def plain(text: str) -> str:
    """``text`` with every control character, which can move a cursor or end a line, shown as a question mark; a tab stays."""
    return CONTROLS.sub("?", text)


def where(platform: dict, python: str | None = None) -> str:
    """``linux (WSL), python 3.13.5, 16 cpus``: a Linux that is WSL is not the Windows around it.

    A result carries its python in the platform; a node's answer to what it takes holds the python
    beside the platform, and none while shards are off, so that part is then left out.
    """
    system = f"{platform['system']} (WSL)" if platform.get("wsl") else platform["system"]
    version = platform.get("python") or python
    parts = [system, f"python {version}"] if version else [system]
    return ", ".join([*parts, f"{platform['cpus']} cpus"])


def counts(result: dict) -> dict[str, int]:
    """Passed, failed, error and skipped over every file of a result."""
    return {key: sum(c[key] for c in result["files"].values()) for key in ("passed", "failed", "error", "skipped")}


def summary(result: dict) -> str:
    """A pytest-style last line for a remote result."""
    shown = ", ".join(f"{n} {key}" for key, n in counts(result).items() if n) or "no tests ran"
    return f"{shown} in {result['wall_s']:.1f}s"


def show(result: dict, name: str, reused: list[str] | None = None) -> list[str]:
    """The lines a remote run prints, in the shape of a local one."""
    lines = [f"+ ran on {name}: {where(result['platform'])}"]
    lines += [f"reused: {file} passed on {name} with this content" for file in reused or []]
    lines += [f"FAILED {f['nodeid']} - {f['message'].splitlines()[0][:200] if f['message'] else f['state']}"
              for f in result["failures"]]
    if result["exit"] and not result["failures"]:
        lines += result["output_tail"].splitlines()[-20:]
    lines.append(f"{summary(result)} (exit {result['exit']}, {result['cpu_s']:.1f}s cpu, on {name})")
    return [plain(line) for line in lines]


def board_line(device: dict, tier: str, files: int, result: dict, tree: str) -> str:
    """The one line posted to the board for a run: key=value pairs a reader can grep, keyed by device."""
    n = counts(result)
    return plain(f"test-result device={device['name']} fp={device['fingerprint'][:16]} tier={tier} files={files} exit={result['exit']} "
                 f"passed={n['passed']} failed={n['failed'] + n['error']} skipped={n['skipped']} wall_s={result['wall_s']:.0f} "
                 f"platform={result['platform']['system']}{'-wsl' if result['platform'].get('wsl') else ''} tree={tree[:12]}")


def merge(results: list[dict]) -> dict:
    """One result out of the results of a device's shards run one after another: files and failures joined, the worst exit, the times added."""
    first = results[0]
    failures = [f for r in results for f in r["failures"]][:200]
    tests = sorted((t for r in results for t in r["tests"]), key=lambda row: -row[1])[:3000]
    return {**first, "exit": max(r["exit"] for r in results), "files": {k: v for r in results for k, v in r["files"].items()},
            "failures": failures, "tests": tests, "wall_s": sum(r["wall_s"] for r in results), "cpu_s": sum(r["cpu_s"] for r in results),
            "output_tail": results[-1]["output_tail"]}
