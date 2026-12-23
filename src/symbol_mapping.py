"""Deterministic, fail-closed symbol & exchange mapping for TradingView widgets and verified Deep Links (AP3).

Never guesses an exchange when `resolved_exchange` is missing/empty and no unambiguous
ticker suffix exists. Keeps ROG (NYSE:ROG, Rogers Corp) strictly separated from
ROG.SW (SIX:ROG, Roche) and RCI.B.TO (TSX:RCI.B, Rogers Communications).
"""

from __future__ import annotations

import json
import pathlib
from functools import lru_cache
from typing import Any, Dict, Optional
from urllib.parse import quote


_OVERRIDES_PATH = pathlib.Path(__file__).resolve().parent.parent / "data" / "verified_exchange_overrides.json"


@lru_cache(maxsize=1)
def _load_verified_overrides() -> Dict[str, Dict[str, Any]]:
    try:
        if _OVERRIDES_PATH.exists():
            data = json.loads(_OVERRIDES_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


# Verified exchange code -> (TradingView prefix, exchange display name, deep link builder)
_EXCHANGE_CONFIG = {
    "NYQ": ("NYSE", "NYSE", lambda base, sym: f"https://www.nyse.com/quote/XNYS:{quote(base)}"),
    "NMS": ("NASDAQ", "NASDAQ", lambda base, sym: f"https://www.nasdaq.com/market-activity/stocks/{quote(base.lower())}"),
    "NGM": ("NASDAQ", "NASDAQ", lambda base, sym: f"https://www.nasdaq.com/market-activity/stocks/{quote(base.lower())}"),
    "NCM": ("NASDAQ", "NASDAQ", lambda base, sym: f"https://www.nasdaq.com/market-activity/stocks/{quote(base.lower())}"),
    "ASE": ("AMEX", "NYSE American", lambda base, sym: f"https://www.nyse.com/quote/XASE:{quote(base)}"),
    "GER": ("XETR", "Xetra (Deutsche Börse)", lambda base, sym: f"https://www.boerse-frankfurt.de/equity/{quote(base)}"),
    "FRA": ("FWB", "Börse Frankfurt", lambda base, sym: f"https://www.boerse-frankfurt.de/equity/{quote(base)}"),
    "LSE": ("LSE", "London Stock Exchange", lambda base, sym: f"https://www.londonstockexchange.com/stock/{quote(base)}/company-page"),
    "TOR": ("TSX", "Toronto Stock Exchange", lambda base, sym: f"https://money.tmx.com/en/quote/{quote(base)}"),
    "EBS": ("SIX", "SIX Swiss Exchange", lambda base, sym: f"https://www.six-group.com/en/products-services/the-swiss-exchange/market-data/shares/share-explorer.html?search={quote(base)}"),
    "PAR": ("EURONEXT", "Euronext Paris", lambda base, sym: f"https://live.euronext.com/en/search_instruments/{quote(base)}"),
    "AMS": ("EURONEXT", "Euronext Amsterdam", lambda base, sym: f"https://live.euronext.com/en/search_instruments/{quote(base)}"),
    "BRU": ("EURONEXT", "Euronext Brussels", lambda base, sym: f"https://live.euronext.com/en/search_instruments/{quote(base)}"),
    "MIL": ("MIL", "Borsa Italiana", lambda base, sym: f"https://www.borsaitaliana.it/borsa/azioni/cerca.html?q={quote(base)}"),
    "JPX": ("TSE", "Tokyo Stock Exchange", lambda base, sym: f"https://www2.jpx.co.jp/tseHpFront/JJK020010Action.do?Show=Show&q={quote(base)}"),
    "HKG": ("HKEX", "HKEX", lambda base, sym: f"https://www.hkex.com.hk/Market-Data/Securities-Prices/Equities/Equities-Quote?sym={quote(base.lstrip('0') or base)}"),
    "ASX": ("ASX", "ASX", lambda base, sym: f"https://www.asx.com.au/markets/company/{quote(base)}"),
}

# Unambiguous Yahoo-style suffix -> canonical exchange code
_SUFFIX_TO_EXCHANGE = {
    "DE": "GER",
    "L": "LSE",
    "TO": "TOR",
    "SW": "EBS",
    "PA": "PAR",
    "AS": "AMS",
    "BR": "BRU",
    "MI": "MIL",
    "T": "JPX",
    "HK": "HKG",
    "AX": "ASX",
}


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if s.lower() in ("nan", "none", "null", "<na>"):
        return ""
    return s


def resolve_instrument_mapping(row: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve a single instrument row into a TradingView symbol & safe Deep Link without guessing."""
    symbol = _clean_str(row.get("Symbol")).upper()
    resolved_exchange = _clean_str(row.get("resolved_exchange")).upper()
    currency = _clean_str(row.get("Währung"))

    if not symbol:
        return {
            "symbol": "",
            "resolved_exchange": "",
            "mapping_status": "UNRESOLVED_EXCHANGE",
            "mapping_source": "none",
            "tv_symbol": None,
            "exchange_name": None,
            "deep_link_url": None,
            "deep_link_label": None,
            "currency": currency,
        }

    # Determine base ticker and suffix
    base = symbol
    suffix = ""
    if "." in symbol:
        base, suffix = symbol.rsplit(".", 1)

    ex_code: Optional[str] = None
    mapping_source = "none"

    if resolved_exchange in _EXCHANGE_CONFIG:
        ex_code = resolved_exchange
        mapping_source = "resolved_exchange"
    elif suffix in _SUFFIX_TO_EXCHANGE:
        ex_code = _SUFFIX_TO_EXCHANGE[suffix]
        mapping_source = f"unambiguous_suffix:.{suffix}"
    else:
        ov = _load_verified_overrides().get(symbol)
        if isinstance(ov, dict):
            ov_ex = _clean_str(ov.get("exchange_code")).upper()
            if ov_ex in _EXCHANGE_CONFIG:
                ex_code = ov_ex
                mapping_source = "sec_edgar_verified_override"
                if not currency:
                    currency = _clean_str(ov.get("currency"))

    if ex_code is None or ex_code not in _EXCHANGE_CONFIG:
        return {
            "symbol": symbol,
            "resolved_exchange": resolved_exchange,
            "mapping_status": "UNRESOLVED_EXCHANGE",
            "mapping_source": "fail_closed_no_guess",
            "tv_symbol": None,
            "exchange_name": None,
            "deep_link_url": None,
            "deep_link_label": None,
            "currency": currency,
        }

    tv_prefix, ex_name, link_fn = _EXCHANGE_CONFIG[ex_code]
    # TradingView expects dot-class shares like RCI.B on TSX or BRK.B on NYSE (not hyphens)
    tv_base = base.replace("-", ".")
    return {
        "symbol": symbol,
        "resolved_exchange": ex_code,
        "mapping_status": "VERIFIED",
        "mapping_source": mapping_source,
        "tv_symbol": f"{tv_prefix}:{tv_base}",
        "exchange_name": ex_name,
        "deep_link_url": link_fn(tv_base, symbol),
        "deep_link_label": f"Offizielle Kursseite ({ex_name})",
        "currency": currency,
    }
