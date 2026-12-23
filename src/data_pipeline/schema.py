"""Canonical 46-column schema and strict field normalization rules.

Backwards-compatible with production stock_data.csv and core.py display_value().
Unit contract:
  - Dividendenrendite: plain percentage (e.g. 0.31 == 0.31%, 3.70 == 3.70%)
  - Margins, ROE, ROA, ROIC, Payout Ratio, FCF Yield, Revenue Growth:
      decimal fraction (e.g. 0.326 == 32.6%, 1.48 == 148%)
  - Missing / non-applicable metrics: strictly NaN / None (NEVER 0)
  - KGV / Forward PE: strictly positive finite float; <= 0 -> NaN (loss-making = N/A)
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

ID_COLUMNS: List[str] = [
    "Symbol",
    "Security",
    "GICS Sector",
    "valid_yahoo_ticker",
    "resolved_name",
    "resolved_exchange",
    "resolved_score",
    "SourceIndex",
]

METRIC_COLUMNS: List[str] = [
    "Sektor",
    "Währung",
    "Region",
    "Branche",
    "Vortagesschlusskurs",
    "Dividendenrendite",
    "Ausschüttungsquote",
    "KGV",
    "Forward PE",
    "KBV",
    "KUV",
    "PEG-Ratio",
    "EV/EBITDA",
    "EBIT",
    "Bruttomarge",
    "Operative Marge",
    "Nettomarge",
    "Marktkapitalisierung",
    "Free Cashflow",
    "Free Cashflow Yield",
    "Operativer Cashflow",
    "Eigenkapitalrendite",
    "Return on Assets",
    "ROIC",
    "Umsatzwachstum 3J (erwartet)",
    "Analyst Mean Target",
    "Analyst High Target",
    "Analyst Low Target",
    "Current Price",
    "Recommendation Key",
    "Number of Analysts",
    "Ex-Dividenden-Datum",
    "Dividenden-Frequenz",
    "Dividenden-Betrag",
]

META_COLUMNS: List[str] = [
    "Abfragedatum",
    "Datenquelle",
    "Datenqualität",
    "Fehlende_Kennzahlen",
]

CANONICAL_COLUMNS: List[str] = ID_COLUMNS + METRIC_COLUMNS + META_COLUMNS

# Subset of columns that are strictly decimal fractions (0.35 == 35%)
FRACTION_COLUMNS = {
    "Ausschüttungsquote",
    "Bruttomarge",
    "Operative Marge",
    "Nettomarge",
    "Eigenkapitalrendite",
    "Return on Assets",
    "ROIC",
    "Umsatzwachstum 3J (erwartet)",
    "Free Cashflow Yield",
}

NUMERIC_COLUMNS = {
    "resolved_score",
    "Vortagesschlusskurs",
    "Dividendenrendite",
    "Ausschüttungsquote",
    "KGV",
    "Forward PE",
    "KBV",
    "KUV",
    "PEG-Ratio",
    "EV/EBITDA",
    "EBIT",
    "Bruttomarge",
    "Operative Marge",
    "Nettomarge",
    "Marktkapitalisierung",
    "Free Cashflow",
    "Free Cashflow Yield",
    "Operativer Cashflow",
    "Eigenkapitalrendite",
    "Return on Assets",
    "ROIC",
    "Umsatzwachstum 3J (erwartet)",
    "Analyst Mean Target",
    "Analyst High Target",
    "Analyst Low Target",
    "Current Price",
    "Number of Analysts",
    "Dividenden-Betrag",
    "Datenqualität",
    "Fehlende_Kennzahlen",
}

# Mapping exchange suffixes -> standard region code (avoids Yahoo defaulting everything to "US")
SUFFIX_REGION_MAP: Dict[str, str] = {
    ".DE": "DE",
    ".F": "DE",
    ".SW": "CH",
    ".L": "GB",
    ".PA": "FR",
    ".AS": "NL",
    ".BR": "BE",
    ".MC": "ES",
    ".MI": "IT",
    ".ST": "SE",
    ".CO": "DK",
    ".HE": "FI",
    ".OL": "NO",
    ".WA": "PL",
    ".VI": "AT",
    ".LS": "PT",
    ".AT": "GR",
    ".IR": "IE",
    ".PR": "CZ",
    ".BD": "HU",
    ".TO": "CA",
    ".V": "CA",
    ".AX": "AU",
    ".NZ": "NZ",
    ".T": "JP",
    ".HK": "HK",
    ".KS": "KR",
    ".KQ": "KR",
    ".TW": "TW",
    ".TWO": "TW",
    ".SS": "CN",
    ".SZ": "CN",
    ".SI": "SG",
    ".NS": "IN",
    ".BO": "IN",
    ".JK": "ID",
    ".KL": "MY",
    ".BK": "TH",
    ".PS": "PH",
    ".SA": "BR",
    ".MX": "MX",
    ".SN": "CL",
    ".JO": "ZA",
    ".TA": "IL",
    ".SR": "SA",
    ".QA": "QA",
    ".AE": "AE",
    ".DU": "AE",
    ".KW": "KW",
    ".IS": "TR",
}

COUNTRY_REGION_MAP: Dict[str, str] = {
    "UNITED STATES": "US",
    "USA": "US",
    "GERMANY": "DE",
    "SWITZERLAND": "CH",
    "UNITED KINGDOM": "GB",
    "FRANCE": "FR",
    "NETHERLANDS": "NL",
    "SPAIN": "ES",
    "ITALY": "IT",
    "SWEDEN": "SE",
    "DENMARK": "DK",
    "FINLAND": "FI",
    "NORWAY": "NO",
    "POLAND": "PL",
    "AUSTRIA": "AT",
    "BELGIUM": "BE",
    "PORTUGAL": "PT",
    "IRELAND": "IE",
    "GREECE": "GR",
    "CANADA": "CA",
    "AUSTRALIA": "AU",
    "JAPAN": "JP",
    "CHINA": "CN",
    "HONG KONG": "HK",
    "TAIWAN": "TW",
    "SOUTH KOREA": "KR",
    "INDIA": "IN",
    "SINGAPORE": "SG",
    "INDONESIA": "ID",
    "MALAYSIA": "MY",
    "THAILAND": "TH",
    "PHILIPPINES": "PH",
    "BRAZIL": "BR",
    "MEXICO": "MX",
    "CHILE": "CL",
    "SOUTH AFRICA": "ZA",
    "ISRAEL": "IL",
    "SAUDI ARABIA": "SA",
    "QATAR": "QA",
    "UNITED ARAB EMIRATES": "AE",
    "KUWAIT": "KW",
    "TURKEY": "TR",
    "CZECH REPUBLIC": "CZ",
    "HUNGARY": "HU",
    "LUXEMBOURG": "LU",
}

# Yahoo minor-currency units that represent 1/100th of the major currency
SUBUNIT_CURRENCIES: Dict[str, str] = {
    "GBp": "GBP",
    "ILA": "ILS",
    "ZAc": "ZAR",
}

# Valid ISO-style exchange codes to region fallback
EXCHANGE_REGION_MAP: Dict[str, str] = {
    "NMS": "US",
    "NYQ": "US",
    "NGM": "US",
    "NCM": "US",
    "ASE": "US",
    "PCX": "US",
    "BATS": "US",
    "PNK": "US",
    "OTC": "US",
    "GER": "DE",
    "FRA": "DE",
    "EBS": "CH",
    "SWX": "CH",
    "LSE": "GB",
    "PAR": "FR",
    "AMS": "NL",
    "TOR": "CA",
    "VAN": "CA",
    "ASX": "AU",
    "JPX": "JP",
    "HKG": "HK",
    "KSC": "KR",
    "KOE": "KR",
    "TAI": "TW",
    "NSI": "IN",
    "BSE": "IN",
    "SAO": "BR",
}


def safe_float(value: Any) -> Optional[float]:
    """Return finite float or None. Never coerces missing/invalid values to 0."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    s = str(value).strip()
    if not s or s.lower() in {"nan", "null", "none", "<na>", "inf", "-inf", "n/a", "–", "-"}:
        return None
    try:
        f = float(s.replace(",", ""))
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None


def safe_str(value: Any) -> Optional[str]:
    """Return trimmed non-empty string or None."""
    if value is None or isinstance(value, float) and math.isnan(value):
        return None
    s = str(value).strip()
    if not s or s.lower() in {"nan", "null", "none", "<na>", "n/a"}:
        return None
    return s


def infer_region(
    yahoo_ticker: Optional[str],
    country: Optional[str] = None,
    exchange: Optional[str] = None,
    provider_region: Optional[str] = None,
) -> Optional[str]:
    """Infer accurate 2-letter region code without blindly trusting Yahoo's default 'US'."""
    t = (yahoo_ticker or "").strip().upper()
    # Suffix wins for listing market jurisdiction (e.g. NESN.SW -> CH, SAP.DE -> DE, MDA.TO -> CA)
    for suffix, reg in sorted(SUFFIX_REGION_MAP.items(), key=lambda kv: -len(kv[0])):
        if t.endswith(suffix):
            return reg
    if country:
        c_key = country.strip().upper()
        if c_key in COUNTRY_REGION_MAP:
            return COUNTRY_REGION_MAP[c_key]
    if exchange:
        ex_key = exchange.strip().upper()
        if ex_key in EXCHANGE_REGION_MAP:
            return EXCHANGE_REGION_MAP[ex_key]
    if provider_region:
        pr = provider_region.strip().upper()
        if len(pr) == 2 and pr.isalpha():
            return pr
    return None


