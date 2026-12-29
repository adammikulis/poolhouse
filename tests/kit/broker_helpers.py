"""Plain functions that more than one serve test file defined identically."""
from poolhouse.sentinel import permit
from poolhouse.serve.broker import Ask


def ask(model: str, pid: int, purpose: str = "chat") -> Ask:
    return Ask(purpose=purpose, models=(model,), pid=pid, label=f"pid {pid}",
               spec={"context": 512})


def release_permit(record):
    return permit.mint("release", record.id, env={})
