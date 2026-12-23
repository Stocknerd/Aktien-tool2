"""Tests for AP1 fail-closed data rights policy & zero unlicensed data leakage."""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from src.data_pipeline.rights_policy import (
    DEFAULT_LICENSE_REGISTRY,
    SourceLicenseRecord,
    evaluate_use,
    filter_public_row,
    sanitize_public_dataset,
)


def test_unknown_and_hold_sources_fail_closed_for_public_uses():
    for src in (None, "", "UNKNOWN_FEED", "Yahoo Finance", "Yahoo Finance (Manual)", "Marketstack", "Twelve Data", "EODHD", "FMP", "Alpha Vantage", "Deutsche Boerse MiFID II"):
        for uc in ("internal_staging", "public_display", "derived_metrics", "image_render", "csv_export", "redistribution"):
            ok, reason, _ = evaluate_use(src, uc)
            assert not ok, f"Expected DENY for {src} on {uc}, got {reason}"
            assert reason.startswith("DENY:")


def test_expired_license_fails_closed():
    reg = {
        "TestVendor": SourceLicenseRecord(
            source="TestVendor",
            license_id="TV_2025",
            status="ALLOW",
            allowed_uses=frozenset({"public_display"}),
            expiry_utc="2026-01-01T00:00:00Z",
        )
    }
    ok, reason, _ = evaluate_use(
        "TestVendor",
        "public_display",
        now_utc=datetime(2026, 12, 22, tzinfo=timezone.utc),
        registry=reg,
    )
    assert not ok
    assert "EXPIRED" in reason


def test_sec_edgar_allows_public_fundamentals_but_blocks_prices():
    ok_margin, _, _ = evaluate_use("SEC EDGAR", "public_display", field="Nettomarge")
    assert ok_margin

    ok_price, reason, _ = evaluate_use("SEC EDGAR", "public_display", field="Current Price")
    assert not ok_price
    assert "FIELD_NOT_PERMITTED" in reason


def test_filter_public_row_strips_yfinance_quotes_and_preserves_neutral_identifiers():
    row = {
        "Symbol": "AAPL",
        "resolved_name": "Apple Inc.",
        "Sektor": "Technology",
        "Region": "US",
        "Current Price": 337.76,
        "Vortagesschlusskurs": 335.00,
        "KGV": 36.59,
        "Marktkapitalisierung": 3.7e12,
        "Analyst Mean Target": 350.0,
        "Datenquelle": "Yahoo Finance",
        "Abfragedatum": "2026-12-21",
    }
    filtered = filter_public_row(row, use_case="public_display")
    assert filtered["Symbol"] == "AAPL"
    assert filtered["resolved_name"] == "Apple Inc."
    assert filtered["Current Price"] is None
    assert filtered["Vortagesschlusskurs"] is None
    assert filtered["KGV"] is None
    assert filtered["Marktkapitalisierung"] is None
    assert filtered["Analyst Mean Target"] is None
    assert filtered["_rights_status"] == "HOLD_STRIPPED"
    assert filtered["_license_id"] == "YFINANCE_NONCOMMERCIAL_ONLY"


def test_sanitize_public_dataset_separates_sec_edgar_and_unlicensed_rows():
    df = pd.DataFrame([
        {"Symbol": "AAPL", "resolved_name": "Apple Inc.", "Current Price": 337.76, "Nettomarge": 0.28, "Datenquelle": "Yahoo Finance"},
        {"Symbol": "MSFT", "resolved_name": "Microsoft", "Current Price": None, "Nettomarge": 0.36, "Datenquelle": "SEC EDGAR"},
    ])
    out = sanitize_public_dataset(df, use_case="public_display")
    assert pd.isna(out.loc[0, "Current Price"])
    assert pd.isna(out.loc[0, "Nettomarge"])
    assert out.loc[0, "_rights_status"] == "HOLD_STRIPPED"
    assert out.loc[1, "Nettomarge"] == 0.36
    assert out.loc[1, "_rights_status"] == "ALLOW"
    assert out.loc[1, "_license_id"] == "SEC_EDGAR_PUBLIC_DOMAIN"
