"""Yahoo Finance provider (yfinance) with Tier 1 batch prices + Tier 2 throttled fundamentals.

Zero paid APIs, no proxy evasion, honest retry with exponential backoff + jitter + Retry-After,
circuit breaker on systemic 429/5xx bursts, and hard QuotaGuard enforcement.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd
import yfinance as yf

from .base import (
    CircuitBreaker,
    CircuitOpenError,
    MarketDataProvider,
    ProviderResult,
    QuotaGuard,
)

logger = logging.getLogger(__name__)


def _classify_error(exc: Exception) -> tuple[str, bool]:
    """Return (error_code, is_systemic)."""
    msg = str(exc).lower()
    if "429" in msg or "too many requests" in msg or "rate limit" in msg:
        return "429", True
    if "403" in msg or "forbidden" in msg:
        return "403", True
    if "404" in msg or "not found" in msg or "no data found" in msg or "delisted" in msg:
        return "404", False
    if any(code in msg for code in ("500", "502", "503", "504", "bad gateway", "service unavailable")):
        return "5xx", True
    if "timeout" in msg or "timed out" in msg:
        return "timeout", True
    return "error", False


def _extract_retry_after(exc: Exception) -> Optional[float]:
    resp = getattr(exc, "response", None)
    if resp is None:
        return None
    headers = getattr(resp, "headers", None) or {}
    val = headers.get("Retry-After") or headers.get("retry-after")
    if not val:
        return None
    try:
        return max(1.0, min(float(val), 120.0))
    except (TypeError, ValueError):
        return None


class YahooFinanceProvider(MarketDataProvider):
    """Canonical Yahoo Finance provider with two-tier fetch architecture."""

    name = "Yahoo Finance"

    def __init__(
        self,
        *,
        quota_guard: Optional[QuotaGuard] = None,
        circuit_breaker: Optional[CircuitBreaker] = None,
        max_retries: int = 3,
        backoff_base_sec: float = 1.5,
        backoff_cap_sec: float = 45.0,
        jitter_range: tuple[float, float] = (0.15, 0.45),
        timeout_sec: float = 20.0,
        fetch_div_history: bool = True,
    ) -> None:
        self.quota_guard = quota_guard or QuotaGuard(max_requests_per_run=10000)
        self.circuit_breaker = circuit_breaker or CircuitBreaker(failure_threshold=12, cooldown_sec=30.0)
        self.max_retries = max_retries
        self.backoff_base_sec = backoff_base_sec
        self.backoff_cap_sec = backoff_cap_sec
        self.jitter_range = jitter_range
        self.timeout_sec = timeout_sec
        self.fetch_div_history = fetch_div_history
        self._sleep_lock = threading.Lock()
        self._global_cooldown_until = 0.0

    def _wait_if_cooling_down(self) -> None:
        with self._sleep_lock:
            now = time.monotonic()
            remaining = self._global_cooldown_until - now
        if remaining > 0:
            time.sleep(min(remaining, 60.0))

    def _set_global_cooldown(self, seconds: float) -> None:
        with self._sleep_lock:
            target = time.monotonic() + max(1.0, min(seconds, 120.0))
            if target > self._global_cooldown_until:
                self._global_cooldown_until = target

    def fetch_prices_batch(self, tickers: Sequence[str], period: str = "5d") -> Dict[str, Dict[str, Any]]:
        """Tier 1: Fast batch OHLC close + real trading date lookup via yf.download."""
        clean = [str(t).strip() for t in tickers if str(t).strip()]
        if not clean:
            return {}
        if not self.circuit_breaker.allow():
            raise CircuitOpenError("Circuit breaker is open before batch price fetch.")

        self.quota_guard.consume(1)
        out: Dict[str, Dict[str, Any]] = {}
        try:
            data = yf.download(
                tickers=clean if len(clean) > 1 else clean[0],
                period=period,
                interval="1d",
                auto_adjust=False,
                progress=False,
                threads=False,
                group_by="ticker" if len(clean) > 1 else "column",
                timeout=self.timeout_sec,
            )
        except Exception as exc:
            code, systemic = _classify_error(exc)
            self.circuit_breaker.record_failure(is_systemic=systemic)
            logger.warning("Tier-1 batch download failed (%s): %s", code, exc)
            return {}

        if data is None or data.empty:
            return {}

        self.circuit_breaker.record_success()
        if len(clean) == 1:
            t = clean[0]
            rec = self._extract_price_record(data)
            if rec:
                out[t] = rec
            return out

        top_cols = set(data.columns.get_level_values(0)) if isinstance(data.columns, pd.MultiIndex) else set()
        for t in clean:
            if t not in top_cols:
                continue
            sub = data[t]
            rec = self._extract_price_record(sub)
            if rec:
                out[t] = rec
        return out

    @staticmethod
    def _extract_price_record(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
        if df is None or df.empty or "Close" not in df.columns:
            return None
        closes = df["Close"].dropna()
        if closes.empty:
            return None
        latest_val = float(closes.iloc[-1])
        if not pd.notna(latest_val) or latest_val <= 0:
            return None
        prev_val = float(closes.iloc[-2]) if len(closes) >= 2 and float(closes.iloc[-2]) > 0 else latest_val
        latest_ts = closes.index[-1]
        if hasattr(latest_ts, "strftime"):
            as_of = latest_ts.strftime("%Y-%m-%d")
        else:
            as_of = str(latest_ts)[:10]
        return {
            "current_price": round(latest_val, 6),
            "prev_close": round(prev_val, 6),
            "market_as_of": as_of,
        }

    def fetch_fundamentals(self, ticker: str) -> ProviderResult:
        """Tier 2: Throttled single-ticker .info (+ optional dividend dates) fetch."""
        t0 = time.monotonic()
        last_err: Optional[Exception] = None
        last_code: str = "error"

        for attempt in range(1, self.max_retries + 1):
            if not self.circuit_breaker.allow():
                return ProviderResult(
                    ticker=ticker,
                    ok=False,
                    error="circuit_breaker_open",
                    error_code="circuit_open",
                    retries=attempt - 1,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
            self._wait_if_cooling_down()
            self.quota_guard.consume(1)
            try:
                if self.jitter_range[1] > 0:
                    time.sleep(random.uniform(*self.jitter_range))
                tk = yf.Ticker(ticker)
                info = tk.info or {}
                if not isinstance(info, dict) or len(info) == 0:
                    last_code = "empty"
                    last_err = ValueError("Empty info payload")
                    raise last_err

                # Check if Yahoo returned a shell object with no symbol/quote metadata
                if not (info.get("symbol") or info.get("regularMarketPrice") or info.get("currentPrice") or info.get("previousClose")):
                    last_code = "empty"
                    last_err = ValueError("No quote metadata in info payload")
                    raise last_err

                div_dates: Optional[List[str]] = None
                if self.fetch_div_history and (info.get("dividendRate") or info.get("dividendYield") or info.get("exDividendDate")):
                    try:
                        divs = tk.dividends
                        if divs is not None and len(divs) > 0:
                            div_dates = [d.strftime("%Y-%m-%d") for d in divs.index[-12:]]
                    except Exception:
                        div_dates = None

                as_of = None
                rmt = info.get("regularMarketTime")
                if isinstance(rmt, (int, float)) and rmt > 0:
                    try:
                        as_of = datetime.fromtimestamp(rmt, tz=timezone.utc).strftime("%Y-%m-%d")
                    except (OSError, OverflowError, ValueError):
                        as_of = None

                self.circuit_breaker.record_success()
                return ProviderResult(
                    ticker=ticker,
                    ok=True,
                    info=info,
                    dividend_dates=div_dates,
                    market_as_of=as_of,
                    retries=attempt - 1,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                )
            except Exception as exc:
                last_err = exc
                code, systemic = _classify_error(exc)
                last_code = code
                tripped = self.circuit_breaker.record_failure(is_systemic=systemic)
                if code == "404":
                    break
                if code == "empty" and attempt >= 2:
                    break
                ra = _extract_retry_after(exc)
                delay = ra if ra is not None else min(
                    self.backoff_cap_sec,
                    self.backoff_base_sec * (2 ** (attempt - 1)) + random.uniform(0.1, 0.8),
                )
                if code == "429":
                    self._set_global_cooldown(max(delay, 20.0))
                if tripped:
                    logger.warning("Circuit breaker tripped on %s (%s)", ticker, code)
                if attempt < self.max_retries:
                    time.sleep(delay)

        return ProviderResult(
            ticker=ticker,
            ok=False,
            error=str(last_err) if last_err else "unknown_error",
            error_code=last_code,
            retries=min(self.max_retries, 3) - 1,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )
