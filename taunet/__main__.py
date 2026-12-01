#!/usr/bin/env python3
"""Runnable entrypoint: `./taunet <command>` or `python taunet/cli.py <command>`."""
from taunet.cli import main

if __name__ == "__main__":
    raise SystemExit(main())