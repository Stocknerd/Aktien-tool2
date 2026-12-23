"""Unit tests for AP3 logo pipeline: SSRF guard, SVG sanitizer, corrupt image detection, monogram fallback."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image

from core import crop_to_visible_alpha, load_and_fit_logo
from src.logo_pipeline import (
    compute_dhash,
    detect_magic_mime,
    discover_official_logo_candidates,
    inspect_local_logo_file,
    sanitize_svg,
    validate_safe_external_url,
)


def test_ssrf_blocks_private_loopback_and_bad_schemes():
    assert not validate_safe_external_url("file:///etc/passwd")[0]
    assert not validate_safe_external_url("ftp://example.com/logo.png")[0]
    assert not validate_safe_external_url("http://127.0.0.1/logo.png")[0]
    assert not validate_safe_external_url("http://localhost/logo.png")[0]
    assert not validate_safe_external_url("http://169.254.169.254/latest/meta-data/")[0]
    assert not validate_safe_external_url("http://10.0.0.1/internal.png")[0]


def test_svg_sanitizer_blocks_xss_and_external_refs():
    ok, _, reason = sanitize_svg('<svg><script>alert(1)</script></svg>')
    assert not ok and "script" in reason
    ok2, _, _ = sanitize_svg('<svg onload="alert(1)"></svg>')
    assert not ok2
    ok3, _, _ = sanitize_svg('<svg><image href="https://evil.test/x.png"/></svg>')
    assert not ok3
    ok4, cleaned, _ = sanitize_svg('<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><circle cx="32" cy="32" r="20"/></svg>')
    assert ok4 and "<circle" in cleaned


def test_detect_magic_mime_and_corrupt_logo_rejection(tmp_path: Path):
    zero = tmp_path / "ZERO.png"
    zero.write_bytes(b"")
    assert not inspect_local_logo_file(zero)["valid"]
    assert inspect_local_logo_file(zero)["issue"] == "zero_byte"

    fake = tmp_path / "FAKE.png"
    fake.write_bytes(b"<html>not an image</html>")
    assert detect_magic_mime(fake.read_bytes()) is None
    assert not inspect_local_logo_file(fake)["valid"]

    buf = BytesIO()
    Image.new("RGBA", (120, 60), (16, 185, 129, 255)).save(buf, format="PNG")
    good = tmp_path / "GOOD.png"
    good.write_bytes(buf.getvalue())
    info = inspect_local_logo_file(good)
    assert info["valid"] and info["mime_type"] == "image/png" and info["width"] == 120


def test_crop_to_visible_alpha_and_monogram_fallback():
    canvas = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    canvas.paste(Image.new("RGBA", (100, 40), (255, 255, 255, 255)), (50, 80))
    cropped = crop_to_visible_alpha(canvas)
    assert cropped.size == (100, 40)

    badge = load_and_fit_logo("NONEXISTENT_XYZ", company_name="Test Corp", max_w=120, max_h=80)
    assert badge.size[0] >= 48 and badge.size[1] >= 48


def test_compute_dhash_distinguishes_dark_on_transparent_logos():
    from PIL import ImageDraw

    a = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
    ImageDraw.Draw(a).rectangle([16, 16, 60, 112], fill=(0, 0, 0, 255))

    b = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
    ImageDraw.Draw(b).ellipse([24, 48, 116, 96], fill=(10, 10, 10, 255))

    ha = compute_dhash(a)
    hb = compute_dhash(b)
    assert ha != "0000000000000000"
    assert hb != "0000000000000000"
    assert ha != hb


def test_discover_official_logo_candidates_handles_jsonld_list_type(monkeypatch):
    import src.logo_pipeline as lp

    class _FakeResp:
        status_code = 200
        url = "https://example.org/"
        headers = {"Content-Type": "text/html; charset=utf-8"}
        text = (
            '<html><head><script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":["Organization","Corporation"],"logo":"/img/official.png"}'
            "</script></head></html>"
        )

    class _FakeSess:
        headers = {}

        def get(self, *args, **kwargs):
            return _FakeResp()

    monkeypatch.setattr(lp, "validate_safe_external_url", lambda url: (True, "ok"))
    cands = discover_official_logo_candidates("https://example.org", session=_FakeSess())
    assert "https://example.org/img/official.png" in cands
