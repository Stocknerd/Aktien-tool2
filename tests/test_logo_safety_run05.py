"""Logo quality, aspect-ratio containment, collision, and safe file handling tests (AP4 / RUN05)."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

from PIL import Image

import core
from src.logo_pipeline import inspect_local_logo_file, sanitize_svg


def test_contain_scaling_preserves_full_logo_without_clipping(monkeypatch, tmp_path: Path):
    """Wide, tall, and square logos must fit inside max_w x max_h with padding and no clipping."""
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "static" / "logos").mkdir(parents=True, exist_ok=True)
    entries = {}
    for sym, dims in [("WIDE", (400, 80)), ("TALL", (80, 400)), ("SQUARE", (200, 200))]:
        img_path = tmp_path / "static" / "logos" / f"{sym}.png"
        Image.new("RGBA", dims, (16, 120, 200, 255)).save(img_path, format="PNG")
        entries[sym] = {
            "status": "OK",
            "rights_status": "VERIFIED_BRAND_ASSET",
            "local_path": f"static/logos/{sym}.png",
        }
    (tmp_path / "data" / "logo_manifest.json").write_text(json.dumps({"entries": entries}), encoding="utf-8")

    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    monkeypatch.setattr(core, "BASE_DIR", str(tmp_path))
    monkeypatch.setitem(core._LOGO_MANIFEST_CACHE, "mtime", -1.0)

    for sym in ("WIDE", "TALL", "SQUARE"):
        out = core.load_and_fit_logo(sym, company_name=sym, max_w=160, max_h=100, pad=10)
        assert out.mode == "RGBA"
        assert out.size[0] <= 160 and out.size[1] <= 100
        assert out.getchannel("A").getbbox() is not None


def test_ambiguous_and_replace_entries_never_render_raw_file_in_strict_mode(monkeypatch, tmp_path: Path):
    """AMBIGUOUS and REPLACE entries must fall back to neutral monogram in strict mode."""
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "static" / "logos").mkdir(parents=True, exist_ok=True)
    # Create a distinctive bright red 100x100 PNG that must NOT be returned
    raw_png = tmp_path / "static" / "logos" / "SIE.png"
    Image.new("RGBA", (100, 100), (255, 0, 0, 255)).save(raw_png, format="PNG")

    (tmp_path / "data" / "logo_manifest.json").write_text(
        json.dumps(
            {
                "entries": {
                    "SIE": {
                        "status": "AMBIGUOUS",
                        "rights_status": "LEGACY_UNVERIFIED_ATTRIBUTION",
                        "local_path": "static/logos/SIE.png",
                    },
                    "TINY": {
                        "status": "REPLACE",
                        "rights_status": "LEGACY_UNVERIFIED_ATTRIBUTION",
                        "local_path": "static/logos/SIE.png",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    monkeypatch.setattr(core, "BASE_DIR", str(tmp_path))
    monkeypatch.setitem(core._LOGO_MANIFEST_CACHE, "mtime", -1.0)

    for sym in ("SIE", "TINY"):
        out = core.load_and_fit_logo(sym, company_name="Siemens AG", max_w=120, max_h=120)
        # Monogram badge is slate-blue (30, 41, 59), never bright red (255, 0, 0)
        center_px = out.getpixel((out.width // 2, out.height // 2))
        assert center_px[:3] != (255, 0, 0)


def test_case_collision_and_windows_reserved_sanitization():
    for reserved in ("CON", "con", "PRN", "AUX", "NUL", "COM1", "LPT1"):
        san = core._sanitize_logo_filename(reserved)
        assert san.startswith("_"), f"Reserved name {reserved} not prefixed: {san}"
    assert core._sanitize_logo_filename("JNJ") == "JNJ"
    assert core._sanitize_logo_filename("jnj") == "jnj"
    assert core._sanitize_logo_filename("../evil/CON") != "../evil/CON"
    assert ".." not in core._sanitize_logo_filename("../evil")


def test_corrupt_logo_file_and_unsafe_svg_fall_back_safely(monkeypatch, tmp_path: Path):
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "static" / "logos").mkdir(parents=True, exist_ok=True)
    corrupt = tmp_path / "static" / "logos" / "BAD.png"
    corrupt.write_bytes(b"not-a-valid-png-payload")
    assert not inspect_local_logo_file(corrupt)["valid"]

    (tmp_path / "data" / "logo_manifest.json").write_text(
        json.dumps(
            {
                "entries": {
                    "BAD": {
                        "status": "OK",
                        "rights_status": "VERIFIED_BRAND_ASSET",
                        "local_path": "static/logos/BAD.png",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("RIGHTS_ENFORCEMENT_MODE", "strict")
    monkeypatch.setattr(core, "BASE_DIR", str(tmp_path))
    monkeypatch.setitem(core._LOGO_MANIFEST_CACHE, "mtime", -1.0)

    out = core.load_and_fit_logo("BAD", company_name="Bad Corp", max_w=100, max_h=100)
    assert out.mode == "RGBA"
    assert out.size[0] >= 48

    ok_svg, _, _ = sanitize_svg('<svg xmlns="http://www.w3.org/2000/svg"><foreignObject/></svg>')
    assert not ok_svg
