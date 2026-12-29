"""Plain functions that more than one sentinel test file defined identically."""
from poolhouse.sentinel import permit


def release_permit(record):
    return permit.mint("release", record.id, env={})