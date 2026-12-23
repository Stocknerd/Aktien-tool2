"""Selective cache invalidation limited strictly to updated tickers."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, List

_SAFE_CACHE_RE = re.compile(r"^(?:cache|COMPARE)_([A-Za-z0-9._-]+?)_(?:\d{8}|\d{10}|S_\d+)\.(?:png|json)$", re.IGNORECASE)


def invalidate_generated_cache_for_tickers(
    generated_dir: str | Path,
    tickers: Iterable[str],
    *,
    dry_run: bool = False,
) -> List[str]:
    """Delete ONLY cache_<TICKER>_* files inside generated_dir for the supplied tickers."""
    gdir = Path(generated_dir)
    if not gdir.exists() or not gdir.is_dir() or gdir.is_symlink():
        return []
    targets = {str(t).strip().upper() for t in tickers if str(t).strip()}
    if not targets:
        return []

    removed: List[str] = []
    for entry in os.scandir(gdir):
        if not entry.is_file(follow_symlinks=False):
            continue
        name = entry.name
        if not name.startswith("cache_"):
            continue
        # Expect cache_<TICKER>_<YYYYMMDD>.png/.json
        parts = name[len("cache_"):].rsplit("_", 1)
        if len(parts) != 2:
            continue
        sym_part = parts[0].upper()
        if sym_part in targets:
            if not dry_run:
                try:
                    os.unlink(entry.path)
                    removed.append(name)
                except OSError:
                    pass
            else:
                removed.append(name)
    return sorted(removed)
