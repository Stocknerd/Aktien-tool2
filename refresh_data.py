#!/usr/bin/env python3
"""Legacy refresh wrapper -> delegates directly to canonical update_market_data.py."""

from __future__ import annotations

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from update_market_data import main as canonical_main


def run_refresh() -> int:
    return canonical_main(["--mode", "full", "--promote", "--min-updated-ratio", "0.50"])


if __name__ == "__main__":
    raise SystemExit(run_refresh())
