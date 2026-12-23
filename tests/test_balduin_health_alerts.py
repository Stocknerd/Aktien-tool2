"""Synthetic alert, dedupe, recovery, and zero-secrets tests for Balduin monitoring (AP7)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

from src.health_status import compute_data_health, compute_internal_health


def _eval_balduin_alerts(internal_payload: Dict[str, Any], *, prev_active_keys: set[str]) -> Dict[str, Any]:
    """Evaluate read-only alert rules with deduplication and recovery tracking."""
    alerts: List[Dict[str, str]] = []
    disk = internal_payload.get("disk", {})
    disk_pct = float(disk.get("used_pct") or 0.0)
    if disk_pct >= 90.0:
        alerts.append({"key": "disk_crit", "severity": "CRITICAL", "msg": f"Disk {disk_pct}% >= 90%"})
    elif disk_pct >= 80.0:
        alerts.append({"key": "disk_warn", "severity": "WARN", "msg": f"Disk {disk_pct}% >= 80%"})

    quota_pct = float(internal_payload.get("quota_utilization_pct") or 0.0)
    if quota_pct >= 100.0:
        alerts.append({"key": "quota_stop", "severity": "CRITICAL", "msg": "Quota 100% hard stop"})
    elif quota_pct >= 80.0:
        alerts.append({"key": "quota_warn", "severity": "WARN", "msg": f"Quota {quota_pct}% >= 80%"})

    if internal_payload.get("status") in {"stale", "fail"}:
        alerts.append({"key": "data_stale_or_fail", "severity": "CRITICAL", "msg": f"Status {internal_payload.get('status')}"})

    if int(internal_payload.get("rights_hold_rows") or 0) > 0:
        alerts.append({"key": "rights_hold_active", "severity": "INFO", "msg": "G6 rights HOLD active"})

    cur_keys = {a["key"] for a in alerts}
    new_alerts = [a for a in alerts if a["key"] not in prev_active_keys]
    recovered_keys = sorted(prev_active_keys - cur_keys)
    return {
        "active_keys": cur_keys,
        "new_alerts": new_alerts,
        "recovered_keys": recovered_keys,
    }


def test_public_and_internal_health_include_product_and_rights_hold_counts(tmp_path: Path):
    csv_path = tmp_path / "stock_data.csv"
    pd.DataFrame(
        [
            {"Symbol": "AAPL", "valid_yahoo_ticker": "AAPL", "Current Price": 225.0, "Abfragedatum": "2026-12-22", "Datenquelle": "Yahoo Finance"},
            {"Symbol": "MSFT", "valid_yahoo_ticker": "MSFT", "Current Price": None, "Abfragedatum": "2026-12-22", "Datenquelle": "SEC EDGAR"},
        ]
    ).to_csv(csv_path, index=False)

    pub_payload, pub_code = compute_data_health(csv_path=csv_path)
    assert pub_code in (200, 207)
    assert pub_payload["product"] == "aktientool"
    assert pub_payload["rights_hold_rows"] == 1
    assert "stock_data.csv" not in json.dumps(pub_payload)

    internal_payload, internal_code = compute_internal_health(csv_path=csv_path)
    assert internal_code in (200, 207)
    assert internal_payload["product"] == "aktientool"
    assert "quota_utilization" in internal_payload
    assert "lkg_sha256" in internal_payload


def test_balduin_alert_dedupe_and_recovery_transition():
    # First trigger: disk 85% + quota 85% -> 2 new alerts
    p1 = {"status": "ok", "disk": {"used_pct": 85.0}, "quota_utilization_pct": 85.0, "rights_hold_rows": 0}
    r1 = _eval_balduin_alerts(p1, prev_active_keys=set())
    assert {a["key"] for a in r1["new_alerts"]} == {"disk_warn", "quota_warn"}
    assert r1["recovered_keys"] == []

    # Second poll with identical state: deduplicated (0 new alerts)
    r2 = _eval_balduin_alerts(p1, prev_active_keys=r1["active_keys"])
    assert r2["new_alerts"] == []
    assert r2["recovered_keys"] == []

    # Third poll after recovery: disk 65%, quota 20% -> both recovered
    p3 = {"status": "ok", "disk": {"used_pct": 65.0}, "quota_utilization_pct": 20.0, "rights_hold_rows": 0}
    r3 = _eval_balduin_alerts(p3, prev_active_keys=r2["active_keys"])
    assert r3["new_alerts"] == []
    assert r3["recovered_keys"] == ["disk_warn", "quota_warn"]
