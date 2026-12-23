"""Quality gate validation before any candidate CSV can be promoted."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pandas as pd

from .schema import CANONICAL_COLUMNS, METRIC_COLUMNS


@dataclass
class QualityGateResult:
    passed: bool
    checks: Dict[str, bool] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    metrics: Dict[str, object] = field(default_factory=dict)


def validate_candidate_dataframe(
    df: pd.DataFrame,
    *,
    baseline_row_count: int = 0,
    min_retention_ratio: float = 0.99,
    min_price_coverage: float = 0.85,
    min_updated_ratio: float = 0.0,
    updated_count: int = 0,
    requested_count: int = 0,
    allow_smaller_subset: bool = False,
) -> QualityGateResult:
    """Fail-closed validation of candidate stock_data DataFrame."""
    checks: Dict[str, bool] = {}
    errors: List[str] = []
    warnings: List[str] = []

    # 1. Non-empty
    ok_non_empty = df is not None and len(df) > 0
    checks["non_empty"] = ok_non_empty
    if not ok_non_empty:
        errors.append("Candidate DataFrame is empty.")
        return QualityGateResult(False, checks, errors, warnings, {"rows": 0})

    # 2. Required columns
    missing_cols = [c for c in CANONICAL_COLUMNS if c not in df.columns]
    checks["schema_complete"] = len(missing_cols) == 0
    if missing_cols:
        errors.append(f"Missing canonical columns: {missing_cols}")

    # 3. Duplicate valid_yahoo_ticker
    if "valid_yahoo_ticker" in df.columns:
        non_null = df["valid_yahoo_ticker"].dropna().astype(str).str.strip()
        dup_count = int(non_null.duplicated().sum())
        empty_keys = int((df["valid_yahoo_ticker"].isna() | (df["valid_yahoo_ticker"].astype(str).str.strip() == "")).sum())
        checks["no_duplicate_tickers"] = dup_count == 0
        checks["no_empty_ticker_keys"] = empty_keys == 0
        if dup_count > 0:
            errors.append(f"Found {dup_count} duplicate valid_yahoo_ticker rows.")
        if empty_keys > 0:
            errors.append(f"Found {empty_keys} rows with missing valid_yahoo_ticker.")
    else:
        checks["no_duplicate_tickers"] = False
        checks["no_empty_ticker_keys"] = False

    # 4. Row retention vs baseline
    row_count = len(df)
    if baseline_row_count > 0 and not allow_smaller_subset:
        min_allowed = int(math.floor(baseline_row_count * min_retention_ratio))
        ok_ret = row_count >= min_allowed
        checks["row_retention"] = ok_ret
        if not ok_ret:
            errors.append(
                f"Row retention failed: {row_count} < {min_allowed} (baseline={baseline_row_count}, min_ratio={min_retention_ratio})."
            )
    else:
        checks["row_retention"] = True

    # 5. Price coverage
    cur = pd.to_numeric(df["Current Price"], errors="coerce") if "Current Price" in df.columns else pd.Series(dtype=float)
    prev = pd.to_numeric(df["Vortagesschlusskurs"], errors="coerce") if "Vortagesschlusskurs" in df.columns else pd.Series(dtype=float)
    has_valid_price = ((cur.notna() & (cur > 0)) | (prev.notna() & (prev > 0)))
    price_cov = float(has_valid_price.sum()) / float(row_count)
    checks["price_coverage"] = price_cov >= min_price_coverage
    if price_cov < min_price_coverage:
        errors.append(f"Price coverage {price_cov:.2%} below threshold {min_price_coverage:.2%}.")

    # 6. Numeric sanity (no inf, no negative P/E, no absurd dividend yield)
    inf_cols: List[str] = []
    for col in ["Current Price", "Vortagesschlusskurs", "KGV", "Forward PE", "Dividendenrendite", "Marktkapitalisierung"]:
        if col not in df.columns:
            continue
        vals = pd.to_numeric(df[col], errors="coerce")
        if vals.isin([float("inf"), float("-inf")]).any():
            inf_cols.append(col)
    checks["no_infinite_values"] = len(inf_cols) == 0
    if inf_cols:
        errors.append(f"Infinite numeric values detected in: {inf_cols}")

    if "KGV" in df.columns:
        kgv = pd.to_numeric(df["KGV"], errors="coerce")
        neg_pe = int((kgv <= 0).sum())
        checks["no_nonpositive_kgv"] = neg_pe == 0
        if neg_pe > 0:
            errors.append(f"Found {neg_pe} rows with KGV <= 0 (must be N/A).")

    if "Dividendenrendite" in df.columns:
        dy = pd.to_numeric(df["Dividendenrendite"], errors="coerce")
        extreme_dy = int(((dy < 0) | (dy > 40.0)).sum())
        if extreme_dy > 0:
            warnings.append(f"{extreme_dy} rows have extreme Dividendenrendite (<0 or >40%).")

    # 7. Update ratio gate (protects against silent empty/zero-update runs)
    actual_updated_ratio = (updated_count / float(requested_count)) if requested_count > 0 else 1.0
    if min_updated_ratio > 0 and requested_count > 0:
        ok_upd = actual_updated_ratio >= min_updated_ratio
        checks["updated_ratio"] = ok_upd
        if not ok_upd:
            errors.append(
                f"Updated ratio {actual_updated_ratio:.2%} ({updated_count}/{requested_count}) below threshold {min_updated_ratio:.2%}."
            )
    else:
        checks["updated_ratio"] = True

    # 8. True Abfragedatum presence
    if "Abfragedatum" in df.columns:
        as_of_valid = df["Abfragedatum"].notna() & df["Abfragedatum"].astype(str).str.match(r"^\d{4}-\d{2}-\d{2}")
        as_of_cov = float(as_of_valid.sum()) / float(row_count)
        if as_of_cov < 0.90:
            warnings.append(f"Only {as_of_cov:.1%} of rows have valid YYYY-MM-DD Abfragedatum.")
    else:
        as_of_cov = 0.0

    # Summary metrics
    metrics = {
        "rows": row_count,
        "baseline_rows": baseline_row_count,
        "price_coverage": round(price_cov, 4),
        "updated_count": updated_count,
        "requested_count": requested_count,
        "updated_ratio": round(actual_updated_ratio, 4),
        "as_of_coverage": round(as_of_cov, 4),
        "avg_quality_score": round(float(pd.to_numeric(df["Datenqualität"], errors="coerce").mean()), 4) if "Datenqualität" in df.columns else None,
        "metric_cols_checked": len(METRIC_COLUMNS),
    }

    passed = len(errors) == 0
    return QualityGateResult(passed=passed, checks=checks, errors=errors, warnings=warnings, metrics=metrics)
