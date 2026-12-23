"""Fail-closed licensing and data-rights enforcement policy (AP1 / Gate G6).

Distinguishes technical availability from commercial/public usage rights.
Any UNKNOWN, HOLD, DENY, or expired license fails closed for public outputs.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, FrozenSet, Mapping, Optional, Tuple

import pandas as pd

# Uses that require explicit commercial/public rights clearance
PUBLIC_USE_CASES: FrozenSet[str] = frozenset({
    "public_display",
    "derived_metrics",
    "image_render",
    "csv_export",
    "redistribution",
})

# Neutral public identifier/classification columns that do not expose third-party market quotes
PUBLIC_NEUTRAL_COLUMNS: FrozenSet[str] = frozenset({
    "Symbol",
    "Security",
    "GICS Sector",
    "valid_yahoo_ticker",
    "resolved_name",
    "resolved_exchange",
    "SourceIndex",
    "Sektor",
    "Region",
    "Branche",
    "Abfragedatum",
    "Datenquelle",
})

# Market/valuation/analyst fields that depend on market-data licensing unless from Public Domain (e.g. SEC EDGAR)
LICENSED_MARKET_COLUMNS: FrozenSet[str] = frozenset({
    "Vortagesschlusskurs",
    "Dividendenrendite",
    "Ausschüttungsquote",
    "KGV",
    "Forward PE",
    "KBV",
    "KUV",
    "PEG-Ratio",
    "EV/EBITDA",
    "EBIT",
    "Bruttomarge",
    "Operative Marge",
    "Nettomarge",
    "Marktkapitalisierung",
    "Free Cashflow",
    "Free Cashflow Yield",
    "Operativer Cashflow",
    "Eigenkapitalrendite",
    "Return on Assets",
    "ROIC",
    "Umsatzwachstum 3J (erwartet)",
    "Analyst Mean Target",
    "Analyst High Target",
    "Analyst Low Target",
    "Current Price",
    "Recommendation Key",
    "Number of Analysts",
    "Ex-Dividenden-Datum",
    "Dividenden-Frequenz",
    "Dividenden-Betrag",
    "Währung",
})

# Subset of columns permitted from SEC EDGAR Public Domain filings (no stock prices / analyst targets)
SEC_EDGAR_ALLOWED_FIELDS: FrozenSet[str] = PUBLIC_NEUTRAL_COLUMNS | frozenset({
    "Währung",
    "Bruttomarge",
    "Operative Marge",
    "Nettomarge",
    "Eigenkapitalrendite",
    "Return on Assets",
    "Operativer Cashflow",
    "Free Cashflow",
    "EBIT",
})


@dataclass(frozen=True)
class SourceLicenseRecord:
    source: str
    license_id: str
    status: str  # ALLOW | HOLD | DENY | UNKNOWN
    allowed_uses: FrozenSet[str]
    allowed_fields: Optional[FrozenSet[str]] = None  # None = all non-restricted fields if ALLOW
    expiry_utc: Optional[str] = None
    attribution: str = ""
    notes: str = ""


DEFAULT_LICENSE_REGISTRY: Dict[str, SourceLicenseRecord] = {
    "SEC EDGAR": SourceLicenseRecord(
        source="SEC EDGAR",
        license_id="SEC_EDGAR_PUBLIC_DOMAIN",
        status="ALLOW",
        allowed_uses=frozenset({"internal_staging", "public_display", "derived_metrics", "image_render", "csv_export", "redistribution"}),
        allowed_fields=SEC_EDGAR_ALLOWED_FIELDS,
        attribution="Quelle: SEC EDGAR (Public Domain)",
        notes="Official US SEC XBRL filings; no stock prices; 10 req/s Fair Access.",
    ),
    "SYNTHETIC_FIXTURE": SourceLicenseRecord(
        source="SYNTHETIC_FIXTURE",
        license_id="INTERNAL_SYNTHETIC_TEST_ONLY",
        status="ALLOW",
        allowed_uses=frozenset({"internal_staging", "public_display", "derived_metrics", "image_render", "csv_export"}),
        allowed_fields=None,
        attribution="Synthetic Test Fixture",
        notes="Offline synthetic test fixture for CI and benchmarks.",
    ),
    "Yahoo Finance": SourceLicenseRecord(
        source="Yahoo Finance",
        license_id="YFINANCE_NONCOMMERCIAL_ONLY",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        attribution="Yahoo Finance (Unlicensed for public commercial display)",
        notes="yfinance is personal/research only; automated fetching, storage, public display, derived public metrics, PNGs, and CSV redistribution DENIED without explicit license.",
    ),
    "Yahoo Finance (Manual)": SourceLicenseRecord(
        source="Yahoo Finance (Manual)",
        license_id="YFINANCE_NONCOMMERCIAL_ONLY",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        attribution="Yahoo Finance (Unlicensed for public commercial display)",
        notes="Manual yfinance snapshot; fail-closed for automated fetching, storage, and public display.",
    ),
    "Pending Backfill": SourceLicenseRecord(
        source="Pending Backfill",
        license_id="PENDING_NEUTRAL_STUB",
        status="ALLOW",
        allowed_uses=frozenset({"internal_staging", "public_display"}),
        allowed_fields=PUBLIC_NEUTRAL_COLUMNS,
        attribution="",
        notes="Neutral security identifier stub with no market quotes.",
    ),
    "Marketstack": SourceLicenseRecord(
        source="Marketstack",
        license_id="VENDOR_HOLD_NO_CONTRACT",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        notes="Requires written clarification of public website display, PNG charts, and exchange fees.",
    ),
    "Twelve Data": SourceLicenseRecord(
        source="Twelve Data",
        license_id="VENDOR_HOLD_NO_CONTRACT",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        notes="Requires Venture/Enterprise contract + non-US exchange add-ons.",
    ),
    "EODHD": SourceLicenseRecord(
        source="EODHD",
        license_id="VENDOR_HOLD_NO_CONTRACT",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        notes="Personal plans prohibit public display; requires Commercial custom agreement.",
    ),
    "FMP": SourceLicenseRecord(
        source="FMP",
        license_id="VENDOR_HOLD_NO_CONTRACT",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        notes="Basic-Ultimate prohibit commercial public display; requires Commercial contract.",
    ),
    "Alpha Vantage": SourceLicenseRecord(
        source="Alpha Vantage",
        license_id="VENDOR_HOLD_NO_CONTRACT",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        notes="Personal plans non-commercial; requires written agreement via premium@alphavantage.co.",
    ),
    "Deutsche Boerse MiFID II": SourceLicenseRecord(
        source="Deutsche Boerse MiFID II",
        license_id="VENDOR_HOLD_NO_CONTRACT",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        notes="Free 15m delayed feed is non-commercial only; commercial website/VAS requires MDDA license.",
    ),
    "Massive": SourceLicenseRecord(
        source="Massive",
        license_id="VENDOR_HOLD_NO_CONTRACT",
        status="HOLD",
        allowed_uses=frozenset(),
        allowed_fields=frozenset(),
        notes="US Stocks Business $2,499/mo; outside target budget.",
    ),
}


def get_rights_mode() -> str:
    return os.getenv("RIGHTS_ENFORCEMENT_MODE", "strict").strip().lower() or "strict"


def evaluate_use(
    source: Optional[str],
    use_case: str,
    *,
    field: Optional[str] = None,
    now_utc: Optional[datetime] = None,
    registry: Optional[Mapping[str, SourceLicenseRecord]] = None,
) -> Tuple[bool, str, Optional[SourceLicenseRecord]]:
    """Fail-closed evaluation of whether `source` is permitted for `use_case` (and optional `field`)."""
    reg = registry if registry is not None else DEFAULT_LICENSE_REGISTRY
    src_clean = str(source or "").strip()
    if not src_clean:
        return False, "DENY:UNKNOWN_SOURCE", None

    rec = reg.get(src_clean)
    if rec is None:
        return False, f"DENY:UNREGISTERED_SOURCE:{src_clean}", None

    if rec.status != "ALLOW":
        return False, f"DENY:STATUS_{rec.status}:{rec.license_id}", rec

    if rec.expiry_utc:
        try:
            exp = datetime.fromisoformat(rec.expiry_utc.replace("Z", "+00:00"))
            now = now_utc or datetime.now(timezone.utc)
            if now >= exp:
                return False, f"DENY:EXPIRED:{rec.license_id}", rec
        except ValueError:
            return False, f"DENY:INVALID_EXPIRY:{rec.license_id}", rec

    if use_case not in rec.allowed_uses:
        return False, f"DENY:USE_NOT_PERMITTED:{use_case}:{rec.license_id}", rec

    if field is not None and rec.allowed_fields is not None and field not in rec.allowed_fields:
        return False, f"DENY:FIELD_NOT_PERMITTED:{field}:{rec.license_id}", rec

    return True, f"ALLOW:{rec.license_id}", rec


def filter_public_row(
    row: Mapping[str, Any],
    *,
    use_case: str = "public_display",
    now_utc: Optional[datetime] = None,
    registry: Optional[Mapping[str, SourceLicenseRecord]] = None,
) -> Dict[str, Any]:
    """Return a copy of `row` with unlicensed/HOLD/expired market fields stripped to None (fail-closed)."""
    source = row.get("Datenquelle")
    allowed_row, reason, rec = evaluate_use(source, use_case, now_utc=now_utc, registry=registry)
    out: Dict[str, Any] = dict(row)

    for col in LICENSED_MARKET_COLUMNS:
        if col not in out:
            continue
        if not allowed_row:
            out[col] = None
        elif rec is not None and rec.allowed_fields is not None and col not in rec.allowed_fields:
            out[col] = None

    out["_rights_status"] = "ALLOW" if allowed_row else "HOLD_STRIPPED"
    out["_license_id"] = rec.license_id if rec else "UNKNOWN"
    out["_allowed_use"] = use_case if allowed_row else "neutral_identifier_only"
    out["_attribution"] = rec.attribution if (allowed_row and rec) else ""
    out["_rights_reason"] = reason
    return out


def sanitize_public_dataset(
    df: pd.DataFrame,
    *,
    use_case: str = "public_display",
    now_utc: Optional[datetime] = None,
    registry: Optional[Mapping[str, SourceLicenseRecord]] = None,
) -> pd.DataFrame:
    """Strip all unlicensed/HOLD/expired market values across a DataFrame before public export/render."""
    if df is None or df.empty:
        return df.copy() if df is not None else pd.DataFrame()
    records = [
        filter_public_row(row, use_case=use_case, now_utc=now_utc, registry=registry)
        for row in df.to_dict("records")
    ]
    return pd.DataFrame(records)
