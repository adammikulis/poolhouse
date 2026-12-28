"""``python -m poolhouse.hub``: what `jobs.detach` re-runs in its own session, and the same
code ``poolhouse models`` runs."""

from poolhouse.hub import main

raise SystemExit(main())
