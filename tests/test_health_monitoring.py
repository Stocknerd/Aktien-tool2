"""Tests for AP8 trading-day-aware /health/data and protected /health/internal endpoints."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src.data_pipeline.schema import CANONICAL_COLUMNS
from src.health_status import compute_data_health


def _make_csv(path: Path, dates: list[str], prices: list[float]) -> None:
    rows = []
    for i, (d, px) in enumerate(zip(dates, prices)):
        r = {c: None for c in CANONICAL_COLUMNS}
        r.update({"Symbol": f"T{i}", "valid_yahoo_ticker": f"T{i}", "Current Price": px, "Abfragedatum": d})
        rows.append(r)
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8-sig")


def test_health_data_ignores_fresh_file_mtime_for_old_data(tmp_path: Path):
    csv_p = tmp_path / "stock_data.csv"
    _make_csv(csv_p, ["2026-10-27", "2026-10-27"], [100.0, 200.0])
    # File was JUST written (mtime=now), but content date is 55 days old!
    payload, code = compute_data_health(csv_p, now_utc=datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc))
    assert code == 207
    assert payload["status"] == "stale"
    assert payload["days_old"] == 55.0
    assert payload["trading_days_old"] >= 30


def test_health_data_reports_ok_on_fresh_weekend_aligned_data(tmp_path: Path):
    csv_p = tmp_path / "stock_data.csv"
    # Friday 2026-12-18 checked on Monday 2026-12-21 morning -> 1 weekday elapsed
    _make_csv(csv_p, ["2026-12-18", "2026-12-18"], [100.0, 200.0])
    payload, code = compute_data_health(csv_p, now_utc=datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc))
    assert code == 200
    assert payload["status"] == "ok"
    assert payload["trading_days_old"] == 1


def test_health_data_fail_on_empty_csv(tmp_path: Path):
    csv_p = tmp_path / "stock_data.csv"
    pd.DataFrame(columns=CANONICAL_COLUMNS).to_csv(csv_p, index=False)
    payload, code = compute_data_health(csv_p)
    assert code == 503
    assert payload["status"] == "fail"


def test_health_internal_requires_token(monkeypatch):
    monkeypatch.setenv("INTERNAL_HEALTH_TOKEN", "secret-test-token-123")
    import app as app_mod
    app_mod.app.config["TESTING"] = True
    c = app_mod.app.test_client()
    assert c.get("/health/internal").status_code == 401
    assert c.get("/health/internal", headers={"X-Internal-Health-Token": "wrong"}).status_code == 401
    r = c.get("/health/internal", headers={"X-Internal-Health-Token": "secret-test-token-123"})
    assert r.status_code in (200, 207, 503)
    body = r.get_json()
    assert "status" in body and "quota_utilization" in body
