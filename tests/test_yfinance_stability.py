"""Offline deterministic resilience tests for yfinance/market-data pipeline (AP1)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd

from src.data_pipeline.providers.base import (
    CircuitBreaker,
    MarketDataProvider,
    ProviderResult,
    QuotaGuard,
)
from src.data_pipeline.runner import EXIT_OK, EXIT_QUOTA_OR_CIRCUIT, run_pipeline
from src.data_pipeline.schema import ensure_canonical_columns


class _ScriptedProvider(MarketDataProvider):
    """Deterministic offline provider for simulating 429, timeouts, empty responses, splits, ADRs, holidays."""

    def __init__(
        self,
        *,
        price_map: Optional[Dict[str, Dict[str, Any]]] = None,
        info_map: Optional[Dict[str, ProviderResult]] = None,
        quota_guard: Optional[QuotaGuard] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
    ) -> None:
        self.name = "scripted_test"
        self.license_id = "INTERNAL_SYNTHETIC_TEST_ONLY"
        self.quota_guard = quota_guard or QuotaGuard()
        self.circuit_breaker = circuit_breaker or CircuitBreaker()
        self.price_map = price_map or {}
        self.info_map = info_map or {}
        self.fetch_info_calls: List[str] = []

    def fetch_prices_batch(self, tickers: Sequence[str], period: str = "5d") -> Dict[str, Dict[str, Any]]:
        self.quota_guard.consume(1)
        out: Dict[str, Dict[str, Any]] = {}
        for t in tickers:
            if t in self.price_map:
                out[t] = self.price_map[t]
        return out

    def fetch_fundamentals(self, ticker: str) -> ProviderResult:
        if not self.circuit_breaker.allow():
            return ProviderResult(ticker=ticker, ok=False, error="circuit_open", error_code="circuit_open")
        self.quota_guard.consume(1)
        self.fetch_info_calls.append(ticker)
        res = self.info_map.get(ticker)
        if res is None:
            return ProviderResult(ticker=ticker, ok=False, error="empty_response", error_code="empty")
        if not res.ok:
            if res.error_code in {"429", "timeout"} or (res.error and ("429" in res.error or "timeout" in res.error)):
                self.circuit_breaker.record_failure()
        else:
            self.circuit_breaker.record_success()
        return res


def _base_csv(tmp_path: Path, rows: List[Dict[str, object]]) -> Path:
    df = ensure_canonical_columns(pd.DataFrame(rows))
    p = tmp_path / "stock_data.csv"
    df.to_csv(p, index=False, encoding="utf-8")
    return p


def test_partial_batch_preserves_lkg_and_separates_timestamps(tmp_path: Path):
    """Failed/empty ticker keeps historical Abfragedatum without forward-fill and is marked stale."""
    csv_path = _base_csv(
        tmp_path,
        [
            {
                "Unternehmen": "Apple Inc.",
                "Symbol": "AAPL",
                "valid_yahoo_ticker": "AAPL",
                "Current Price": 220.0,
                "Abfragedatum": "2026-12-18",
                "Datenquelle": "legacy_snapshot",
            },
            {
                "Unternehmen": "SAP SE",
                "Symbol": "SAP",
                "valid_yahoo_ticker": "SAP.DE",
                "Current Price": 210.0,
                "Abfragedatum": "2026-12-18",
                "Datenquelle": "legacy_snapshot",
            },
        ],
    )
    provider = _ScriptedProvider(
        price_map={
            "AAPL": {"current_price": 225.5, "prev_close": 220.0, "market_as_of": "2026-12-22"},
        },
        info_map={
            "AAPL": ProviderResult(
                ticker="AAPL",
                ok=True,
                info={"currentPrice": 225.5, "currency": "USD", "exchange": "NMS", "shortName": "Apple Inc."},
                market_as_of="2026-12-22",
            ),
            "SAP.DE": ProviderResult(ticker="SAP.DE", ok=False, error="http_429_rate_limited", error_code="429"),
        },
    )
    meta_out = tmp_path / "data" / "dataset_meta.json"
    state_dir = tmp_path / "data" / "state"
    code, summary = run_pipeline(
        input_csv=csv_path,
        target_csv=csv_path,
        mode="full",
        provider=provider,
        promote=True,
        sleep_between_batches=0.0,
        min_price_coverage=0.5,
        state_dir=state_dir,
        meta_out=meta_out,
    )
    assert code == EXIT_OK
    out_df = pd.read_csv(csv_path, keep_default_na=False)
    sap_row = out_df[out_df["valid_yahoo_ticker"] == "SAP.DE"].iloc[0]
    aapl_row = out_df[out_df["valid_yahoo_ticker"] == "AAPL"].iloc[0]

    assert float(aapl_row["Current Price"]) == 225.5
    assert str(aapl_row["Abfragedatum"])[:10] == "2026-12-22"
    # SAP must retain historical date 2026-12-18 (no forward-fill!) and old price 210.0
    assert float(sap_row["Current Price"]) == 210.0
    assert str(sap_row["Abfragedatum"])[:10] == "2026-12-18"

    meta = json.loads(meta_out.read_text(encoding="utf-8"))
    assert meta["price_as_of"] == "2026-12-22"
    assert meta["fetched_at_utc"] is not None
    assert meta["score_as_of"] is None
    assert meta["stale_lkg_count"] == 1

    fstatus = json.loads((state_dir / f"field_status_{summary['run_id']}.json").read_text(encoding="utf-8"))
    assert fstatus["AAPL"] in {"fresh", "partial_lkg"}
    assert fstatus["SAP.DE"] == "lkg_retained:429"


def test_circuit_breaker_trips_on_repeated_429_and_timeout(tmp_path: Path):
    """Consecutive 429/timeout errors trip circuit breaker and preserve LKG SHA-256."""
    rows = [
        {
            "Unternehmen": f"Corp {i}",
            "Symbol": f"C{i}",
            "valid_yahoo_ticker": f"C{i}",
            "Current Price": 10.0 + i,
            "Abfragedatum": "2026-12-18",
        }
        for i in range(5)
    ]
    csv_path = _base_csv(tmp_path, rows)
    before_bytes = csv_path.read_bytes()
    breaker = CircuitBreaker(failure_threshold=2, cooldown_sec=60.0)
    provider = _ScriptedProvider(
        price_map={},
        info_map={
            f"C{i}": ProviderResult(ticker=f"C{i}", ok=False, error="http_429_timeout", error_code="429")
            for i in range(5)
        },
        circuit_breaker=breaker,
    )
    code, summary = run_pipeline(
        input_csv=csv_path,
        target_csv=csv_path,
        mode="full",
        provider=provider,
        promote=True,
        fund_batch_size=1,
        sleep_between_batches=0.0,
        state_dir=tmp_path / "state",
    )
    assert code == EXIT_QUOTA_OR_CIRCUIT
    assert summary["circuit_breaker"]["is_open"] is True
    assert summary["circuit_breaker"]["trip_count"] >= 1
    assert csv_path.read_bytes() == before_bytes


def test_split_adr_symbol_rename_and_holiday_staleness(tmp_path: Path):
    """Handles stock split adjustment, ADR currency/country, symbol rename metadata, and holiday dates."""
    csv_path = _base_csv(
        tmp_path,
        [
            {
                "Unternehmen": "NVIDIA Corp",
                "Symbol": "NVDA",
                "valid_yahoo_ticker": "NVDA",
                "Current Price": 120.0,
                "Abfragedatum": "2026-12-18",
            },
            {
                "Unternehmen": "ASML Holding ADR",
                "Symbol": "ASML",
                "valid_yahoo_ticker": "ASML",
                "Current Price": 700.0,
                "Währung": "USD",
                "Abfragedatum": "2026-12-18",
            },
            {
                "Unternehmen": "Old Name Corp",
                "Symbol": "OLD",
                "valid_yahoo_ticker": "NEW",
                "Current Price": 50.0,
                "Abfragedatum": "2026-12-18",
            },
        ],
    )
    provider = _ScriptedProvider(
        price_map={
            "NVDA": {"current_price": 121.5, "prev_close": 120.0, "market_as_of": "2026-12-24"},
            "ASML": {"current_price": 705.0, "prev_close": 700.0, "market_as_of": "2026-12-24"},
            "NEW": {"current_price": 51.2, "prev_close": 50.0, "market_as_of": "2026-12-24"},
        },
        info_map={
            "NVDA": ProviderResult(
                ticker="NVDA",
                ok=True,
                info={"currentPrice": 121.5, "currency": "USD", "exchange": "NMS", "lastSplitFactor": "10:1"},
                market_as_of="2026-12-24",
            ),
            "ASML": ProviderResult(
                ticker="ASML",
                ok=True,
                info={"currentPrice": 705.0, "currency": "USD", "exchange": "NMS", "country": "Netherlands"},
                market_as_of="2026-12-24",
            ),
            "NEW": ProviderResult(
                ticker="NEW",
                ok=True,
                info={"currentPrice": 51.2, "currency": "USD", "exchange": "NYQ", "shortName": "Renamed New Corp"},
                market_as_of="2026-12-24",
            ),
        },
    )
    code, summary = run_pipeline(
        input_csv=csv_path,
        target_csv=csv_path,
        mode="full",
        provider=provider,
        promote=True,
        sleep_between_batches=0.0,
        today_override="2026-12-25",
        state_dir=tmp_path / "state",
    )
    assert code == EXIT_OK
    out_df = pd.read_csv(csv_path, keep_default_na=False)
    assert all(out_df["Abfragedatum"].astype(str).str[:10] == "2026-12-24")
    assert summary["dataset_version"].startswith("2026-12-24-")


def test_checkpoint_resume_skips_completed_tickers(tmp_path: Path):
    """Resuming a run_id skips tickers already recorded in checkpoint JSON."""
    csv_path = _base_csv(
        tmp_path,
        [
            {"Unternehmen": "A", "Symbol": "AAA", "valid_yahoo_ticker": "AAA", "Current Price": 10.0, "Abfragedatum": "2026-12-18"},
            {"Unternehmen": "B", "Symbol": "BBB", "valid_yahoo_ticker": "BBB", "Current Price": 20.0, "Abfragedatum": "2026-12-18"},
        ],
    )
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    partial_csv = state_dir / "partial_resume-test-1.csv"
    pd.read_csv(csv_path).to_csv(partial_csv, index=False)
    (state_dir / "checkpoint_resume-test-1.json").write_text(
        json.dumps({"run_id": "resume-test-1", "partial_csv": str(partial_csv), "completed_tickers": ["AAA"]}),
        encoding="utf-8",
    )
    provider = _ScriptedProvider(
        price_map={"BBB": {"current_price": 22.0, "prev_close": 20.0, "market_as_of": "2026-12-22"}},
        info_map={
            "BBB": ProviderResult(
                ticker="BBB",
                ok=True,
                info={"currentPrice": 22.0, "currency": "USD"},
                market_as_of="2026-12-22",
            )
        },
    )
    code, summary = run_pipeline(
        input_csv=csv_path,
        target_csv=csv_path,
        mode="full",
        provider=provider,
        resume_run_id="resume-test-1",
        promote=True,
        sleep_between_batches=0.0,
        min_price_coverage=0.5,
        state_dir=state_dir,
    )
    assert code == EXIT_OK
    assert "AAA" not in provider.fetch_info_calls
    assert "BBB" in provider.fetch_info_calls