def normalize_dividend_yield(
    raw_yield: Any,
    dividend_rate: Any,
    price: Any,
    currency: Optional[str] = None,
) -> Optional[float]:
    """Normalize dividend yield to plain percentage (e.g. 3.70 for 3.70%).

    Cross-checks against annual dividend / price * 100, handling minor currency units
    like GBp (pence) vs GBP (pounds) and Yahoo 100x decimal/percent inconsistencies.
    """
    y = safe_float(raw_yield)
    rate = safe_float(dividend_rate)
    px = safe_float(price)

    computed: Optional[float] = None
    if rate is not None and px is not None and rate >= 0 and px > 0:
        px_major = px / 100.0 if currency in SUBUNIT_CURRENCIES else px
        if px_major > 0:
            raw_comp = (rate / px_major) * 100.0
            # Guard against dividend_rate itself being given in pence for GBp (rare Yahoo quirk)
            if currency in SUBUNIT_CURRENCIES and raw_comp > 50.0:
                alt_comp = (rate / px) * 100.0
                if 0.0 <= alt_comp <= 30.0:
                    raw_comp = alt_comp
            if 0.0 <= raw_comp <= 40.0:
                computed = round(raw_comp, 4)

    if y is not None:
        if y < 0:
            return None
        # If Yahoo returned a huge number (>40%) while computed is reasonable, prefer computed
        if y > 40.0:
            return computed
        # If we have a reliable computed yield and raw_yield differs by ~100x, fix the unit mismatch
        if computed is not None and computed >= 0.05:
            ratio = y / computed if computed else 0.0
            if 0.005 <= ratio <= 0.02:  # raw_yield was decimal fraction (e.g. 0.037 instead of 3.7)
                return computed
            if 50.0 <= ratio <= 200.0:  # raw_yield was 100x too big (e.g. 370 instead of 3.7)
                return computed
        return round(y, 4)

    return computed


def infer_dividend_frequency(dividend_dates: Optional[Sequence[Any]]) -> Optional[str]:
    """Infer real dividend payment frequency label from historical ex-dividend dates."""
    if not dividend_dates:
        return None
    ts_list: List[datetime] = []
    for d in dividend_dates:
        if d is None:
            continue
        if isinstance(d, datetime):
            ts_list.append(d.replace(tzinfo=None))
        elif hasattr(d, "to_pydatetime"):
            ts_list.append(d.to_pydatetime().replace(tzinfo=None))
        else:
            try:
                ts_list.append(datetime.fromisoformat(str(d)[:10]))
            except ValueError:
                continue
    if len(ts_list) < 2:
        return None
    ts_list = sorted(set(ts_list))
    # Look at last 24 months max relative to latest dividend date
    cutoff = ts_list[-1].toordinal() - 760
    recent = [t for t in ts_list if t.toordinal() >= cutoff]
    if len(recent) < 2:
        return None
    gaps = [(recent[i] - recent[i - 1]).days for i in range(1, len(recent))]
    median_gap = float(np.median(gaps))
    if 20 <= median_gap <= 45:
        return "Monthly"
    if 65 <= median_gap <= 120:
        return "Quarterly"
    if 145 <= median_gap <= 220:
        return "Semi-Annual"
    if 300 <= median_gap <= 430:
        return "Annual"
    return "Irregular"


