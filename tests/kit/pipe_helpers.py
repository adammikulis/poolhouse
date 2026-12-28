"""One download pipeline for tests, allowed to reach only the loopback site."""

from poolhouse import net
from poolhouse.httpguard import Limits


def make_pipe(tmp_path, **kw):
    policy = net.Policy(allowed=["127.0.0.1"], path=tmp_path / "approvals.jsonl")
    limits = Limits(allow_hosts=frozenset({"127.0.0.1"}), timeout=2.0, deadline_s=8.0)
    return net.Pipeline(policy=policy, limits=limits, **kw)
