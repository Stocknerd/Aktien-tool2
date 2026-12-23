"""Guard the exact Rogers (ROG) identity, issuer disambiguation, and official logo regression."""
import csv
from pathlib import Path

import pytest
from PIL import Image
from core import get_clean_name

ROOT = Path(__file__).resolve().parents[1]


def test_rogers_market_name_and_social_card_name_agree():
    with (ROOT / 'stock_data.csv').open(encoding='utf-8-sig', newline='') as handle:
        rows = [row for row in csv.DictReader(handle) if row['Symbol'] == 'ROG']
    assert len(rows) == 1
    assert rows[0]['Security'] == rows[0]['resolved_name'] == 'Rogers Corporation'
    assert get_clean_name(rows[0]) == 'Rogers Corporation'
    source = (ROOT / 'src/social_reels_autoposter.py').read_text(encoding='utf-8')
    assert 'name_a = get_clean_name(row_a_series)' in source
    assert "sym_b, name_b = str(row_b.get('Symbol')), get_clean_name(row_b)" in source
    assert "sym, name = str(candidate.get('Symbol')), get_clean_name(candidate)" in source


def test_rogers_disambiguation_against_other_rogers_issuers():
    """ROG (Rogers Corporation) must be unambiguously separated from other Rogers/ROG issuers."""
    synthetic_universe = [
        {'Symbol': 'ROG', 'Security': 'Rogers Corporation', 'resolved_name': 'Rogers Corporation', 'resolved_exchange': 'NYQ'},
        {'Symbol': 'ROG.SW', 'Security': 'Roche Holding AG', 'resolved_name': 'Roche', 'resolved_exchange': 'EBS'},
        {'Symbol': 'RCI.B.TO', 'Security': 'ROGERS COMMUNICATIONS NON-VOTING I', 'resolved_name': 'ROGERS COMMUNICATIONS NON-VOTING I', 'resolved_exchange': 'TOR'},
        {'Symbol': 'RSI.TO', 'Security': 'Rogers Sugar Inc.', 'resolved_name': 'Rogers Sugar Inc.', 'resolved_exchange': 'TOR'},
    ]
    exact_rog = [r for r in synthetic_universe if r['Symbol'] == 'ROG']
    assert len(exact_rog) == 1
    assert get_clean_name(exact_rog[0]) == 'Rogers Corporation'

    # Other issuers must never resolve to Rogers Corporation
    for other in synthetic_universe[1:]:
        assert other['Symbol'] != 'ROG'
        assert get_clean_name(other) != 'Rogers Corporation'


@pytest.mark.skipif(
    not (ROOT / 'static/logos/ROG.png').exists(),
    reason='Private first-party brand asset static/logos/ROG.png is excluded from public repo; verified locally in staging (see ROGERS_TEST_REPORT.md)',
)
def test_rogers_cached_logo_is_official_wordmark_not_portrait():
    # First-party asset: https://www.rogerscorp.com/-/media/project/rogerscorp/images/logo/logo-xl.png
    rog_path = ROOT / 'static/logos/ROG.png'
    assert rog_path.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    image = Image.open(rog_path).convert('RGB')
    assert image.size == (355, 54)
    assert image.width / image.height > 5
    assert image.getpixel((image.width - 1, 0)) == (255, 255, 255)
    assert image.getpixel((95, 18)) != (255, 255, 255)
