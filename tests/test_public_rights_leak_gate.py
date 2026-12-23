"""Public rights & 100X leak gate tests across all public surfaces (AP5)."""

from __future__ import annotations

import json

import app as flask_app
import core

FORBIDDEN_LEAKS = (
    "100x_rank",
    "100x_score",
    "R303",
    "HOLD_KANDIDAT",
    "INTERNAL_HEALTH_TOKEN",
    "OPENAI_API_KEY",
    "SECRET_KEY",
    "stock_data.csv",
    "sk-test-dummy-key",
    "private_watchlist_sync",
)


def _assert_no_forbidden_leaks(text: str, surface: str) -> None:
    lowered = text.lower()
    for forbidden in FORBIDDEN_LEAKS:
        assert forbidden.lower() not in lowered, f"Forbidden leak '{forbidden}' on {surface}"


def test_public_endpoints_leak_no_secrets_no_100x_and_strip_unlicensed_quotes(monkeypatch):
    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    monkeypatch.setenv("INTERNAL_HEALTH_TOKEN", "ci-health-token-dummy")
    client = flask_app.app.test_client()

    # 1. Public HTML pages (incl. compare)
    for route in ("/", "/screener", "/compare", "/compare?t1=AAPL&t2=MSFT", "/verzeichnis"):
        resp = client.get(route)
        assert resp.status_code in (200, 301), f"Unexpected status {resp.status_code} on {route}"
        _assert_no_forbidden_leaks(resp.get_data(as_text=True), route)
        _assert_no_forbidden_leaks(resp.headers.get("Location", ""), f"{route}:Location")

    # 2. Search & Screener APIs
    for api_route in ("/api/search-all?q=AAPL", "/api/search-all?q=ROG", "/api/screener"):
        resp = client.get(api_route)
        assert resp.status_code == 200, f"Unexpected status {resp.status_code} on {api_route}"
        _assert_no_forbidden_leaks(resp.get_data(as_text=True), api_route)

    # 3. Public Instrument API (must fail-closed on Yahoo Finance in strict mode)
    for sym in ("AAPL", "ROG"):
        r_inst = client.get(f"/api/v1/public/instrument/{sym}")
        assert r_inst.status_code == 200
        inst_json = r_inst.get_json()
        assert inst_json["rights_flag"] == "HOLD_STRIPPED"
        assert inst_json["data"]["Current Price"] is None
        assert inst_json["data"]["KGV"] is None
        _assert_no_forbidden_leaks(json.dumps(inst_json), f"/api/v1/public/instrument/{sym}")

    # 4. Health endpoints (public /health/data vs auth-guarded /health/internal)
    r_health = client.get("/health/data")
    assert r_health.status_code in (200, 207)
    _assert_no_forbidden_leaks(json.dumps(r_health.get_json()), "/health/data")

    r_internal_unauth = client.get("/health/internal")
    assert r_internal_unauth.status_code in (401, 403)

    # 5. Strict logo fallback on unverified or ambiguous symbols
    badge = core.load_and_fit_logo("AAPL", company_name="Apple Inc.", max_w=120, max_h=80)
    assert badge.mode == "RGBA"
    assert badge.size[0] <= 120 and badge.size[1] <= 80
