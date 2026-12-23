#!/usr/bin/env python3
"""Canonical single entrypoint for market data updates (no git pull, no auto-deploy).

Usage examples:
  python update_market_data.py --mode prices --promote
  python update_market_data.py --mode full --tickers AAPL,MSFT,SAP.DE --dry-run
  python update_market_data.py --mode fundamentals --shard-index 0 --shard-total 4
  python update_market_data.py --merge-shards s0.csv,s1.csv,s2.csv,s3.csv --candidate-out merged.csv
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.data_pipeline.runner import merge_shard_candidates, run_pipeline


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Canonical Aktien-Tool2 Market Data Update Runner")
    p.add_argument("--mode", choices=["prices", "fundamentals", "full"], default="full")
    p.add_argument("--input", type=Path, default=BASE_DIR / "data" / "ticker_resolved.csv")
    p.add_argument("--target", type=Path, default=BASE_DIR / "stock_data.csv")
    p.add_argument("--candidate-out", type=Path, default=None)
    p.add_argument("--tickers", type=str, default=None, help="Comma-separated Yahoo tickers")
    p.add_argument("--tickers-file", type=Path, default=None, help="File with one Yahoo ticker per line")
    p.add_argument("--shard-index", type=int, default=0)
    p.add_argument("--shard-total", type=int, default=1)
    p.add_argument("--merge-shards", type=str, default=None, help="Comma-separated shard CSV paths to merge")
    p.add_argument("--threads", type=int, default=3)
    p.add_argument("--price-batch-size", type=int, default=50)
    p.add_argument("--fund-batch-size", type=int, default=25)
    p.add_argument("--sleep", type=float, default=0.8)
    p.add_argument("--checkpoint-every", type=int, default=100)
    p.add_argument("--resume-run-id", type=str, default=None)
    p.add_argument("--run-id", type=str, default=None)
    p.add_argument("--max-requests", type=int, default=10000)
    p.add_argument("--min-retention", type=float, default=0.99)
    p.add_argument("--min-price-coverage", type=float, default=0.85)
    p.add_argument("--min-updated-ratio", type=float, default=0.0)
    p.add_argument("--timeout-sec", type=float, default=0.0)
    p.add_argument("--state-dir", type=Path, default=None)
    p.add_argument("--meta-out", type=Path, default=None)
    p.add_argument("--run-log", type=Path, default=None)
    p.add_argument("--website-map-out", type=Path, default=None)
    p.add_argument("--generated-dir", type=Path, default=BASE_DIR / "static" / "generated")
    p.add_argument("--lock-path", type=Path, default=None)
    p.add_argument("--skip-fresh-today", action="store_true")
    p.add_argument("--no-div-history", action="store_true")
    p.add_argument("--promote", action="store_true", help="Atomically promote candidate to --target after quality gate PASS")
    p.add_argument("--regen-sitemap", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--verbose", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.merge_shards:
        shard_paths = [Path(s.strip()) for s in args.merge_shards.split(",") if s.strip()]
        out_path = args.candidate_out or (BASE_DIR / "data" / "pipeline_state" / "merged_candidate.csv")
        code, qg = merge_shard_candidates(
            args.target,
            shard_paths,
            out_path,
            promote_to=args.target if args.promote else None,
            min_price_coverage=args.min_price_coverage,
        )
        print(json.dumps({"exit_code": code, "passed": qg.passed, "errors": qg.errors, "metrics": qg.metrics}, indent=2))
        return code

    tickers_filter = None
    if args.tickers:
        tickers_filter = [t.strip() for t in args.tickers.split(",") if t.strip()]
    elif args.tickers_file and args.tickers_file.exists():
        tickers_filter = [line.strip() for line in args.tickers_file.read_text(encoding="utf-8").splitlines() if line.strip() and not line.strip().startswith("#")]

    code, summary = run_pipeline(
        input_csv=args.input,
        target_csv=args.target,
        candidate_out=args.candidate_out,
        mode=args.mode,
        tickers_filter=tickers_filter,
        shard_index=args.shard_index,
        shard_total=args.shard_total,
        threads=args.threads,
        price_batch_size=args.price_batch_size,
        fund_batch_size=args.fund_batch_size,
        sleep_between_batches=args.sleep,
        checkpoint_every=args.checkpoint_every,
        resume_run_id=args.resume_run_id,
        run_id=args.run_id,
        promote=args.promote,
        dry_run=args.dry_run,
        max_requests=args.max_requests,
        min_retention_ratio=args.min_retention,
        min_price_coverage=args.min_price_coverage,
        min_updated_ratio=args.min_updated_ratio,
        timeout_sec=args.timeout_sec,
        state_dir=args.state_dir,
        meta_out=args.meta_out,
        run_log_path=args.run_log,
        website_map_out=args.website_map_out,
        generated_dir=args.generated_dir,
        lock_path=args.lock_path,
        regenerate_sitemap=args.regen_sitemap,
        sitemap_out=BASE_DIR / "static" / "sitemap.xml" if args.regen_sitemap else None,
        skip_fresh_today=args.skip_fresh_today,
        fetch_div_history=not args.no_div_history,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
