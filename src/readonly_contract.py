"""Optional versioned read-only contract for decoupled 100X / external consumers (AP5)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from src.data_pipeline.rights_policy import filter_public_row

SCHEMA_VERSION = "1.0"
DEFAULT_TIMEOUT_MS = 1500


def build_public_instrument_payload(
    row: Optional[Dict[str, Any]],
    *,
    ticker: str,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> Dict[str, Any]:
    """Build a fail-closed, versioned read-only payload for a single instrument."""
    clean_ticker = str(ticker or "").strip().upper()
    if not row:
        return {
            "schema_version": SCHEMA_VERSION,
            "product": "aktientool",
            "ticker": clean_ticker,
            "source": None,
            "rights_flag": "NOT_FOUND",
            "price_as_of": None,
            "fetched_at_utc": None,
            "currency": None,
            "status": "not_found",
            "timeout_ms": timeout_ms,
            "fallback": {"mode": "neutral_stub", "reason": "instrument_not_found"},
            "data": None,
        }

    filtered = filter_public_row(row, use_case="public_display")
    rights_status = filtered.get("_rights_status", "HOLD_STRIPPED")
    is_licensed = rights_status == "ALLOW"
    raw_source = str(row.get("Datenquelle") or "").strip() or None
    price_as_of = str(row.get("Abfragedatum") or "").strip()[:10] or None
    currency = str(row.get("Währung") or "").strip() or None

    return {
        "schema_version": SCHEMA_VERSION,
        "product": "aktientool",
        "ticker": clean_ticker,
        "source": raw_source,
        "rights_flag": rights_status,
        "price_as_of": price_as_of,
        "fetched_at_utc": row.get("fetched_at_utc"),
        "currency": currency,
        "status": "ok" if is_licensed else "rights_hold_neutral_only",
        "timeout_ms": timeout_ms,
        "fallback": (
            None
            if is_licensed
            else {"mode": "neutral_identifiers_only", "reason": "G6_RIGHTS_HOLD"}
        ),
        "data": filtered,
    }
