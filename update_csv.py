#!/usr/bin/env python3
"""Legacy entrypoint wrapper -> delegates to canonical update_market_data.py.

Removes QUICK=1 zero-threshold bypass, fixes schema divergence vs stock_data.csv,
and enforces proper non-zero exit codes with atomic quality-gated writes.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from update_market_data import main as canonical_main


def main() -> int:
    argv = ["--mode", os.getenv("UPDATE_MODE", "full"), "--promote"]
    shard_total = os.getenv("SHARD_TOTAL")
    shard_index = os.getenv("SHARD_INDEX")
    if shard_total and int(shard_total) > 1:
        argv = [
            "--mode", os.getenv("UPDATE_MODE", "full"),
            "--shard-total", shard_total,
            "--shard-index", shard_index or "0",
        ]
    # Note: QUICK=1 no longer bypasses quality/update ratio gates!
    min_ratio = os.getenv("MIN_UPDATED_QUOTE", "0.50")
    argv += ["--min-updated-ratio", min_ratio]
    return canonical_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
