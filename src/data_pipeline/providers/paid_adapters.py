"""Disabled-by-default licensed provider adapter stubs (FMP / EODHD) to prevent vendor lock-in.

NO live calls are made unless explicitly configured with BOTH an API key and enabled=True
after operator budget/licensing approval.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Sequence

from .base import MarketDataProvider, ProviderResult


class DisabledPaidProvider(MarketDataProvider):
    """Fail-closed placeholder for future licensed commercial providers."""

    def __init__(self, provider_name: str, env_key_name: str) -> None:
        self.name = provider_name
        self.env_key_name = env_key_name
        self.enabled = False

    def is_configured(self) -> bool:
        return bool(os.getenv(self.env_key_name, "").strip()) and self.enabled

    def fetch_prices_batch(self, tickers: Sequence[str], period: str = "5d") -> Dict[str, Dict[str, Any]]:
        raise RuntimeError(f"{self.name} adapter is disabled (no commercial license/budget approved).")

    def fetch_fundamentals(self, ticker: str) -> ProviderResult:
        return ProviderResult(
            ticker=ticker,
            ok=False,
            error=f"{self.name} adapter is disabled (no commercial license/budget approved).",
            error_code="disabled",
        )


def build_eodhd_stub() -> DisabledPaidProvider:
    return DisabledPaidProvider("EODHD", "EODHD_API_KEY")


def build_fmp_stub() -> DisabledPaidProvider:
    return DisabledPaidProvider("FMP", "FMP_API_KEY")
