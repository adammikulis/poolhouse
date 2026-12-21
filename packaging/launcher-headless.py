"""Entry point for the frozen device daemon and Python subprocess commands."""

import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from poolhouse.fleet.frozen_dispatch import main
    from poolhouse.node_launch import start_carried
    sys.exit(main(start_node=start_carried))
