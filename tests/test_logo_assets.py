from pathlib import Path

from PIL import Image, ImageStat

from core import crop_to_visible_alpha, load_and_fit_logo
from src.logo_pipeline import detect_magic_mime


LOGO_DIR = Path(__file__).resolve().parents[1] / "static" / "logos"


def test_disney_logo_is_visible_company_wordmark_not_portrait():
    logo_path = LOGO_DIR / "DIS.png"
    raw = logo_path.read_bytes()
    assert detect_magic_mime(raw) == "image/png"

    logo = Image.open(logo_path).convert("RGBA")
    width, height = logo.size

    # Official first-party asset from thewaltdisneycompany.com (512x512 D-icon)
    # must never revert to the 250x375 JPEG founder portrait (aspect ~0.67).
    assert width >= 128 and height >= 128
    assert width / height >= 0.9
    assert logo.getchannel("A").getbbox() is not None

    fitted = load_and_fit_logo("DIS", company_name="Walt Disney", max_w=160, max_h=120)
    assert fitted.size[0] <= 160 and fitted.size[1] <= 120


def test_jpmorgan_wordmark_is_cropped_to_visible_pixels_before_scaling():
    logo = Image.open(LOGO_DIR / "JPM.png").convert("RGBA")
    cropped = crop_to_visible_alpha(logo)

    assert logo.size == (400, 400)
    assert cropped.size == (318, 66)
    assert cropped.getchannel("A").getbbox() == (0, 0, 318, 66)


def test_windows_reserved_logo_filename_collision_guard():
    from core import _sanitize_logo_filename

    assert _sanitize_logo_filename("CON") == "_CON"
    assert _sanitize_logo_filename("con.png") == "_con.png"
    assert _sanitize_logo_filename("LPT1") == "_LPT1"
    assert _sanitize_logo_filename("JNJ") == "JNJ"


def test_strict_rights_mode_replaces_unverified_logos_with_monogram(monkeypatch, tmp_path):
    import json
    import core

    manifest_file = tmp_path / "logo_manifest.json"
    manifest_file.write_text(
        json.dumps(
            {
                "entries": {
                    "LEG": {
                        "status": "OK",
                        "rights_status": "LEGACY_UNVERIFIED_ATTRIBUTION",
                        "local_path": "static/logos/AAPL.png",
                    },
                    "VER": {
                        "status": "OK",
                        "rights_status": "VERIFIED_BRAND_ASSET",
                        "local_path": "static/logos/DIS.png",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    monkeypatch.setattr(core, "BASE_DIR", str(tmp_path))
    monkeypatch.setitem(core._LOGO_MANIFEST_CACHE, "mtime", -1.0)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    manifest_file.replace(tmp_path / "data" / "logo_manifest.json")

    # Unverified legacy asset must render neutral monogram badge (not fail, returns RGBA image)
    monogram = core.load_and_fit_logo("LEG", company_name="Legacy Corp", max_w=120, max_h=120)
    assert monogram.mode == "RGBA"
    assert monogram.size[0] <= 120 and monogram.size[1] <= 120

    # Unknown ticker in strict mode also renders neutral monogram badge without legacy disk fallback
    unknown_mono = core.load_and_fit_logo("AAPL", company_name="Apple Inc.", max_w=120, max_h=120)
    assert unknown_mono.mode == "RGBA"
    assert unknown_mono.size[0] <= 120 and unknown_mono.size[1] <= 120
