#!/bin/sh
# Build .ff/head-probe.rs: HEAD's registry.rs plus the fix's production part, with `prune_gone` counting the
# places it was asked about, and one test that reads the count. A node without the fix never calls prune_gone,
# so the count stays zero and the test fails.
set -e
cd "$(git rev-parse --show-toplevel)"
python3 .ff/make.py
