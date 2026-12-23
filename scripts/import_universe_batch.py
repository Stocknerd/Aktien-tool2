#!/usr/bin/env python3
"""Idempotent, generic batch universe importer for ticker_resolved.csv / stock_data.csv.

Strictly neutral (no 100X scores, ranks, HOLD tags, or private references).
Supports --dry-run, deduplication by valid_yahoo_ticker, atomic writes, and manifest export.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

import pandas as pd

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.data_pipeline.runner import _atomic_write_csv, _atomic_write_text, _read_market_csv
from src.data_pipeline.schema import CANONICAL_COLUMNS, ensure_canonical_columns


def import_batch(
    *,
    batch_csv: Path,
    ticker_resolved_csv: Path,
    stock_data_csv: Path | None = None,
    manifest_out: Path | None = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    """Upsert verified ordinary equities into ticker_resolved.csv (and stub rows in stock_data.csv)."""
    batch_df = _read_market_csv(batch_csv)
    required = {"Symbol", "valid_yahoo_ticker", "resolved_name"}
    missing = required - set(batch_df.columns)
    if missing:
        raise ValueError(f"Batch CSV missing required columns: {sorted(missing)}")

    tr_df = _read_market_csv(ticker_resolved_csv)
    existing_yahoo = set(tr_df["valid_yahoo_ticker"].dropna().astype(str).str.strip().str.upper())

    added: List[Dict[str, object]] = []
    skipped: List[Dict[str, object]] = []
    rejected: List[Dict[str, object]] = []
    seen_in_batch: set[str] = set()

    new_tr_rows: List[Dict[str, object]] = []
    for _, row in batch_df.iterrows():
        yt = str(row.get("valid_yahoo_ticker") or "").strip()
        sym = str(row.get("Symbol") or "").strip()
        name = str(row.get("resolved_name") or "").strip()
        if not yt or yt.lower() in {"nan", "none"} or not sym:
            rejected.append({"symbol": sym, "valid_yahoo_ticker": yt, "reason": "missing_ticker_or_symbol"})
            continue
        yt_u = yt.upper()
        if yt_u in existing_yahoo or yt_u in seen_in_batch:
            skipped.append({"symbol": sym, "valid_yahoo_ticker": yt, "reason": "already_exists"})
            continue
        seen_in_batch.add(yt_u)
        src_idx = str(row.get("SourceIndex") or "GLOBAL_EXTENDED").strip()
        # Reject any accidental private label leakage into public SourceIndex
        if any(tok in src_idx.upper() for tok in ("100X", "HOLD", "SCORE", "RANK", "WATCHLIST_PRIVATE")):
            src_idx = "GLOBAL_EXTENDED"
        entry = {
            "Symbol": sym,
            "Security": str(row.get("Security") or name).strip(),
            "GICS Sector": row.get("GICS Sector") if pd.notna(row.get("GICS Sector")) else "",
            "valid_yahoo_ticker": yt,
            "resolved_name": name,
            "resolved_exchange": str(row.get("resolved_exchange") or "").strip(),
            "resolved_score": row.get("resolved_score") if pd.notna(row.get("resolved_score")) else "",
            "SourceIndex": src_idx,
            "Sektor": str(row.get("Sektor") or "").strip(),
        }
        new_tr_rows.append(entry)
        added.append({"symbol": sym, "valid_yahoo_ticker": yt, "resolved_name": name, "source_index": src_idx})

    if not dry_run and new_tr_rows:
        updated_tr = pd.concat([tr_df, pd.DataFrame(new_tr_rows)], ignore_index=True)
        updated_tr = updated_tr.drop_duplicates("valid_yahoo_ticker", keep="first")
        _atomic_write_csv(ticker_resolved_csv, updated_tr)

        if stock_data_csv is not None and stock_data_csv.exists():
            sd_df = ensure_canonical_columns(_read_market_csv(stock_data_csv))
            sd_existing = set(sd_df["valid_yahoo_ticker"].dropna().astype(str).str.strip().str.upper())
            stubs = []
            for r in new_tr_rows:
                if r["valid_yahoo_ticker"].upper() in sd_existing:
                    continue
                stub = {c: None for c in CANONICAL_COLUMNS}
                stub.update({
                    "Symbol": r["Symbol"],
                    "Security": r["Security"],
                    "GICS Sector": r["GICS Sector"],
                    "valid_yahoo_ticker": r["valid_yahoo_ticker"],
                    "resolved_name": r["resolved_name"],
                    "resolved_exchange": r["resolved_exchange"],
                    "resolved_score": r["resolved_score"],
                    "SourceIndex": r["SourceIndex"],
                    "Sektor": r["Sektor"],
                    "Datenquelle": "Pending Backfill",
                })
                stubs.append(stub)
            if stubs:
                sd_new = pd.concat([sd_df, pd.DataFrame(stubs)], ignore_index=True)
                sd_new = sd_new.drop_duplicates("valid_yahoo_ticker", keep="first")
                _atomic_write_csv(stock_data_csv, sd_new)

    manifest = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "batch_csv": str(batch_csv.name),
        "dry_run": dry_run,
        "requested": len(batch_df),
        "added_count": len(added),
        "skipped_count": len(skipped),
        "rejected_count": len(rejected),
        "added": added,
        "skipped": skipped,
        "rejected": rejected,
    }
    if manifest_out is not None:
        _atomic_write_text(manifest_out, json.dumps(manifest, indent=2, ensure_ascii=False))
    return manifest


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--batch-csv", type=Path, required=True)
    p.add_argument("--ticker-resolved", type=Path, default=BASE_DIR / "data" / "ticker_resolved.csv")
    p.add_argument("--stock-data", type=Path, default=BASE_DIR / "stock_data.csv")
    p.add_argument("--manifest-out", type=Path, default=None)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    m = import_batch(
        batch_csv=args.batch_csv,
        ticker_resolved_csv=args.ticker_resolved,
        stock_data_csv=args.stock_data,
        manifest_out=args.manifest_out,
        dry_run=args.dry_run,
    )
    print(json.dumps({k: m[k] for k in ("dry_run", "requested", "added_count", "skipped_count", "rejected_count")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
