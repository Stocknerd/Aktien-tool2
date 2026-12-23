"""Security & data-leak gates ensuring zero secrets or private 100X exports enter public repo/API."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----"),
    re.compile(r"sk-[A-Za-z0-9]{32,}"),
]

PRIVATE_100X_MARKERS = [
    "release_go=false",
    "write_allowed=false",
    "ADMISSION_HOLD",
    "CONDITIONAL_ADMISSION",
    "100X_RECONCILIATION_INTERN",
    "master_100x.xlsx",
    "r301_5_release_candidate",
    "r239_freigaberegister",
]


def test_no_secrets_or_private_100x_markers_in_pipeline_code_or_data():
    scan_paths = [
        ROOT / "update_market_data.py",
        ROOT / "ops_middleware.py",
        ROOT / "src" / "health_status.py",
        ROOT / "src" / "logo_pipeline.py",
        ROOT / "scripts" / "import_universe_batch.py",
        ROOT / "scripts" / "reconcile_100x_readonly.py",
        ROOT / "scripts" / "run_data_update.sh",
    ]
    scan_paths += list((ROOT / "src" / "data_pipeline").rglob("*.py"))

    for fp in scan_paths:
        txt = fp.read_text(encoding="utf-8", errors="replace")
        for pat in SECRET_PATTERNS:
            assert not pat.search(txt), f"Potential secret in {fp}"
        for marker in PRIVATE_100X_MARKERS:
            assert marker not in txt, f"Private 100X marker '{marker}' leaked into {fp}"


def test_stock_data_source_index_has_no_private_hold_or_100x_tags():
    csv_path = ROOT / "stock_data.csv"
    if not csv_path.exists():
        return
    import pandas as pd
    df = pd.read_csv(csv_path, usecols=lambda c: c == "SourceIndex", low_memory=False)
    if "SourceIndex" not in df.columns:
        return
    bad = [
        str(v) for v in df["SourceIndex"].dropna().unique()
        if any(tok in str(v).upper() for tok in ("100X", "HOLD", "RANK", "SCORE"))
    ]
    assert not bad, f"Private label leaked into SourceIndex: {bad}"


def test_public_health_endpoint_leaks_no_internal_paths_or_tokens():
    import app as app_mod
    app_mod.app.config["TESTING"] = True
    rv = app_mod.app.test_client().get("/health/data")
    raw = rv.get_data(as_text=True)
    for forbidden in ("/home/ubuntu", "C:\\", "c:\\", "TOKEN", "SECRET", "100X_RECONCILIATION", "private_watchlist_sync"):
        assert forbidden not in raw, f"Forbidden internal string '{forbidden}' leaked by /health/data"
