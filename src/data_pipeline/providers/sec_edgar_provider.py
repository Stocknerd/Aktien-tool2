"""Authorized US SEC EDGAR public API adapter (data.sec.gov) for independent cross-checks.

Complies strictly with SEC Fair Access policy:
  - Explicit descriptive User-Agent header with contact email
  - Paced <= 6 req/s (well below the 10 req/s maximum)
  - Public domain US government filings data (no API key or paid license required)
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger(__name__)

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"


class SecEdgarClient:
    def __init__(
        self,
        user_agent: str = "Schatzsuche40DataAudit/1.0 (contact@schatzsuche40.de)",
        min_interval_sec: float = 0.18,
        timeout_sec: float = 15.0,
    ) -> None:
        self.user_agent = user_agent
        self.min_interval_sec = min_interval_sec
        self.timeout_sec = timeout_sec
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"})
        self._lock = threading.Lock()
        self._last_req = 0.0
        self._ticker_map: Optional[Dict[str, Dict[str, Any]]] = None

    def _pace(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self.min_interval_sec - (now - self._last_req)
            if wait > 0:
                time.sleep(wait)
            self._last_req = time.monotonic()

    def load_ticker_map(self) -> Dict[str, Dict[str, Any]]:
        if self._ticker_map is not None:
            return self._ticker_map
        self._pace()
        resp = self._session.get(SEC_TICKERS_URL, timeout=self.timeout_sec)
        resp.raise_for_status()
        raw = resp.json()
        mapping: Dict[str, Dict[str, Any]] = {}
        for _, entry in raw.items():
            t = str(entry.get("ticker", "")).strip().upper()
            cik = str(entry.get("cik_str", "")).zfill(10)
            if t and cik.isdigit():
                mapping[t] = {"cik": cik, "title": str(entry.get("title", "")).strip()}
        self._ticker_map = mapping
        return mapping

    def lookup_ticker(self, ticker: str) -> Optional[Dict[str, Any]]:
        m = self.load_ticker_map()
        t = ticker.strip().upper()
        if t in m:
            return m[t]
        alt = t.replace(".", "-")
        if alt in m:
            return m[alt]
        return None

    def fetch_latest_revenue_and_ni(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Return latest reported annual revenue and net income from US-GAAP XBRL companyfacts."""
        entry = self.lookup_ticker(ticker)
        if not entry:
            return None
        self._pace()
        url = SEC_FACTS_URL.format(cik=entry["cik"])
        resp = self._session.get(url, timeout=self.timeout_sec)
        if resp.status_code != 200:
            return None
        data = resp.json()
        gaap = data.get("facts", {}).get("us-gaap", {})

        def _latest_annual(tags: list[str]) -> tuple[Optional[float], Optional[str], Optional[str]]:
            candidates = []
            for tag in tags:
                units = gaap.get(tag, {}).get("units", {}).get("USD", [])
                for u in units:
                    if u.get("form") in {"10-K", "20-F"} and u.get("fp") == "FY" and u.get("val") is not None:
                        candidates.append((str(u.get("end", "")), str(u.get("filed", "")), float(u["val"])))
            if not candidates:
                return None, None, None
            candidates.sort(key=lambda x: (x[0], x[1]))
            end_d, filed_d, val = candidates[-1]
            return val, end_d, filed_d

        rev, rev_end, rev_filed = _latest_annual([
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet",
            "TotalRevenuesAndOtherIncome",
        ])
        ni, ni_end, ni_filed = _latest_annual(["NetIncomeLoss", "ProfitLoss"])
        return {
            "ticker": ticker.upper(),
            "cik": entry["cik"],
            "sec_title": entry["title"],
            "fy_revenue_usd": rev,
            "fy_revenue_period_end": rev_end,
            "fy_revenue_filed": rev_filed,
            "fy_net_income_usd": ni,
            "fy_net_income_period_end": ni_end,
            "fy_net_income_filed": ni_filed,
            "source": "SEC EDGAR XBRL companyfacts",
        }
