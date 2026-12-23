#!/usr/bin/env python3
"""Legacy local update wrapper -> delegates to canonical update_market_data.py.

NO git pull/push/deploy is executed here; data updates are strictly separated from deployment.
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
    file_input = os.getenv("FILE_INPUT", str(BASE_DIR / "data" / "ticker_resolved.csv"))
    file_output = os.getenv("FILE_OUTPUT", str(BASE_DIR / "stock_data.csv"))
    threads = os.getenv("THREADS", "4")
    min_ratio = os.getenv("MIN_UPDATED_QUOTE", "0.50")
    argv = [
        "--mode", os.getenv("UPDATE_MODE", "full"),
        "--input", file_input,
        "--target", file_output,
        "--threads", threads,
        "--min-updated-ratio", min_ratio,
        "--promote",
    ]
    return canonical_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
