"""Trading-day-aware data health evaluation for public /health/data and protected /health/internal.

Public payload is strictly backwards-compatible (status, days_old, last_update) and NEVER exposes
internal paths, secrets, candidate lists, 100X statuses/scores, or PII.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd


def _trading_days_between(older: date, newer: date) -> int:
    """Approximate completed weekday trading days strictly after `older` up to `newer`."""
    if older >= newer:
        return 0
    days = 0
    cur = older + timedelta(days=1)
    while cur <= newer:
        if cur.weekday() < 5:  # Mon-Fri (excludes Sat/Sun)
            days += 1
        cur += timedelta(days=1)
    return days


def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def compute_data_health(
    csv_path: str | Path,
    *,
    meta_path: Optional[str | Path] = None,
    logo_manifest_path: Optional[str | Path] = None,
    now_utc: Optional[datetime] = None,
    stale_trading_days_warn: int = 2,
    stale_trading_days_crit: int = 3,
    disk_warn_pct: float = 80.0,
    disk_crit_pct: float = 90.0,
) -> tuple[Dict[str, Any], int]:
    """Compute public, leak-free /health/data payload + HTTP status code."""
    now = now_utc or datetime.now(timezone.utc)
    today = now.date()
    cp = Path(csv_path)
    base_dir = cp.parent
    mp = Path(meta_path) if meta_path else (base_dir / "data" / "dataset_meta.json")
    lmp = Path(logo_manifest_path) if logo_manifest_path else (base_dir / "data" / "logo_manifest.json")

    if not cp.exists():
        return {
            "status": "fail",
            "days_old": None,
            "last_update": None,
            "message": "Dataset file missing",
        }, 503

    meta = _load_json(mp) or {}
    row_count = 0
    price_present = 0
    latest_as_of: Optional[str] = None
    median_as_of: Optional[str] = None
    stale_rows = 0
    missing_price_rows = 0
    as_of_dist: Dict[str, int] = {}

    try:
        df = pd.read_csv(
            cp,
            low_memory=False,
            keep_default_na=False,
            na_values=["", "None", "null", "<NA>", "N/A", "n/a"],
        )
        row_count = len(df)
        if row_count == 0:
            return {
                "status": "fail",
                "days_old": None,
                "last_update": None,
                "row_count": 0,
                "message": "Dataset empty",
            }, 503
        cur = pd.to_numeric(df["Current Price"], errors="coerce") if "Current Price" in df.columns else pd.Series([None] * row_count)
        prev = pd.to_numeric(df["Vortagesschlusskurs"], errors="coerce") if "Vortagesschlusskurs" in df.columns else pd.Series([None] * row_count)
        has_px = (cur.notna() & (cur > 0)) | (prev.notna() & (prev > 0))
        price_present = int(has_px.sum())
        missing_price_rows = row_count - price_present

        if "Abfragedatum" in df.columns:
            parsed = pd.to_datetime(df["Abfragedatum"], errors="coerce").dt.date
            valid_dates = sorted([d for d in parsed.dropna().tolist()])
            if valid_dates:
                latest_as_of = valid_dates[-1].isoformat()
                median_as_of = valid_dates[len(valid_dates) // 2].isoformat()
                for d in valid_dates:
                    k = d.isoformat()
                    as_of_dist[k] = as_of_dist.get(k, 0) + 1
                stale_rows = sum(1 for d in valid_dates if _trading_days_between(d, today) > stale_trading_days_warn)
            stale_rows += int(parsed.isna().sum())
    except Exception as exc:
        return {
            "status": "fail",
            "days_old": None,
            "last_update": None,
            "message": f"Dataset unreadable: {type(exc).__name__}",
        }, 503

    # True freshness comes from actual data as-of date (NEVER file mtime alone!)
    effective_date_str = median_as_of or latest_as_of
    if effective_date_str:
        eff_date = date.fromisoformat(effective_date_str)
        days_old = round(float((today - eff_date).days), 2)
        trading_days_old = _trading_days_between(eff_date, today)
        last_update_out = f"{effective_date_str}T00:00:00Z"
    else:
        mtime = os.path.getmtime(cp)
        days_old = round((time.time() - mtime) / 86400.0, 2)
        trading_days_old = int(days_old)
        last_update_out = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()

    # Logo manifest summary (counts only, no paths/URLs)
    logo_summary = {"ok": 0, "replace": 0, "missing": 0, "ambiguous": 0, "rights_hold": 0}
    lm = _load_json(lmp)
    if lm:
        for entry in lm.values():
            st = str((entry or {}).get("status") or "").lower()
            if st in logo_summary:
                logo_summary[st] += 1

    # Disk health (percentages only, no internal paths)
    disk_total, disk_used, disk_free = shutil.disk_usage(os.path.abspath(str(base_dir)))
    disk_used_pct = round((disk_used / max(1, disk_total)) * 100.0, 1)
    disk_free_gb = round(disk_free / (2**30), 2)

    # Determine overall status
    price_cov = round(price_present / max(1, row_count), 4)
    stale_ratio = round(stale_rows / max(1, row_count), 4)
    status = "ok"
    http_code = 200
    if trading_days_old >= stale_trading_days_crit or stale_ratio >= 0.50:
        status = "stale"
        http_code = 207
    elif trading_days_old > stale_trading_days_warn or stale_ratio > 0.15 or price_cov < 0.90 or disk_used_pct >= disk_warn_pct:
        status = "degraded"
        http_code = 207
    if disk_used_pct >= disk_crit_pct or price_cov < 0.50:
        status = "fail"
        http_code = 503

    # Rights enforcement mode summary (counts only, zero secrets/private data)
    from src.data_pipeline.rights_policy import evaluate_use, get_rights_mode
    rights_mode = get_rights_mode()
    licensed_public_rows = 0
    if "Datenquelle" in df.columns:
        for src_val, cnt in df["Datenquelle"].fillna("UNKNOWN").value_counts().items():
            ok_pub, _, _ = evaluate_use(str(src_val), "public_display")
            if ok_pub:
                licensed_public_rows += int(cnt)

    # Sort top 5 date buckets
    top_dates = dict(sorted(as_of_dist.items(), key=lambda kv: -kv[1])[:5])

    payload: Dict[str, Any] = {
        "product": "aktientool",
        "status": status,
        "days_old": days_old,
        "trading_days_old": trading_days_old,
        "last_update": last_update_out,
        "latest_market_as_of": latest_as_of,
        "median_market_as_of": median_as_of,
        "last_success_utc": meta.get("last_success_utc"),
        "last_attempt_utc": meta.get("last_attempt_utc"),
        "dataset_version": meta.get("dataset_version"),
        "row_count": row_count,
        "rights_hold_rows": max(0, row_count - licensed_public_rows),
        "price_coverage": price_cov,
        "missing_price_rows": missing_price_rows,
        "stale_rows": stale_rows,
        "stale_ratio": stale_ratio,
        "as_of_top_buckets": top_dates,
        "logos": logo_summary if lm else None,
        "rights_mode": rights_mode,
        "licensed_public_rows": licensed_public_rows,
        "disk_used_pct": disk_used_pct,
        "disk_free_gb": disk_free_gb,
        "service": "ok",
    }
    return payload, http_code


def compute_internal_health(
    csv_path: str | Path,
    *,
    meta_path: Optional[str | Path] = None,
    logo_manifest_path: Optional[str | Path] = None,
    private_reconcile_summary_path: Optional[str | Path] = None,
    now_utc: Optional[datetime] = None,
) -> tuple[Dict[str, Any], int]:
    """Protected /health/internal payload (requires auth token in ops_middleware)."""
    pub, code = compute_data_health(
        csv_path,
        meta_path=meta_path,
        logo_manifest_path=logo_manifest_path,
        now_utc=now_utc,
    )
    cp = Path(csv_path)
    mp = Path(meta_path) if meta_path else (cp.parent / "data" / "dataset_meta.json")
    meta = _load_json(mp) or {}

    internal = {
        **pub,
        "run_id": meta.get("last_run_id"),
        "job_mode": meta.get("last_job_mode"),
        "source": meta.get("source"),
        "requested": meta.get("requested"),
        "succeeded": meta.get("succeeded"),
        "failed": meta.get("failed"),
        "error_breakdown": meta.get("error_breakdown", {}),
        "quota_used": meta.get("quota_used"),
        "quota_max": meta.get("quota_max"),
        "quota_utilization": (
            round(meta["quota_used"] / meta["quota_max"], 4)
            if meta.get("quota_used") is not None and meta.get("quota_max")
            else None
        ),
        "quality_gate": meta.get("quality_gate"),
        "lkg_sha256": meta.get("last_known_good_sha256"),
    }

    # Optional private summary injected only via external env path (never committed in public repo)
    ext_path = private_reconcile_summary_path or os.getenv("PRIVATE_RECONCILE_SUMMARY_PATH", "").strip()
    if ext_path and Path(ext_path).exists():
        ext = _load_json(Path(ext_path))
        if ext:
            internal["private_watchlist_sync"] = {
                "total": ext.get("total"),
                "matched": ext.get("matched"),
                "missing": ext.get("missing"),
                "unsupported_hold": ext.get("unsupported_hold"),
                "as_of": ext.get("as_of"),
            }
    return internal, code
