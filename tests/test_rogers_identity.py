"""Guard the exact Rogers (ROG) identity and official logo regression."""
import csv
from pathlib import Path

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


def test_rogers_cached_logo_is_official_wordmark_not_portrait():
    # First-party asset: https://www.rogerscorp.com/-/media/project/rogerscorp/images/logo/logo-xl.png
    image = Image.open(ROOT / 'static/logos/ROG.png').convert('RGB')
    assert image.size == (355, 54)
    assert image.width / image.height > 5
    assert image.getpixel((image.width - 1, 0)) == (255, 255, 255)
    assert image.getpixel((95, 18)) != (255, 255, 255)
