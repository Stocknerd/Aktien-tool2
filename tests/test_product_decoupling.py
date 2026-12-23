"""Decoupling & optional versioned read-only contract tests (AP5)."""

from __future__ import annotations

import app as flask_app


def test_aktientool_operates_independently_without_100x_or_n8n():
    """Aktientool core routes work without any 100X or n8n runtime dependency."""
    client = flask_app.app.test_client()
    r_home = client.get("/")
    assert r_home.status_code == 200

    r_health = client.get("/health/data")
    assert r_health.status_code in (200, 207, 503)

    r_api = client.get("/api/v1/public/instrument/AAPL")
    assert r_api.status_code == 200
    body = r_api.get_json()
    assert body["schema_version"] == "1.0"
    assert body["product"] == "aktientool"
    assert body["ticker"] == "AAPL"
    assert body["rights_flag"] == "HOLD_STRIPPED"
    assert body["status"] == "rights_hold_neutral_only"
    assert body["data"]["Current Price"] is None
    assert "100x_rank" not in body["data"]
    assert "100x_score" not in body["data"]


def test_public_contract_returns_404_stub_for_unknown_ticker():
    client = flask_app.app.test_client()
    r_missing = client.get("/api/v1/public/instrument/NONEXISTENT_XYZ_999")
    assert r_missing.status_code == 404
    body = r_missing.get_json()
    assert body["status"] == "not_found"
    assert body["fallback"]["mode"] == "neutral_stub"


def test_mock_100x_consumer_degrades_gracefully_on_aktientool_outage():
    """Simulated 100X consumer keeps operating independently if Aktientool returns 503 or times out."""

    def fetch_from_aktientool(transport_fn, ticker: str):
        try:
            resp = transport_fn(ticker, timeout_ms=1500)
            if resp["status_code"] != 200:
                return {"ticker": ticker, "status": "fallback_local_master", "price": None}
            return resp["json"]
        except TimeoutError:
            return {"ticker": ticker, "status": "fallback_timeout", "price": None}

    res_503 = fetch_from_aktientool(lambda t, timeout_ms: {"status_code": 503, "json": {}}, "AAPL")
    assert res_503["status"] == "fallback_local_master"

    def _raise_timeout(t, timeout_ms):
        raise TimeoutError("simulated timeout")

    res_to = fetch_from_aktientool(_raise_timeout, "MDA.TO")
    assert res_to["status"] == "fallback_timeout"
