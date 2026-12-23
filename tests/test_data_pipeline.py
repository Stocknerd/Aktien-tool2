"""Deterministic unit & integration tests for AP1 canonical data pipeline (zero live API calls)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from src.data_pipeline.cache_invalidation import invalidate_generated_cache_for_tickers
from src.data_pipeline.locking import FileLock, LockBusyError
from src.data_pipeline.providers.base import (
    CircuitBreaker,
    MarketDataProvider,
    ProviderResult,
    QuotaExceededError,
    QuotaGuard,
)
from src.data_pipeline.quality_gate import validate_candidate_dataframe
from src.data_pipeline.runner import (
    EXIT_ERROR,
    EXIT_LOCK_BUSY,
    EXIT_OK,
    EXIT_QUALITY_GATE_FAILED,
    EXIT_QUOTA_OR_CIRCUIT,
    merge_shard_candidates,
    run_pipeline,
)
from src.data_pipeline.schema import (
    CANONICAL_COLUMNS,
    infer_dividend_frequency,
    infer_region,
    normalize_company_row,
    normalize_dividend_yield,
)


class _FakeProvider(MarketDataProvider):
    name = "FakeProvider"

    def __init__(self, prices=None, infos=None, fail_map=None):
        self.prices = prices or {}
        self.infos = infos or {}
        self.fail_map = fail_map or {}
        self.quota_guard = None
        self.circuit_breaker = None

    def fetch_prices_batch(self, tickers, period="5d"):
        self.quota_guard.consume(1)
        return {t: self.prices[t] for t in tickers if t in self.prices}

    def fetch_fundamentals(self, ticker):
        self.quota_guard.consume(1)
        if ticker in self.fail_map:
            code = self.fail_map[ticker]
            self.circuit_breaker.record_failure(is_systemic=(code in {"429", "5xx"}))
            return ProviderResult(ticker=ticker, ok=False, error=f"err {code}", error_code=code)
        info = self.infos.get(ticker)
        if info is None:
            return ProviderResult(ticker=ticker, ok=False, error="not found", error_code="404")
        self.circuit_breaker.record_success()
        return ProviderResult(
            ticker=ticker,
            ok=True,
            info=info,
            dividend_dates=["2026-02-10", "2026-05-10", "2026-08-10", "2026-11-10"] if info.get("dividendRate") else None,
            market_as_of="2026-12-18",
        )


def _seed_files(tmp_path: Path):
    inp = tmp_path / "ticker_resolved.csv"
    tgt = tmp_path / "stock_data.csv"
    rows = [
        {"Symbol": "AAPL", "Security": "Apple Inc.", "GICS Sector": "IT", "valid_yahoo_ticker": "AAPL", "resolved_name": "Apple Inc.", "resolved_exchange": "NMS", "resolved_score": 1.0, "SourceIndex": "SP500", "Sektor": "Technology"},
        {"Symbol": "NESN", "Security": "Nestle SA", "GICS Sector": "Staples", "valid_yahoo_ticker": "NESN.SW", "resolved_name": "Nestle", "resolved_exchange": "EBS", "resolved_score": 1.0, "SourceIndex": "SMI", "Sektor": "Consumer Defensive"},
        {"Symbol": "LOSS", "Security": "Loss Corp", "GICS Sector": "Tech", "valid_yahoo_ticker": "LOSS", "resolved_name": "Loss Corp", "resolved_exchange": "NMS", "resolved_score": 1.0, "SourceIndex": "GLOBAL_EXTENDED", "Sektor": "Technology"},
    ]
    pd.DataFrame(rows).to_csv(inp, index=False, encoding="utf-8-sig")
    sd_rows = []
    for r in rows:
        d = {c: None for c in CANONICAL_COLUMNS}
        d.update(r)
        d.update({"Current Price": 100.0, "Vortagesschlusskurs": 99.0, "Abfragedatum": "2026-10-27", "Datenquelle": "Yahoo Finance", "Marktkapitalisierung": 1e9})
        sd_rows.append(d)
    pd.DataFrame(sd_rows).to_csv(tgt, index=False, encoding="utf-8-sig")
    return inp, tgt


def test_region_and_currency_normalization():
    assert infer_region("NESN.SW", country="Switzerland", provider_region="US") == "CH"
    assert infer_region("SAP.DE", provider_region="US") == "DE"
    assert infer_region("MDA.TO", provider_region="US") == "CA"
    assert infer_region("AZN.L", provider_region="US") == "GB"
    assert infer_region("AAPL", country="United States") == "US"


def test_dividend_yield_gbp_and_100x_unit_correction():
    # GBp price 1000p (= £10), dividendRate £0.40 => 4.0%
    assert normalize_dividend_yield(0.04, 0.40, 1000.0, currency="GBp") == 4.0
    # 100x inflated raw yield (370 vs ~3.7%) -> corrected
    assert normalize_dividend_yield(370.0, 3.70, 100.0, currency="USD") == 3.7
    # Missing -> None (never 0)
    assert normalize_dividend_yield(None, None, 100.0, currency="USD") is None


def test_dividend_frequency_inference():
    assert infer_dividend_frequency(["2026-01-15", "2026-04-15", "2026-07-15", "2026-10-15"]) == "Quarterly"
    assert infer_dividend_frequency(["2025-05-01", "2026-05-01"]) == "Annual"
    assert infer_dividend_frequency(["2026-03-01", "2026-09-01"]) == "Semi-Annual"
    assert infer_dividend_frequency([]) is None


def test_loss_making_company_kgv_is_na_not_negative_or_zero():
    mapped = normalize_company_row(
        {"currentPrice": 10.0, "trailingPE": -12.5, "forwardPE": 0.0, "profitMargins": -0.4, "currency": "USD"},
        yahoo_ticker="LOSS",
    )
    assert mapped["KGV"] is None
    assert mapped["Forward PE"] is None
    assert mapped["Nettomarge"] == -0.4


def test_partial_provider_failure_preserves_lkg_and_atomic_promote(tmp_path):
    inp, tgt = _seed_files(tmp_path)
    prov = _FakeProvider(
        prices={"AAPL": {"current_price": 250.0, "prev_close": 248.0, "market_as_of": "2026-12-18"}},
        infos={
            "AAPL": {"currentPrice": 250.0, "previousClose": 248.0, "currency": "USD", "trailingPE": 35.0, "dividendRate": 1.0, "dividendYield": 0.40},
            "NESN.SW": {"currentPrice": 85.0, "currency": "CHF", "country": "Switzerland"},
        },
        fail_map={"LOSS": "5xx"},
    )
    code, summary = run_pipeline(
        input_csv=inp, target_csv=tgt, mode="full", provider=prov,
        promote=True, min_price_coverage=0.90, min_updated_ratio=0.50,
        state_dir=tmp_path / "state", meta_out=tmp_path / "meta.json", run_log_path=tmp_path / "log.jsonl",
        sleep_between_batches=0.0,
    )
    assert code == EXIT_OK
    assert summary["status"] == "degraded_partial"
    df = pd.read_csv(tgt, low_memory=False)
    aapl = df[df["valid_yahoo_ticker"] == "AAPL"].iloc[0]
    loss = df[df["valid_yahoo_ticker"] == "LOSS"].iloc[0]
    assert aapl["Current Price"] == 250.0
    assert aapl["Dividenden-Frequenz"] == "Quarterly"
    assert aapl["Abfragedatum"] == "2026-12-18"
    # LOSS failed -> retained LKG price 100.0 & old date 2026-10-27
    assert loss["Current Price"] == 100.0
    assert loss["Abfragedatum"] == "2026-10-27"
    assert (tmp_path / "meta.json").exists()


def test_total_outage_fails_quality_gate_and_keeps_lkg(tmp_path):
    inp, tgt = _seed_files(tmp_path)
    before_bytes = tgt.read_bytes()
    prov = _FakeProvider(fail_map={"AAPL": "429", "NESN.SW": "429", "LOSS": "429"})
    code, summary = run_pipeline(
        input_csv=inp, target_csv=tgt, mode="full", provider=prov,
        promote=True, min_updated_ratio=0.50,
        state_dir=tmp_path / "state", meta_out=tmp_path / "meta.json", run_log_path=tmp_path / "log.jsonl",
        sleep_between_batches=0.0,
    )
    assert code == EXIT_QUALITY_GATE_FAILED
    assert tgt.read_bytes() == before_bytes


def test_concurrent_lock_prevents_double_run(tmp_path):
    inp, tgt = _seed_files(tmp_path)
    lp = tmp_path / "update.lock"
    with FileLock(lp, run_id="holder"):
        code, summary = run_pipeline(
            input_csv=inp, target_csv=tgt, mode="prices", lock_path=lp,
            state_dir=tmp_path / "state", run_log_path=tmp_path / "log.jsonl",
        )
    assert code == EXIT_LOCK_BUSY
    with FileLock(lp, run_id="second"):
        pass  # Cleanly released


def test_quota_guard_hard_stop(tmp_path):
    inp, tgt = _seed_files(tmp_path)
    prov = _FakeProvider(
        prices={"AAPL": {"current_price": 250.0, "prev_close": 248.0, "market_as_of": "2026-12-18"}},
        infos={"AAPL": {"currentPrice": 250.0}},
    )
    code, summary = run_pipeline(
        input_csv=inp, target_csv=tgt, mode="full", provider=prov,
        max_requests=1, promote=True,
        state_dir=tmp_path / "state", meta_out=tmp_path / "meta.json", run_log_path=tmp_path / "log.jsonl",
    )
    assert code == EXIT_QUOTA_OR_CIRCUIT


def test_corrupt_or_empty_input_fails_safely(tmp_path):
    _, tgt = _seed_files(tmp_path)
    before = tgt.read_bytes()
    bad = tmp_path / "bad.csv"
    bad.write_text("", encoding="utf-8")
    code, _ = run_pipeline(input_csv=bad, target_csv=tgt, mode="prices", promote=True, state_dir=tmp_path / "state")
    assert code == EXIT_ERROR
    assert tgt.read_bytes() == before


def test_selective_cache_invalidation_only_touches_updated_tickers(tmp_path):
    gdir = tmp_path / "generated"
    gdir.mkdir()
    (gdir / "cache_AAPL_20261218.png").write_bytes(b"png")
    (gdir / "cache_AAPL_20261218.json").write_text("{}", encoding="utf-8")
    (gdir / "cache_MSFT_20261218.png").write_bytes(b"png")
    removed = invalidate_generated_cache_for_tickers(gdir, ["AAPL"])
    assert removed == ["cache_AAPL_20261218.json", "cache_AAPL_20261218.png"]
    assert (gdir / "cache_MSFT_20261218.png").exists()


def test_shard_merge_atomically_combines_newer_rows(tmp_path):
    inp, tgt = _seed_files(tmp_path)
    df = pd.read_csv(tgt, low_memory=False)
    s0 = tmp_path / "s0.csv"
    s1 = tmp_path / "s1.csv"
    d0 = df.copy()
    d0.loc[d0["valid_yahoo_ticker"] == "AAPL", ["Current Price", "Abfragedatum"]] = [333.0, "2026-12-20"]
    d0.to_csv(s0, index=False, encoding="utf-8-sig")
    d1 = df.copy()
    d1.loc[d1["valid_yahoo_ticker"] == "NESN.SW", ["Current Price", "Abfragedatum"]] = [88.0, "2026-12-21"]
    d1.to_csv(s1, index=False, encoding="utf-8-sig")
    out = tmp_path / "merged.csv"
    code, qg = merge_shard_candidates(tgt, [s0, s1], out, min_price_coverage=0.90)
    assert code == EXIT_OK and qg.passed
    m = pd.read_csv(out, low_memory=False)
    assert float(m[m["valid_yahoo_ticker"] == "AAPL"].iloc[0]["Current Price"]) == 333.0
    assert float(m[m["valid_yahoo_ticker"] == "NESN.SW"].iloc[0]["Current Price"]) == 88.0


def test_quality_gate_rejects_duplicates_and_negative_kgv():
    df = pd.DataFrame([{c: None for c in CANONICAL_COLUMNS}])
    df.loc[0, ["Symbol", "valid_yahoo_ticker", "Current Price", "KGV"]] = ["A", "A", 10.0, -5.0]
    df = pd.concat([df, df], ignore_index=True)
    res = validate_candidate_dataframe(df, baseline_row_count=2)
    assert not res.passed
    assert not res.checks["no_duplicate_tickers"]
    assert not res.checks["no_nonpositive_kgv"]


def test_literal_nan_ticker_survives_pipeline_roundtrip(tmp_path):
    """Real tickers like NYSE 'NAN' must NEVER be coerced to float NaN by pandas.read_csv."""
    from src.data_pipeline.runner import _read_market_csv

    inp = tmp_path / "ticker_resolved.csv"
    tgt = tmp_path / "stock_data.csv"
    rows = [
        {"Symbol": "AAPL", "Security": "Apple Inc.", "GICS Sector": "IT", "valid_yahoo_ticker": "AAPL", "resolved_name": "Apple Inc.", "resolved_exchange": "NMS", "resolved_score": 1.0, "SourceIndex": "SP500", "Sektor": "Technology"},
        {"Symbol": "NAN", "Security": "Nuveen NY Muni", "GICS Sector": "Fin", "valid_yahoo_ticker": "NAN", "resolved_name": "Nuveen NY Muni", "resolved_exchange": "NYQ", "resolved_score": 1.0, "SourceIndex": "GLOBAL_EXTENDED", "Sektor": "Financial Services"},
    ]
    pd.DataFrame(rows).to_csv(inp, index=False, encoding="utf-8-sig")
    sd_rows = []
    for r in rows:
        d = {c: None for c in CANONICAL_COLUMNS}
        d.update(r)
        d.update({"Current Price": 10.0, "Vortagesschlusskurs": 9.9, "Abfragedatum": "2026-10-27", "Datenquelle": "Yahoo Finance"})
        sd_rows.append(d)
    pd.DataFrame(sd_rows).to_csv(tgt, index=False, encoding="utf-8-sig")

    prov = _FakeProvider(
        prices={
            "AAPL": {"current_price": 250.0, "prev_close": 248.0, "market_as_of": "2026-12-21"},
            "NAN": {"current_price": 9.05, "prev_close": 9.00, "market_as_of": "2026-12-21"},
        },
        infos={},
    )
    code, summary = run_pipeline(
        input_csv=inp, target_csv=tgt, mode="prices", provider=prov,
        promote=True, min_price_coverage=0.99, min_updated_ratio=0.99,
        state_dir=tmp_path / "state", meta_out=tmp_path / "meta.json", run_log_path=tmp_path / "log.jsonl",
        sleep_between_batches=0.0,
    )
    assert code == EXIT_OK
    assert summary["quality_gate"]["checks"]["no_empty_ticker_keys"] is True
    out = _read_market_csv(tgt)
    assert "NAN" in set(out["valid_yahoo_ticker"].dropna().astype(str))
    nan_row = out[out["valid_yahoo_ticker"] == "NAN"].iloc[0]
    assert float(nan_row["Current Price"]) == 9.05
