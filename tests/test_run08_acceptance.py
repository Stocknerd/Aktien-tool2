"""RUN08 final release acceptance tests (AP1-AP4): CCM19 fail-closed, strict screener/dividends, symbol matrix, logos."""

from __future__ import annotations

import json
import os

import app as flask_app
import core
from src.symbol_mapping import resolve_instrument_mapping


def test_ap1_widget_prototype_defaults_to_ccm19_fail_closed(monkeypatch):
    monkeypatch.setenv("ENABLE_WIDGET_PROTOTYPE", "1")
    monkeypatch.delenv("CONSENT_MODE", raising=False)
    client = flask_app.app.test_client()

    resp = client.get("/prototype/widget/ROG")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "CCM19-Adapter aktiv" in html
    assert 'id="btn-grant"' not in html
    assert '<script src="https://s3.tradingview.com' not in html
    assert "<iframe" not in html


def test_ap2_screener_and_dividends_strip_unlicensed_data_in_strict_mode(monkeypatch):
    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    client = flask_app.app.test_client()

    # /api/screener
    r_scr = client.get("/api/screener")
    assert r_scr.status_code == 200
    scr_data = r_scr.get_json()
    assert scr_data["rights_mode"] == "strict"
    assert len(scr_data["stocks"]) > 0
    for row in scr_data["stocks"][:25]:
        assert row["kgv"] is None
        assert row["div_yield"] is None
        assert row["mcap"] is None
        assert row["mcap_usd"] is None

    # /api/dividenden-kalender
    r_div = client.get("/api/dividenden-kalender")
    assert r_div.status_code == 200
    div_data = r_div.get_json()
    assert div_data["stocks"] == []

    # /api/calculate-dividend must return null (not fake 0.0) in strict mode
    r_calc = client.get("/api/calculate-dividend?ticker=AAPL&amount=1000")
    assert r_calc.status_code == 200
    calc_data = r_calc.get_json()
    assert calc_data["rights_restricted"] is True
    assert calc_data["yield"] is None
    assert calc_data["price"] is None
    assert calc_data["annual"] is None
    assert calc_data["monthly"] is None

    # /api/search-all & /search
    r_sa = client.get("/api/search-all")
    assert r_sa.status_code == 200
    sa_data = r_sa.get_json()
    assert sa_data["rights_mode"] == "strict"
    assert all(s["div_yield"] is None for s in sa_data["stocks"][:20])

    r_s = client.get("/search?q=AAPL")
    assert r_s.status_code == 200
    s_data = r_s.get_json()
    assert all(s["div_yield"] is None for s in s_data)


def test_ap3_symbol_mapping_full_matrix_and_fail_closed():
    cases = [
        ({"Symbol": "ROG", "resolved_exchange": "NYQ", "Währung": "USD"}, "VERIFIED", "NYSE:ROG", "nyse.com"),
        ({"Symbol": "ROG.SW", "resolved_exchange": "", "Währung": "CHF"}, "VERIFIED", "SIX:ROG", "six-group.com"),
        ({"Symbol": "RCI.B.TO", "resolved_exchange": "", "Währung": "CAD"}, "VERIFIED", "TSX:RCI.B", "money.tmx.com"),
        ({"Symbol": "MDA.TO", "resolved_exchange": "TOR", "Währung": "CAD"}, "VERIFIED", "TSX:MDA", "money.tmx.com"),
        ({"Symbol": "ASML", "resolved_exchange": "NMS", "Währung": "USD"}, "VERIFIED", "NASDAQ:ASML", "nasdaq.com"),
        ({"Symbol": "ASML.AS", "resolved_exchange": "", "Währung": "EUR"}, "VERIFIED", "EURONEXT:ASML", "euronext.com"),
        ({"Symbol": "SIE.DE", "resolved_exchange": "", "Währung": "EUR"}, "VERIFIED", "XETR:SIE", "boerse-frankfurt.de"),
        ({"Symbol": "AZN.L", "resolved_exchange": "", "Währung": "GBp"}, "VERIFIED", "LSE:AZN", "londonstockexchange.com"),
        ({"Symbol": "UNKNOWN_XYZ", "resolved_exchange": "", "Währung": "USD"}, "UNRESOLVED_EXCHANGE", None, None),
    ]
    for row, exp_status, exp_tv, exp_link_substr in cases:
        m = resolve_instrument_mapping(row)
        assert m["mapping_status"] == exp_status
        assert m["tv_symbol"] == exp_tv
        if exp_link_substr is None:
            assert m["deep_link_url"] is None
        else:
            assert exp_link_substr in (m["deep_link_url"] or "")


def test_ap4_strict_logo_protection_preserves_monogram_fallback(monkeypatch):
    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    badge = core.load_and_fit_logo("AAPL", company_name="Apple Inc.", max_w=120, max_h=80)
    assert badge.mode == "RGBA"
    assert badge.size[0] <= 120 and badge.size[1] <= 80
