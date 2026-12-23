"""Automated tests for RUN07 isolated single-stock widget prototype, symbol mapping, consent & CSP."""

from __future__ import annotations

import os
import time

import app as flask_app
import core
from src.symbol_mapping import resolve_instrument_mapping


def test_symbol_mapping_disambiguates_rogers_and_mda_and_fails_closed():
    rog = resolve_instrument_mapping({"Symbol": "ROG", "resolved_exchange": "NYQ", "Währung": "USD"})
    rog_sw = resolve_instrument_mapping({"Symbol": "ROG.SW", "resolved_exchange": "", "Währung": "CHF"})
    rci = resolve_instrument_mapping({"Symbol": "RCI.B.TO", "resolved_exchange": "", "Währung": "CAD"})
    mda = resolve_instrument_mapping({"Symbol": "MDA.TO", "resolved_exchange": "TOR", "Währung": "CAD"})
    asml_adr = resolve_instrument_mapping({"Symbol": "ASML", "resolved_exchange": "NMS", "Währung": "USD"})
    asml_eu = resolve_instrument_mapping({"Symbol": "ASML.AS", "resolved_exchange": "", "Währung": "EUR"})
    unresolved = resolve_instrument_mapping({"Symbol": "UNKNOWN_NO_EX", "resolved_exchange": "nan", "Währung": "USD"})

    assert rog["tv_symbol"] == "NYSE:ROG" and rog["mapping_status"] == "VERIFIED"
    assert rog_sw["tv_symbol"] == "SIX:ROG" and rog_sw["mapping_status"] == "VERIFIED"
    assert rci["tv_symbol"] == "TSX:RCI.B" and rci["mapping_status"] == "VERIFIED"
    assert mda["tv_symbol"] == "TSX:MDA" and "money.tmx.com" in mda["deep_link_url"]
    assert asml_adr["tv_symbol"] == "NASDAQ:ASML"
    assert asml_eu["tv_symbol"] == "EURONEXT:ASML"
    assert unresolved["mapping_status"] == "UNRESOLVED_EXCHANGE"
    assert unresolved["tv_symbol"] is None
    assert unresolved["deep_link_url"] is None


def test_widget_prototype_disabled_by_default(monkeypatch):
    monkeypatch.delenv("ENABLE_WIDGET_PROTOTYPE", raising=False)
    client = flask_app.app.test_client()
    resp = client.get("/prototype/widget/ROG")
    assert resp.status_code == 404


def test_widget_prototype_zero_requests_before_consent_csp_and_no_price_leaks(monkeypatch):
    monkeypatch.setenv("ENABLE_WIDGET_PROTOTYPE", "1")
    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    monkeypatch.setitem(core._LOGO_MANIFEST_CACHE, "mtime", -1.0)
    client = flask_app.app.test_client()

    t0 = time.perf_counter()
    resp = client.get("/prototype/widget/ROG")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert resp.status_code == 200
    assert elapsed_ms < 2000.0

    html = resp.get_data(as_text=True)
    # Must NOT include any static <script src="...tradingview..."> or <iframe src="...tradingview...">
    assert '<script src="https://s3.tradingview.com' not in html
    assert '<iframe' not in html
    # Must declare delayed/indicative disclaimer and strict N/A backend values
    assert "verzögerte Kursdaten via TradingView" in html
    rog_entry = core.get_logo_manifest_entry("ROG") or {}
    expected_logo = "VERIFIED_BRAND_ASSET" if rog_entry.get("rights_status") == "VERIFIED_BRAND_ASSET" else "STRICT_MONOGRAM_FALLBACK"
    assert expected_logo in html
    assert "NYSE:ROG" in html
    assert "nyse.com/quote/XNYS:ROG" in html
    assert "ROCHE HOLDING" not in html
    # No 100X or R407 leaks
    for forbidden in ("100x_rank", "100x_score", "R303", "HOLD_KANDIDAT", "R407"):
        assert forbidden not in html

    # Minimal strict CSP on prototype route
    csp = resp.headers.get("Content-Security-Policy", "")
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "https://s3.tradingview.com" in csp

    # Existing route /health/data must NOT receive prototype CSP
    r_health = client.get("/health/data")
    assert "https://s3.tradingview.com" not in r_health.headers.get("Content-Security-Policy", "")


def test_widget_prototype_strict_monogram_fallback_for_unverified_logo(monkeypatch):
    monkeypatch.setenv("ENABLE_WIDGET_PROTOTYPE", "1")
    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    client = flask_app.app.test_client()

    resp = client.get("/prototype/widget/AAPL")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "STRICT_MONOGRAM_FALLBACK" in html
    assert "NASDAQ:AAPL" in html