def format_ex_dividend_date(value: Any) -> Optional[str]:
    """Convert epoch timestamp or date string into YYYY-MM-DD."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        try:
            # Handle milliseconds accidentally passed
            sec = value / 1000.0 if value > 1e12 else value
            if sec <= 0:
                return None
            return datetime.fromtimestamp(sec, tz=timezone.utc).strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            return None
    s = safe_str(value)
    if not s:
        return None
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return None


def normalize_pe(value: Any) -> Optional[float]:
    """P/E is only meaningful for positive earnings; <= 0 or absurd non-finite -> None (N/A)."""
    v = safe_float(value)
    if v is None or v <= 0 or v > 5000.0:
        return None
    return round(v, 4)


def normalize_fraction(value: Any, *, allow_negative: bool = True, max_abs: float = 50.0) -> Optional[float]:
    """Ensure fraction-stored metrics (margins, ROE, ROA, payout, growth) are finite floats."""
    v = safe_float(value)
    if v is None:
        return None
    if not allow_negative and v < 0:
        return None
    if abs(v) > max_abs:
        return None
    return v


def normalize_company_row(
    info: Mapping[str, Any],
    *,
    yahoo_ticker: str,
    dividend_dates: Optional[Sequence[Any]] = None,
    market_as_of: Optional[str] = None,
    source_name: str = "Yahoo Finance",
) -> Dict[str, Any]:
    """Map raw provider info dict to canonical metric columns with strict N/A & unit rules."""
    currency = safe_str(info.get("currency"))
    exchange = safe_str(info.get("exchange"))
    country = safe_str(info.get("country"))
    cur_price = safe_float(info.get("currentPrice")) or safe_float(info.get("regularMarketPrice"))
    prev_close = safe_float(info.get("previousClose")) or safe_float(info.get("regularMarketPreviousClose"))
    div_rate = safe_float(info.get("dividendRate"))
    if div_rate is None:
        div_rate = safe_float(info.get("trailingAnnualDividendRate"))
    if div_rate is not None and div_rate <= 0:
        div_rate = None

    fcf = safe_float(info.get("freeCashflow"))
    mcap = safe_float(info.get("marketCap"))
    if mcap is not None and mcap <= 0:
        mcap = None
    fcf_yield = None
    if fcf is not None and mcap is not None and mcap > 0:
        val = fcf / mcap
        if math.isfinite(val) and abs(val) <= 20.0:
            fcf_yield = val

    # Check Yahoo regularMarketTime as true market quote date if caller didn't supply one
    as_of = market_as_of
    if not as_of:
        rmt = safe_float(info.get("regularMarketTime"))
        if rmt and rmt > 0:
            try:
                as_of = datetime.fromtimestamp(rmt, tz=timezone.utc).strftime("%Y-%m-%d")
            except (OSError, OverflowError, ValueError):
                as_of = None

    div_yield = normalize_dividend_yield(
        info.get("dividendYield"),
        div_rate,
        cur_price or prev_close,
        currency=currency,
    )
    div_freq = infer_dividend_frequency(dividend_dates) if dividend_dates else None
    ex_div = format_ex_dividend_date(info.get("exDividendDate"))

    peg = safe_float(info.get("pegRatio")) or safe_float(info.get("trailingPegRatio"))
    if peg is not None and (peg <= 0 or peg > 100.0):
        peg = None

    ev_ebitda = safe_float(info.get("enterpriseToEbitda"))
    if ev_ebitda is not None and (ev_ebitda <= 0 or ev_ebitda > 1000.0):
        ev_ebitda = None

    pb = safe_float(info.get("priceToBook"))
    if pb is not None and (pb <= 0 or pb > 2000.0):
        pb = None

    ps = safe_float(info.get("priceToSalesTrailing12Months"))
    if ps is not None and (ps <= 0 or ps > 2000.0):
        ps = None

    mapped: Dict[str, Any] = {
        "Sektor": safe_str(info.get("sector")),
        "Währung": currency,
        "Region": infer_region(yahoo_ticker, country=country, exchange=exchange, provider_region=safe_str(info.get("region"))),
        "Branche": safe_str(info.get("industry")),
        "Vortagesschlusskurs": prev_close if (prev_close is not None and prev_close > 0) else None,
        "Dividendenrendite": div_yield,
        "Ausschüttungsquote": normalize_fraction(info.get("payoutRatio"), allow_negative=False, max_abs=10.0),
        "KGV": normalize_pe(info.get("trailingPE")),
        "Forward PE": normalize_pe(info.get("forwardPE")),
        "KBV": pb,
        "KUV": ps,
        "PEG-Ratio": peg,
        "EV/EBITDA": ev_ebitda,
        "EBIT": safe_float(info.get("ebit")),
        "Bruttomarge": normalize_fraction(info.get("grossMargins"), allow_negative=True, max_abs=10.0),
        "Operative Marge": normalize_fraction(info.get("operatingMargins"), allow_negative=True, max_abs=10.0),
        "Nettomarge": normalize_fraction(info.get("profitMargins"), allow_negative=True, max_abs=10.0),
        "Marktkapitalisierung": mcap,
        "Free Cashflow": fcf,
        "Free Cashflow Yield": fcf_yield,
        "Operativer Cashflow": safe_float(info.get("operatingCashflow")),
        "Eigenkapitalrendite": normalize_fraction(info.get("returnOnEquity"), allow_negative=True, max_abs=50.0),
        "Return on Assets": normalize_fraction(info.get("returnOnAssets"), allow_negative=True, max_abs=10.0),
        "ROIC": normalize_fraction(info.get("returnOnCapital"), allow_negative=True, max_abs=20.0),
        "Umsatzwachstum 3J (erwartet)": normalize_fraction(info.get("revenueGrowth"), allow_negative=True, max_abs=50.0),
        "Analyst Mean Target": safe_float(info.get("targetMeanPrice")),
        "Analyst High Target": safe_float(info.get("targetHighPrice")),
        "Analyst Low Target": safe_float(info.get("targetLowPrice")),
        "Current Price": cur_price if (cur_price is not None and cur_price > 0) else None,
        "Recommendation Key": safe_str(info.get("recommendationKey")),
        "Number of Analysts": safe_float(info.get("numberOfAnalystOpinions")),
        "Ex-Dividenden-Datum": ex_div,
        "Dividenden-Frequenz": div_freq,
        "Dividenden-Betrag": div_rate,
        "_resolved_name": safe_str(info.get("longName")) or safe_str(info.get("shortName")),
        "_resolved_exchange": exchange,
        "_quote_type": safe_str(info.get("quoteType")),
        "_website": safe_str(info.get("website")),
        "_market_as_of": as_of,
        "_source_name": source_name,
    }
    return mapped


def ensure_canonical_columns(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in CANONICAL_COLUMNS:
        if col not in out.columns:
            out[col] = np.nan
    for col in out.columns:
        if col in NUMERIC_COLUMNS:
            num = pd.to_numeric(out[col], errors="coerce")
            num = num.replace([np.inf, -np.inf], np.nan)
            out[col] = num
        elif out[col].dtype != object:
            out[col] = out[col].astype(object)
    return out


def recompute_quality_metrics(df: pd.DataFrame) -> pd.DataFrame:
    """Recompute Fehlende_Kennzahlen and Datenqualität honestly from actual non-null metric values."""
    out = ensure_canonical_columns(df)
    total = len(METRIC_COLUMNS)
    # Count truly populated values (treat empty strings as missing)
    missing_counts = pd.Series(0, index=out.index, dtype="int64")
    for col in METRIC_COLUMNS:
        s = out[col]
        is_miss = s.isna() | s.astype(str).str.strip().isin({"", "nan", "None", "null", "<NA>", "N/A"})
        missing_counts = missing_counts + is_miss.astype("int64")
    out["Fehlende_Kennzahlen"] = missing_counts
    out["Datenqualität"] = (1.0 - (missing_counts / float(total))).round(2)
    return out
