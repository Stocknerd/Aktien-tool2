"""Offline fixture tests for AP5 index constituent parsers (empty-input, schema, min-count gates)."""

from __future__ import annotations

from src.index_parsers import IndexSpec, parse_constituents_from_html


def test_empty_html_fails_empty_input_gate():
    spec = IndexSpec("TECDAX30", "https://example.test/tecdax", ".DE", 25)
    items, status = parse_constituents_from_html("", spec)
    assert items == []
    assert status == "EMPTY_INPUT"


def test_missing_ticker_column_fails_schema_gate():
    html = "<table><tr><th>Company</th><th>Weight</th></tr>" + ("<tr><td>Foo AG</td><td>2%</td></tr>" * 15) + "</table>"
    spec = IndexSpec("MDAX50", "https://example.test/mdax", ".DE", 40)
    items, status = parse_constituents_from_html(html, spec)
    assert items == []
    assert status == "SCHEMA_OR_TABLE_NOT_FOUND"


def test_below_min_count_gate_flags_partial_table():
    rows = "".join(f"<tr><td>Corp {i}</td><td>ETR: T{i:02d}</td><td>Tech</td></tr>" for i in range(12))
    html = f"<table><tr><th>Company</th><th>Ticker symbol</th><th>Sector</th></tr>{rows}</table>"
    spec = IndexSpec("MDAX50", "https://example.test/mdax", ".DE", 40)
    items, status = parse_constituents_from_html(html, spec)
    assert len(items) == 12
    assert status.startswith("BELOW_MIN_COUNT:12<40")


def test_valid_table_normalizes_exchange_prefixes_and_suffixes():
    rows = "".join(f"<tr><td>Company {i}</td><td>ETR: SYM{i}</td><td>Industrials</td></tr>" for i in range(30))
    html = f"<table><tr><th>Name</th><th>Ticker</th><th>Sector</th></tr>{rows}</table>"
    spec = IndexSpec("TECDAX30", "https://example.test/tecdax", ".DE", 25)
    items, status = parse_constituents_from_html(html, spec)
    assert status == "OK"
    assert len(items) == 30
    assert items[0]["yahoo_ticker"] == "SYM0.DE"
