"""Authoritative public index constituent parsers with schema, minimum-count, and empty-input gates (AP5).

Supports offline HTML testing and fails closed (SOURCE_HOLD / empty gate) on malformed or missing tables.
Never fabricates constituents or mixes company vs listing counts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from io import StringIO
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd
import requests


@dataclass(frozen=True)
class IndexSpec:
    name: str
    url: str
    yahoo_suffix: str
    min_expected_count: int
    ticker_col_hints: Tuple[str, ...] = ("ticker", "symbol", "kürzel", "isin")
    name_col_hints: Tuple[str, ...] = ("company", "security", "name", "unternehmen")
    sector_col_hints: Tuple[str, ...] = ("sector", "industry", "branche", "subsector")


INDEX_SPECS: Dict[str, IndexSpec] = {
    "DAX40": IndexSpec("DAX40", "https://en.wikipedia.org/wiki/DAX", ".DE", 35),
    "MDAX50": IndexSpec("MDAX50", "https://en.wikipedia.org/wiki/MDAX", ".DE", 40),
    "SDAX70": IndexSpec("SDAX70", "https://en.wikipedia.org/wiki/SDAX", ".DE", 50),
    "TECDAX30": IndexSpec("TECDAX30", "https://en.wikipedia.org/wiki/TecDAX", ".DE", 25),
    "SP500": IndexSpec("SP500", "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "", 480),
    "NASDAQ100": IndexSpec("NASDAQ100", "https://en.wikipedia.org/wiki/Nasdaq-100", "", 90),
    "FTSE100": IndexSpec("FTSE100", "https://en.wikipedia.org/wiki/FTSE_100_Index", ".L", 90),
    "SP400_MIDCAP": IndexSpec("SP400_MIDCAP", "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies", "", 380),
    "SP600_SMALLCAP": IndexSpec("SP600_SMALLCAP", "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies", "", 550),
}


def _clean_ticker_cell(raw_val: object, suffix: str) -> Optional[str]:
    txt = str(raw_val or "").strip()
    txt = re.sub(r"\[.*?\]", "", txt).strip()
    if not txt or txt.lower() in {"nan", "none", "n/a"}:
        return None
    if ":" in txt:
        # Handle formats like "ETR: SAP", "FWB: ADS", "NASDAQ: AAPL"
        txt = txt.split(":")[-1].strip()
    # Reject obvious non-ticker prose
    if len(txt) > 14 or " " in txt:
        return None
    base = txt.upper()
    if suffix:
        if base.endswith(suffix.upper()):
            return base
        return f"{base.rstrip('.')}{suffix}"
    return base.replace(".", "-")


def parse_constituents_from_html(html: str, spec: IndexSpec) -> Tuple[List[Dict[str, str]], str]:
    """Parse constituent table from HTML with empty-input, schema, and minimum-count gates."""
    if not html or not html.strip():
        return [], "EMPTY_INPUT"
    try:
        tables = pd.read_html(StringIO(html))
    except Exception as exc:
        return [], f"HTML_PARSE_ERROR:{type(exc).__name__}"

    best: List[Dict[str, str]] = []
    for tbl in tables:
        if len(tbl) < 10:
            continue
        cols = [str(c).strip() for c in tbl.columns]
        t_col = next((c for c in cols if any(h in c.lower() for h in spec.ticker_col_hints)), None)
        if t_col is None:
            continue
        n_col = next((c for c in cols if any(h in c.lower() for h in spec.name_col_hints)), None)
        s_col = next((c for c in cols if any(h in c.lower() for h in spec.sector_col_hints)), None)

        parsed: List[Dict[str, str]] = []
        seen: set[str] = set()
        for _, row in tbl.iterrows():
            yt = _clean_ticker_cell(row.get(t_col), spec.yahoo_suffix)
            if not yt or yt in seen:
                continue
            seen.add(yt)
            name = re.sub(r"\[.*?\]", "", str(row.get(n_col) or yt)).strip() if n_col else yt
            sec = re.sub(r"\[.*?\]", "", str(row.get(s_col) or "")).strip() if s_col else ""
            parsed.append({
                "yahoo_ticker": yt,
                "name": name or yt,
                "sector": sec,
                "index": spec.name,
            })
        if len(parsed) > len(best):
            best = parsed

    if not best:
        return [], "SCHEMA_OR_TABLE_NOT_FOUND"
    if len(best) < spec.min_expected_count:
        return best, f"BELOW_MIN_COUNT:{len(best)}<{spec.min_expected_count}"
    return best, "OK"


def fetch_index_constituents(
    spec: IndexSpec,
    *,
    timeout: float = 15.0,
    session: Optional[requests.Session] = None,
) -> Dict[str, object]:
    """Fetch and parse one authoritative public index constituent list with full provenance."""
    sess = session or requests.Session()
    sess.headers.setdefault("User-Agent", "Schatzsuche40DataAudit/1.0 (+https://schatzsuche40.de)")
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        resp = sess.get(spec.url, timeout=timeout)
        if resp.status_code != 200:
            return {
                "index": spec.name,
                "source": spec.url,
                "as_of_utc": now_iso,
                "status": f"SOURCE_HOLD:HTTP_{resp.status_code}",
                "count": 0,
                "constituents": [],
            }
        items, gate_status = parse_constituents_from_html(resp.text, spec)
        return {
            "index": spec.name,
            "source": spec.url,
            "as_of_utc": now_iso,
            "status": gate_status,
            "count": len(items),
            "constituents": items,
        }
    except Exception as exc:
        return {
            "index": spec.name,
            "source": spec.url,
            "as_of_utc": now_iso,
            "status": f"SOURCE_HOLD:{type(exc).__name__}",
            "count": 0,
            "constituents": [],
        }
