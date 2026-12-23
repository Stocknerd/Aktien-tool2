"""Canonical, atomic, checkpointed market data update runner.

Exit codes:
  0: success (or dry-run passed)
  1: unexpected/runtime error
  2: lock busy (another update job is running)
  3: quality gate failed (last-known-good target file left untouched)
  4: quota exceeded or circuit breaker aborted run
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from .cache_invalidation import invalidate_generated_cache_for_tickers
from .locking import FileLock, LockBusyError
from .providers.base import CircuitBreaker, CircuitOpenError, MarketDataProvider, ProviderResult, QuotaExceededError, QuotaGuard
from .providers.yahoo_provider import YahooFinanceProvider
from .quality_gate import QualityGateResult, validate_candidate_dataframe
from .schema import (
    CANONICAL_COLUMNS,
    METRIC_COLUMNS,
    NUMERIC_COLUMNS,
    ensure_canonical_columns,
    normalize_company_row,
    recompute_quality_metrics,
    safe_float,
    safe_str,
)

logger = logging.getLogger("data_pipeline")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_LOCK_BUSY = 2
EXIT_QUALITY_GATE_FAILED = 3
EXIT_QUOTA_OR_CIRCUIT = 4


def _sha256_file(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _replace_with_retry(src: Path, dst: Path, retries: int = 8, delay: float = 0.25) -> None:
    """Atomic os.replace with short backoff for transient Windows/Dropbox file locks."""
    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            os.replace(str(src), str(dst))
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(delay * attempt)
    if last_exc is not None:
        raise last_exc


def _atomic_write_text(target: Path, content: str, encoding: str = "utf-8") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_csv(target: Path, df: pd.DataFrame) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            df.to_csv(f, index=False)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _md5_shard_bucket(ticker: str) -> int:
    return int(hashlib.md5(ticker.encode("utf-8")).hexdigest()[:8], 16)


def _read_market_csv(path: Path, **kwargs: Any) -> pd.DataFrame:
    """Read market CSVs without coercing literal tickers like NYSE 'NAN' into float NaN."""
    params: Dict[str, Any] = {
        "low_memory": False,
        "keep_default_na": False,
        "na_values": ["", "None", "null", "<NA>", "N/A", "n/a"],
    }
    params.update(kwargs)
    return pd.read_csv(path, **params)


def _merge_base_data(input_df: pd.DataFrame, existing_csv: Optional[Path]) -> pd.DataFrame:
    """Merge ticker_resolved input with existing stock_data.csv without silently losing valid values."""
    df = ensure_canonical_columns(input_df.copy())
    df["valid_yahoo_ticker"] = df["valid_yahoo_ticker"].astype(str).str.strip()
    df = df[df["valid_yahoo_ticker"] != ""].drop_duplicates("valid_yahoo_ticker", keep="first").reset_index(drop=True)

    if existing_csv and existing_csv.exists():
        try:
            old = _read_market_csv(existing_csv)
        except Exception as exc:
            logger.warning("Failed reading existing %s for baseline merge: %s", existing_csv, exc)
            return df
        if "valid_yahoo_ticker" not in old.columns and "Symbol" in old.columns:
            old["valid_yahoo_ticker"] = old["Symbol"]
        if "valid_yahoo_ticker" in old.columns:
            old["valid_yahoo_ticker"] = old["valid_yahoo_ticker"].astype(str).str.strip()
            if "Abfragedatum" in old.columns:
                old = old.sort_values("Abfragedatum", na_position="first")
            old = old[old["valid_yahoo_ticker"] != ""].drop_duplicates("valid_yahoo_ticker", keep="last")
            keep_cols = ["valid_yahoo_ticker"] + [
                c for c in old.columns if c in (METRIC_COLUMNS + ["Abfragedatum", "Datenquelle", "Datenqualität", "Fehlende_Kennzahlen"])
            ]
            old_sub = old[keep_cols].copy()
            merged = df.merge(old_sub, on="valid_yahoo_ticker", how="left", suffixes=("", "_old"), validate="one_to_one")
            for col in METRIC_COLUMNS + ["Abfragedatum", "Datenquelle", "Datenqualität", "Fehlende_Kennzahlen"]:
                old_col = f"{col}_old"
                if old_col in merged.columns:
                    # Prefer non-null existing values when input has empty/NaN
                    is_empty = merged[col].isna() | merged[col].astype(str).str.strip().isin({"", "nan", "None", "null", "<NA>"})
                    merged[col] = merged[col].where(~is_empty, merged[old_col])
                    merged.drop(columns=[old_col], inplace=True)
            df = merged
    return ensure_canonical_columns(df)


def _append_run_log(log_path: Path, record: Dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_pipeline(
    *,
    input_csv: Path,
    target_csv: Path,
    candidate_out: Optional[Path] = None,
    mode: str = "full",
    provider: Optional[MarketDataProvider] = None,
    tickers_filter: Optional[Sequence[str]] = None,
    shard_index: int = 0,
    shard_total: int = 1,
    threads: int = 3,
    price_batch_size: int = 50,
    fund_batch_size: int = 25,
    sleep_between_batches: float = 1.0,
    checkpoint_every: int = 100,
    resume_run_id: Optional[str] = None,
    run_id: Optional[str] = None,
    promote: bool = False,
    dry_run: bool = False,
    max_requests: int = 10000,
    min_retention_ratio: float = 0.99,
    min_price_coverage: float = 0.85,
    min_updated_ratio: float = 0.0,
    timeout_sec: float = 0.0,
    state_dir: Optional[Path] = None,
    meta_out: Optional[Path] = None,
    run_log_path: Optional[Path] = None,
    website_map_out: Optional[Path] = None,
    generated_dir: Optional[Path] = None,
    lock_path: Optional[Path] = None,
    regenerate_sitemap: bool = False,
    sitemap_out: Optional[Path] = None,
    skip_fresh_today: bool = False,
    today_override: Optional[str] = None,
    fetch_div_history: bool = True,
) -> Tuple[int, Dict[str, Any]]:
    """Execute one canonical, lock-protected, auditable pipeline run."""
    started_at = datetime.now(timezone.utc)
    t_start = time.monotonic()
    rid = resume_run_id or run_id or f"at2-{started_at.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}"
    today_str = today_override or started_at.strftime("%Y-%m-%d")

    base_state = state_dir or (target_csv.parent / "data" / "pipeline_state")
    base_state.mkdir(parents=True, exist_ok=True)
    lock_file = lock_path or (base_state / "update.lock")
    meta_file = meta_out or (target_csv.parent / "data" / "dataset_meta.json")
    log_file = run_log_path or (base_state / "run_log.jsonl")
    ckpt_file = base_state / f"checkpoint_{rid}.json"
    field_status_file = base_state / f"field_status_{rid}.json"
    cand_file = candidate_out or (
        base_state / (f"candidate_{rid}_shard{shard_index}of{shard_total}.csv" if shard_total > 1 else f"candidate_{rid}.csv")
    )

    summary: Dict[str, Any] = {
        "run_id": rid,
        "mode": mode,
        "started_at_utc": started_at.isoformat(),
        "finished_at_utc": None,
        "duration_sec": 0.0,
        "source": provider.name if provider else "Yahoo Finance",
        "shard": f"{shard_index}/{shard_total}",
        "dry_run": dry_run,
        "promote": promote,
        "requested": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped": 0,
        "updated_rows": 0,
        "failed_tickers": [],
        "error_breakdown": {},
        "quota_used": 0,
        "quota_max": max_requests,
        "quota_warned": False,
        "circuit_breaker": {},
        "quality_gate": None,
        "dataset_version": None,
        "lkg_sha256_before": _sha256_file(target_csv),
        "target_sha256_after": None,
        "exit_code": EXIT_ERROR,
        "cache_invalidated_count": 0,
        "status": "failed",
    }

    lock = FileLock(lock_file, run_id=rid)
    try:
        lock.acquire()
    except LockBusyError as exc:
        summary["error"] = str(exc)
        summary["exit_code"] = EXIT_LOCK_BUSY
        summary["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        _append_run_log(log_file, summary)
        return EXIT_LOCK_BUSY, summary

    try:
        if not input_csv.exists():
            raise FileNotFoundError(f"Input CSV not found: {input_csv}")

        input_df = _read_market_csv(input_csv)
        if "valid_yahoo_ticker" not in input_df.columns:
            raise KeyError(f"Input CSV missing required column 'valid_yahoo_ticker': {input_csv}")

        baseline_rows = 0
        if target_csv.exists():
            try:
                baseline_rows = len(_read_market_csv(target_csv, usecols=["valid_yahoo_ticker"]))
            except Exception:
                baseline_rows = 0

        df = _merge_base_data(input_df, target_csv if target_csv.exists() else None)

        # Resume checkpoint if present
        completed_set: set[str] = set()
        if resume_run_id and ckpt_file.exists():
            try:
                ckpt_data = json.loads(ckpt_file.read_text(encoding="utf-8"))
                completed_set = set(ckpt_data.get("completed_tickers", []))
                if ckpt_data.get("partial_csv") and Path(ckpt_data["partial_csv"]).exists():
                    df_ckpt = _read_market_csv(ckpt_data["partial_csv"])
                    if len(df_ckpt) == len(df):
                        df = ensure_canonical_columns(df_ckpt)
                        logger.info("Resumed run %s with %d completed tickers", rid, len(completed_set))
            except Exception as exc:
                logger.warning("Could not load checkpoint %s: %s", ckpt_file, exc)

        # Determine tickers to process
        all_tickers = [str(t).strip() for t in df["valid_yahoo_ticker"].dropna().tolist() if str(t).strip()]
        if tickers_filter:
            wanted = {str(t).strip().upper() for t in tickers_filter if str(t).strip()}
            selected_tickers = [t for t in all_tickers if t.upper() in wanted]
            # Note: subset mode
            subset_mode = True
        else:
            selected_tickers = all_tickers
            subset_mode = False

        if shard_total > 1:
            selected_tickers = [t for t in selected_tickers if (_md5_shard_bucket(t) % shard_total) == shard_index]

        if skip_fresh_today and not tickers_filter:
            fresh_set = set(
                df.loc[df["Abfragedatum"].astype(str).str[:10] == today_str, "valid_yahoo_ticker"].astype(str)
            )
            summary["skipped"] += sum(1 for t in selected_tickers if t in fresh_set)
            selected_tickers = [t for t in selected_tickers if t not in fresh_set]

        if completed_set:
            summary["skipped"] += sum(1 for t in selected_tickers if t in completed_set)
            selected_tickers = [t for t in selected_tickers if t not in completed_set]

        summary["requested"] = len(selected_tickers)
        if dry_run:
            df_check = recompute_quality_metrics(df)
            qg = validate_candidate_dataframe(
                df_check,
                baseline_row_count=baseline_rows,
                min_retention_ratio=min_retention_ratio,
                min_price_coverage=min_price_coverage if not subset_mode else 0.0,
                allow_smaller_subset=subset_mode or shard_total > 1,
            )
            summary["quality_gate"] = {"passed": qg.passed, "checks": qg.checks, "errors": qg.errors, "warnings": qg.warnings, "metrics": qg.metrics}
            summary["status"] = "dry_run_ok" if qg.passed else "dry_run_warn"
            summary["exit_code"] = EXIT_OK
            summary["duration_sec"] = round(time.monotonic() - t_start, 2)
            summary["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
            _append_run_log(log_file, summary)
            return EXIT_OK, summary

        # Setup provider
        quota_guard = QuotaGuard(max_requests_per_run=max_requests)
        breaker = CircuitBreaker(failure_threshold=15, cooldown_sec=20.0)
        if provider is None:
            provider = YahooFinanceProvider(
                quota_guard=quota_guard,
                circuit_breaker=breaker,
                fetch_div_history=fetch_div_history,
            )
        else:
            # Attach quota guard if mock provider doesn't expose one
            if not hasattr(provider, "quota_guard") or provider.quota_guard is None:
                provider.quota_guard = quota_guard
            if not hasattr(provider, "circuit_breaker") or provider.circuit_breaker is None:
                provider.circuit_breaker = breaker

        # Maps for indexing df rows quickly
        ticker_to_idx: Dict[str, int] = {
            str(t).strip(): int(idx) for idx, t in df["valid_yahoo_ticker"].items()
        }
        updated_tickers: List[str] = []
        failed_tickers: List[str] = []
        error_breakdown: Dict[str, int] = {}
        website_map: Dict[str, Dict[str, Any]] = {}
        if website_map_out and website_map_out.exists():
            try:
                website_map = json.loads(website_map_out.read_text(encoding="utf-8"))
            except Exception:
                website_map = {}

        field_status: Dict[str, str] = {}
        aborted_reason: Optional[str] = None
        aborted_exit: Optional[int] = None

        # Tier 1: Fast batch price & real trading date refresh
        if mode in {"prices", "full"} and selected_tickers:
            for i in range(0, len(selected_tickers), max(1, price_batch_size)):
                if timeout_sec > 0 and (time.monotonic() - t_start) > timeout_sec:
                    aborted_reason = f"timeout_exceeded_{timeout_sec}s"
                    aborted_exit = EXIT_ERROR
                    break
                chunk = selected_tickers[i : i + price_batch_size]
                try:
                    batch_prices = provider.fetch_prices_batch(chunk, period="5d")
                except (QuotaExceededError, CircuitOpenError) as exc:
                    aborted_reason = str(exc)
                    aborted_exit = EXIT_QUOTA_OR_CIRCUIT
                    break
                for t, rec in batch_prices.items():
                    idx = ticker_to_idx.get(t)
                    if idx is None:
                        continue
                    cur_px = safe_float(rec.get("current_price"))
                    prev_px = safe_float(rec.get("prev_close"))
                    as_of = safe_str(rec.get("market_as_of"))
                    if cur_px and cur_px > 0:
                        df.at[idx, "Current Price"] = cur_px
                    if prev_px and prev_px > 0:
                        df.at[idx, "Vortagesschlusskurs"] = prev_px
                    if as_of:
                        df.at[idx, "Abfragedatum"] = as_of
                    df.at[idx, "Datenquelle"] = provider.name
                    if t not in updated_tickers:
                        updated_tickers.append(t)
                    field_status[t] = "price_fresh"
                if mode == "prices":
                    # Track failures for prices-only mode
                    for t in chunk:
                        if t not in batch_prices and t not in failed_tickers:
                            failed_tickers.append(t)
                            error_breakdown["price_missing"] = error_breakdown.get("price_missing", 0) + 1
                    completed_set.update(chunk)
                if sleep_between_batches > 0 and (i + price_batch_size) < len(selected_tickers):
                    time.sleep(sleep_between_batches)

        # Tier 2: Bounded fundamentals + official website/exchange/currency refresh
        if mode in {"fundamentals", "full"} and selected_tickers and aborted_exit is None:
            processed_since_ckpt = 0
            for i in range(0, len(selected_tickers), max(1, fund_batch_size)):
                if timeout_sec > 0 and (time.monotonic() - t_start) > timeout_sec:
                    aborted_reason = f"timeout_exceeded_{timeout_sec}s"
                    aborted_exit = EXIT_ERROR
                    break
                chunk = selected_tickers[i : i + fund_batch_size]
                results: List[ProviderResult] = []
                try:
                    with ThreadPoolExecutor(max_workers=max(1, threads)) as ex:
                        futs = {ex.submit(provider.fetch_fundamentals, t): t for t in chunk}
                        for fut in as_completed(futs):
                            results.append(fut.result())
                except (QuotaExceededError, CircuitOpenError) as exc:
                    aborted_reason = str(exc)
                    aborted_exit = EXIT_QUOTA_OR_CIRCUIT
                    break

                for res in results:
                    t = res.ticker
                    idx = ticker_to_idx.get(t)
                    if idx is None:
                        continue
                    if not res.ok or not res.info:
                        failed_tickers.append(t)
                        code = res.error_code or "error"
                        error_breakdown[code] = error_breakdown.get(code, 0) + 1
                        field_status[t] = f"lkg_retained:{code}"
                        completed_set.add(t)
                        if code in {"circuit_open"}:
                            aborted_reason = "circuit_breaker_open"
                            aborted_exit = EXIT_QUOTA_OR_CIRCUIT
                        continue

                    mapped = normalize_company_row(
                        res.info,
                        yahoo_ticker=t,
                        dividend_dates=res.dividend_dates,
                        market_as_of=res.market_as_of,
                        source_name=provider.name,
                    )
                    updated_any = False
                    lkg_retained_any = False
                    for col in METRIC_COLUMNS:
                        new_val = mapped.get(col)
                        if new_val is not None:
                            if col not in NUMERIC_COLUMNS and df[col].dtype != object:
                                df[col] = df[col].astype(object)
                            df.at[idx, col] = new_val
                            updated_any = True
                        else:
                            # Explicitly N/A for meaningless KGV/FwdPE on loss-making companies; otherwise keep LKG
                            if col in {"KGV", "Forward PE"} and safe_float(res.info.get("trailingPE" if col == "KGV" else "forwardPE")) is not None:
                                df.at[idx, col] = np.nan
                            elif col == "Dividenden-Frequenz" and not res.dividend_dates:
                                # Do not keep corrupted old frequency where freq == dividendRate
                                old_f = df.at[idx, col]
                                old_b = df.at[idx, "Dividenden-Betrag"]
                                if pd.notna(old_f) and pd.notna(old_b) and str(old_f) == str(old_b):
                                    df.at[idx, col] = np.nan
                            elif pd.notna(df.at[idx, col]):
                                lkg_retained_any = True

                    # Metadata enrichments (preserve existing canonical Symbol)
                    r_name = mapped.get("_resolved_name")
                    if r_name:
                        df.at[idx, "resolved_name"] = r_name
                    r_ex = mapped.get("_resolved_exchange")
                    if r_ex:
                        df.at[idx, "resolved_exchange"] = r_ex
                    as_of = mapped.get("_market_as_of")
                    # Preserve Tier-1 real trading date if present & newer, else use regularMarketTime date
                    old_as_of = safe_str(df.at[idx, "Abfragedatum"])
                    if as_of and (not old_as_of or as_of >= old_as_of):
                        df.at[idx, "Abfragedatum"] = as_of
                    if updated_any:
                        df.at[idx, "Datenquelle"] = provider.name
                        if t not in updated_tickers:
                            updated_tickers.append(t)
                        field_status[t] = "partial_lkg" if lkg_retained_any else "fresh"
                    else:
                        field_status[t] = "stale_lkg_retained"

                    if website_map_out is not None:
                        website_map[t] = {
                            "website": mapped.get("_website"),
                            "resolved_name": r_name,
                            "exchange": r_ex,
                            "currency": mapped.get("Währung"),
                            "quote_type": mapped.get("_quote_type"),
                            "country": safe_str(res.info.get("country")),
                            "isin": safe_str(res.info.get("isin")),
                            "sector": mapped.get("Sektor"),
                        }
                    completed_set.add(t)

                processed_since_ckpt += len(chunk)
                if checkpoint_every > 0 and processed_since_ckpt >= checkpoint_every:
                    partial_path = base_state / f"partial_{rid}.csv"
                    _atomic_write_csv(partial_path, df)
                    _atomic_write_text(
                        ckpt_file,
                        json.dumps(
                            {
                                "run_id": rid,
                                "partial_csv": str(partial_path),
                                "completed_tickers": sorted(completed_set),
                                "updated_count": len(updated_tickers),
                                "failed_count": len(failed_tickers),
                                "saved_at_utc": datetime.now(timezone.utc).isoformat(),
                            },
                            indent=2,
                        ),
                    )
                    if website_map_out is not None and website_map:
                        _atomic_write_text(website_map_out, json.dumps(website_map, indent=2, ensure_ascii=False))
                    processed_since_ckpt = 0

                if aborted_exit is not None:
                    break
                if sleep_between_batches > 0 and (i + fund_batch_size) < len(selected_tickers):
                    time.sleep(sleep_between_batches)

        # Mark any remaining selected tickers that were not freshly updated as stale_lkg_retained
        for t in selected_tickers:
            if t not in field_status:
                field_status[t] = "stale_lkg_retained"

        # Save website map & field status sidecar
        if website_map_out is not None and website_map:
            _atomic_write_text(website_map_out, json.dumps(website_map, indent=2, ensure_ascii=False))
        _atomic_write_text(field_status_file, json.dumps(field_status, indent=2, ensure_ascii=False))

        # Recompute honest quality score and write candidate CSV atomically
        df = recompute_quality_metrics(df)
        # Keep canonical column order first, preserve any extra columns safely
        ordered = [c for c in CANONICAL_COLUMNS if c in df.columns] + [c for c in df.columns if c not in CANONICAL_COLUMNS]
        df = df[ordered]
        _atomic_write_csv(cand_file, df)

        # Populate counts
        summary["succeeded"] = len(updated_tickers)
        summary["failed"] = len(failed_tickers)
        summary["updated_rows"] = len(updated_tickers)
        summary["failed_tickers"] = failed_tickers[:200]
        summary["error_breakdown"] = error_breakdown
        summary["candidate_csv"] = str(cand_file)
        summary["quota_used"] = getattr(provider, "quota_guard", quota_guard).used_requests
        summary["quota_warned"] = getattr(provider, "quota_guard", quota_guard).warned
        summary["circuit_breaker"] = getattr(provider, "circuit_breaker", breaker).snapshot()

        # Run fail-closed quality gate
        qg = validate_candidate_dataframe(
            df,
            baseline_row_count=baseline_rows,
            min_retention_ratio=min_retention_ratio,
            min_price_coverage=min_price_coverage,
            min_updated_ratio=min_updated_ratio,
            updated_count=len(updated_tickers),
            requested_count=len(selected_tickers),
            allow_smaller_subset=(subset_mode or shard_total > 1),
        )
        summary["quality_gate"] = {
            "passed": qg.passed,
            "checks": qg.checks,
            "errors": qg.errors,
            "warnings": qg.warnings,
            "metrics": qg.metrics,
        }

        if aborted_exit is not None:
            summary["error"] = aborted_reason
            summary["status"] = "aborted_lkg_preserved"
            summary["exit_code"] = aborted_exit
            summary["target_sha256_after"] = _sha256_file(target_csv)
            summary["duration_sec"] = round(time.monotonic() - t_start, 2)
            summary["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
            _append_run_log(log_file, summary)
            return aborted_exit, summary

        if not qg.passed:
            summary["status"] = "quality_gate_failed_lkg_preserved"
            summary["exit_code"] = EXIT_QUALITY_GATE_FAILED
            summary["target_sha256_after"] = _sha256_file(target_csv)
            summary["duration_sec"] = round(time.monotonic() - t_start, 2)
            summary["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
            _append_run_log(log_file, summary)
            return EXIT_QUALITY_GATE_FAILED, summary

        # Compute real market-as-of summary from data (NOT file mtime!)
        as_of_series = df["Abfragedatum"].dropna().astype(str).str[:10]
        as_of_counts = as_of_series.value_counts().head(10).to_dict()
        latest_as_of = as_of_series.max() if not as_of_series.empty else None
        median_as_of = as_of_series.sort_values().iloc[len(as_of_series) // 2] if not as_of_series.empty else None
        dataset_version = f"{latest_as_of or today_str}-{rid[-6:]}"
        summary["dataset_version"] = dataset_version

        if promote:
            _atomic_write_csv(target_csv, df)
            new_sha = _sha256_file(target_csv)
            summary["target_sha256_after"] = new_sha
            # Update dataset_meta.json atomically
            meta = {
                "dataset_version": dataset_version,
                "last_run_id": rid,
                "last_success_utc": datetime.now(timezone.utc).isoformat(),
                "last_attempt_utc": started_at.isoformat(),
                "last_job_mode": mode,
                "source": summary["source"],
                "row_count": len(df),
                "unique_symbols": int(df["Symbol"].nunique(dropna=True)) if "Symbol" in df.columns else len(df),
                "unique_yahoo_tickers": int(df["valid_yahoo_ticker"].nunique(dropna=True)),
                "latest_market_as_of": latest_as_of,
                "price_as_of": latest_as_of,
                "fetched_at_utc": started_at.isoformat(),
                "score_as_of": None,
                "median_market_as_of": median_as_of,
                "stale_lkg_count": sum(
                    1
                    for v in field_status.values()
                    if v in {"no_data_lkg_retained", "stale_lkg_retained"} or str(v).startswith("lkg_retained:")
                ),
                "market_as_of_distribution": as_of_counts,
                "requested": summary["requested"],
                "succeeded": summary["succeeded"],
                "failed": summary["failed"],
                "error_breakdown": error_breakdown,
                "quota_used": summary["quota_used"],
                "quota_max": summary["quota_max"],
                "quality_gate": summary["quality_gate"],
                "last_known_good_sha256": new_sha,
            }
            _atomic_write_text(meta_file, json.dumps(meta, indent=2, ensure_ascii=False))

            # Selective cache invalidation ONLY for updated tickers
            if generated_dir is not None and updated_tickers:
                inv_syms = set(updated_tickers)
                # Also map valid_yahoo_ticker -> Symbol for cache_<Symbol>_*.png invalidation
                for t in updated_tickers:
                    idx = ticker_to_idx.get(t)
                    if idx is not None and "Symbol" in df.columns:
                        inv_syms.add(str(df.at[idx, "Symbol"]).strip())
                removed = invalidate_generated_cache_for_tickers(generated_dir, inv_syms)
                summary["cache_invalidated_count"] = len(removed)

            if regenerate_sitemap and sitemap_out is not None:
                try:
                    from generate_sitemap import generate_sitemap
                    generate_sitemap(csv_path=str(target_csv), output_path=str(sitemap_out))
                except Exception as exc:
                    logger.warning("Sitemap generation failed: %s", exc)
        else:
            summary["target_sha256_after"] = summary["lkg_sha256_before"]

        summary["status"] = "ok" if not failed_tickers else "degraded_partial"
        summary["exit_code"] = EXIT_OK
        summary["duration_sec"] = round(time.monotonic() - t_start, 2)
        summary["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        _append_run_log(log_file, summary)
        return EXIT_OK, summary

    except Exception as exc:
        logger.exception("Pipeline error in run %s: %s", rid, exc)
        summary["error"] = f"{type(exc).__name__}: {exc}"
        summary["status"] = "failed_lkg_preserved"
        summary["target_sha256_after"] = _sha256_file(target_csv)
        summary["exit_code"] = EXIT_ERROR
        summary["duration_sec"] = round(time.monotonic() - t_start, 2)
        summary["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        _append_run_log(log_file, summary)
        return EXIT_ERROR, summary
    finally:
        lock.release()


def merge_shard_candidates(
    base_csv: Path,
    shard_paths: Sequence[Path],
    output_csv: Path,
    *,
    promote_to: Optional[Path] = None,
    min_price_coverage: float = 0.85,
) -> Tuple[int, QualityGateResult]:
    """Atomically merge multiple shard CSVs into one validated candidate (newer Abfragedatum wins per cell)."""
    if not shard_paths:
        raise ValueError("No shard CSV paths provided")
    base_df = ensure_canonical_columns(_read_market_csv(base_csv))
    base_df["valid_yahoo_ticker"] = base_df["valid_yahoo_ticker"].astype(str).str.strip()
    base_df = base_df.drop_duplicates("valid_yahoo_ticker", keep="first").set_index("valid_yahoo_ticker")

    for sp in shard_paths:
        sdf = ensure_canonical_columns(_read_market_csv(sp))
        sdf["valid_yahoo_ticker"] = sdf["valid_yahoo_ticker"].astype(str).str.strip()
        sdf = sdf.drop_duplicates("valid_yahoo_ticker", keep="last").set_index("valid_yahoo_ticker")
        for t, row in sdf.iterrows():
            if t not in base_df.index:
                continue
            new_dt = safe_str(row.get("Abfragedatum")) or ""
            old_dt = safe_str(base_df.at[t, "Abfragedatum"]) or ""
            if new_dt >= old_dt:
                for col in METRIC_COLUMNS + ["Abfragedatum", "Datenquelle", "resolved_name", "resolved_exchange"]:
                    val = row.get(col)
                    if pd.notna(val) and str(val).strip() not in {"", "nan", "None"}:
                        base_df.at[t, col] = val

    merged = recompute_quality_metrics(base_df.reset_index())
    ordered = [c for c in CANONICAL_COLUMNS if c in merged.columns] + [c for c in merged.columns if c not in CANONICAL_COLUMNS]
    merged = merged[ordered]
    _atomic_write_csv(output_csv, merged)
    qg = validate_candidate_dataframe(
        merged,
        baseline_row_count=len(base_df),
        min_retention_ratio=0.99,
        min_price_coverage=min_price_coverage,
    )
    if not qg.passed:
        return EXIT_QUALITY_GATE_FAILED, qg
    if promote_to is not None:
        _atomic_write_csv(promote_to, merged)
    return EXIT_OK, qg
