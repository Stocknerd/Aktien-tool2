"""Market data provider abstractions and hard quota/circuit-breaker guards."""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence


class QuotaExceededError(RuntimeError):
    """Raised when configured API request or cost quota would be exceeded."""


class CircuitOpenError(RuntimeError):
    """Raised when the circuit breaker trips after sustained provider errors."""


@dataclass
class ProviderResult:
    ticker: str
    ok: bool
    info: Optional[Dict[str, Any]] = None
    dividend_dates: Optional[List[str]] = None
    market_as_of: Optional[str] = None
    error: Optional[str] = None
    error_code: Optional[str] = None  # e.g. '429', '403', '404', '5xx', 'timeout', 'empty'
    retries: int = 0
    elapsed_ms: int = 0


@dataclass
class QuotaGuard:
    """Tracks requests per run/day and enforces hard stop before overage."""

    max_requests_per_run: int = 10000
    warn_ratio: float = 0.80
    used_requests: int = 0
    warned: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def consume(self, count: int = 1) -> None:
        with self._lock:
            if self.used_requests + count > self.max_requests_per_run:
                raise QuotaExceededError(
                    f"Hard quota stop: {self.used_requests + count} > max_requests_per_run={self.max_requests_per_run}"
                )
            self.used_requests += count
            if not self.warned and self.max_requests_per_run > 0:
                if (self.used_requests / self.max_requests_per_run) >= self.warn_ratio:
                    self.warned = True

    @property
    def utilization(self) -> float:
        if self.max_requests_per_run <= 0:
            return 0.0
        return round(self.used_requests / self.max_requests_per_run, 4)


@dataclass
class CircuitBreaker:
    """Trips after N consecutive rate-limit/5xx failures to avoid hammering providers."""

    failure_threshold: int = 10
    cooldown_sec: float = 30.0
    consecutive_failures: int = 0
    opened_until: float = 0.0
    trip_count: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def allow(self) -> bool:
        with self._lock:
            return time.monotonic() >= self.opened_until

    def record_success(self) -> None:
        with self._lock:
            self.consecutive_failures = 0

    def record_failure(self, *, is_systemic: bool = True) -> bool:
        """Record failure; returns True if circuit just tripped."""
        if not is_systemic:
            return False
        with self._lock:
            self.consecutive_failures += 1
            if self.consecutive_failures >= self.failure_threshold:
                self.opened_until = time.monotonic() + self.cooldown_sec
                self.trip_count += 1
                self.consecutive_failures = 0
                return True
            return False

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "consecutive_failures": self.consecutive_failures,
                "trip_count": self.trip_count,
                "is_open": time.monotonic() < self.opened_until,
            }


class MarketDataProvider(ABC):
    """Provider abstraction preventing vendor lock-in."""

    name: str = "abstract"
    license_id: str = "UNKNOWN"

    def check_rights(self, use_case: str = "internal_staging") -> tuple[bool, str]:
        from ..rights_policy import evaluate_use
        ok, reason, _ = evaluate_use(self.name, use_case)
        return ok, reason

    @abstractmethod
    def fetch_prices_batch(self, tickers: Sequence[str], period: str = "5d") -> Dict[str, Dict[str, Any]]:
        """Return mapping ticker -> {current_price, prev_close, market_as_of}."""

    @abstractmethod
    def fetch_fundamentals(self, ticker: str) -> ProviderResult:
        """Return full normalized-ready raw info dict for one ticker."""
