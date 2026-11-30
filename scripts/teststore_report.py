"""Read the runner's own job store, the way its records say what a run cost.

`scripts/test` keeps every job in `<scope>/jobs/<id>/` as `spec.json` (the run's arguments) and
`status.json` (its times: `started`, `finished`, `queued_s`, `fixed_s`, and a `summary` saying how
many files ran and how many were served from a stored pass). This sums them for the shape the
overhead note in docs/test-execution.md reads - runs of one test file at `-n 0` or `-n 1` - between
two dates, split into the runs that started pytest and the ones a stored pass served. It changes
nothing and needs no arguments beyond the store, the dates, and the quiet-run wall limit.
"""
from __future__ import annotations

import json
import statistics
import sys
from datetime import date
from pathlib import Path


def records(scope: Path, since: str, until: str) -> list[dict]:
    """Every finished run of ``scope``'s store between the two ISO dates, by the day its record says it started."""
    out: list[dict] = []
    for place in (scope / "jobs").glob("*/"):
        try:
            spec = json.loads((place / "spec.json").read_text(encoding="utf-8"))
            status = json.loads((place / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue    # a half-written record describes no run
        if status.get("state") != "done" or "finished" not in status or "started" not in status:
            continue
        argv = [str(word) for word in spec.get("argv", [])]
        started = status["started"]
        out.append({"id": place.name, "argv": argv, "tier": argv[0] if argv else "",
                    "files": {word for word in argv if word.startswith("tests/")},
                    "exit": status.get("exit"), "wall": status["finished"] - started,
                    "fixed": status.get("fixed_s"), "queued": status.get("queued_s"),
                    "ran": (status.get("summary") or {}).get("ran"),
                    "day": date.fromtimestamp(started).isoformat()})
    return [row for row in out if since <= row["day"] <= until]


def one_file(rows: list[dict], limit: float) -> list[dict]:
    """One test file named, run sequentially, with the store's own phases for it."""
    found = []
    for row in rows:
        at = row["argv"].index("-n") + 1 if "-n" in row["argv"] else 0
        if row["tier"] == "all" and len(row["files"]) == 1 and at and row["argv"][at] in ("0", "1"):
            found.append(row)
    return found


def say(rows: list[dict], label: str, limit: float) -> None:
    if not rows:
        print(f"{label}: no records")
        return
    walls = sorted(row["wall"] for row in rows)
    print(f"{label}: {len(rows)} records ({min(r['day'] for r in rows)} to {max(r['day'] for r in rows)})")
    print(f"  wall median {statistics.median(walls):.1f} s, range {walls[0]:.1f} to {walls[-1]:.1f} s")
    timed = [r for r in rows if r["fixed"] is not None and r["queued"] is not None]
    if timed:
        print(f"  fixed median {statistics.median(r['fixed'] for r in timed):.1f} s; outside pytest median "
              f"{statistics.median(r['wall'] - r['fixed'] for r in timed):.1f} s; queue median "
              f"{statistics.median(r['queued'] for r in timed):.1f} s")
    quiet = [r for r in timed if r["wall"] <= limit]
    if quiet:
        print(f"  the {len(quiet)} quiet records ({limit:g} s of wall or less): wall median "
              f"{statistics.median(r['wall'] for r in quiet):.1f} s, fixed median "
              f"{statistics.median(r['fixed'] for r in quiet):.1f} s, outside pytest median "
              f"{statistics.median(r['wall'] - r['fixed'] for r in quiet):.1f} s, queue median "
              f"{statistics.median(r['queued'] for r in quiet):.1f} s")
    served = [r for r in rows if not r["ran"]]
    if served:
        print(f"  {len(served)} served from stored passes, no pytest started: wall median "
              f"{statistics.median(r['wall'] for r in served):.1f} s, range "
              f"{min(r['wall'] for r in served):.1f} to {max(r['wall'] for r in served):.1f} s")


def main() -> int:
    scope, since, until, limit = Path(sys.argv[1]), sys.argv[2], sys.argv[3], float(sys.argv[4])
    found = records(scope, since, until)
    said = one_file(found, limit)
    say([r for r in said if not r["ran"]], "one-file runs served from a stored pass", limit)
    say([r for r in said if r["ran"] and r["exit"] == 0], "one-file passed runs that started pytest", limit)
    say([r for r in found if r["tier"] == "all" and len(r["files"]) > 1 and not r["ran"]],
        "many-file runs served from stored passes", limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
