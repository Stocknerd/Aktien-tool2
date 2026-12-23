#!/usr/bin/env python3
"""Read-only delta reconciler comparing an external private master list against public stock_data.csv.

Never embeds any private company list, score, ranking, or HOLD status in the repository.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, List

import pandas as pd


def reconcile(master_csv_or_xlsx: Path, stock_data_csv: Path, sheet_name: str = "Master") -> Dict[str, object]:
    if master_csv_or_xlsx.suffix.lower() in {".xlsx", ".xlsm"}:
        mdf = pd.read_excel(master_csv_or_xlsx, sheet_name=sheet_name)
    else:
        mdf = pd.read_csv(master_csv_or_xlsx, low_memory=False)
    sd = pd.read_csv(stock_data_csv, low_memory=False)
    sd_sym = set(sd["Symbol"].dropna().astype(str).str.strip().str.upper())
    sd_yt = set(sd["valid_yahoo_ticker"].dropna().astype(str).str.strip().str.upper())

    ticker_col = "Ticker" if "Ticker" in mdf.columns else mdf.columns[2]
    name_col = "Unternehmen" if "Unternehmen" in mdf.columns else mdf.columns[1]

    present: List[Dict[str, str]] = []
    missing: List[Dict[str, str]] = []
    for _, row in mdf.iterrows():
        t = str(row.get(ticker_col) or "").strip().upper()
        n = str(row.get(name_col) or "").strip()
        if not t or t in {"NAN", "NONE"}:
            continue
        if t in sd_sym or t in sd_yt:
            present.append({"ticker": t, "name": n})
        else:
            missing.append({"ticker": t, "name": n})
    return {
        "total": len(present) + len(missing),
        "present_count": len(present),
        "missing_count": len(missing),
        "missing": missing,
    }


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--private-master-file", type=Path, required=True)
    p.add_argument("--stock-data", type=Path, default=Path("stock_data.csv"))
    p.add_argument("--sheet", type=str, default="Master")
    p.add_argument("--out", type=Path, default=None)
    args = p.parse_args()
    res = reconcile(args.private_master_file, args.stock_data, sheet_name=args.sheet)
    txt = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(txt, encoding="utf-8")
    else:
        print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
