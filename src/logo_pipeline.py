"""AP3 Complete Logo Audit, SSRF-safe acquisition, SVG sanitization, manifest & contact sheets.

Never guesses <company>.com or <ticker>.com domains and never blindly skips existing logos.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import urllib.parse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont, ImageStat

ALLOWED_IMAGE_CONTENT_TYPES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/webp",
    "image/x-icon",
    "image/vnd.microsoft.icon",
    "image/gif",
    "image/svg+xml",
}
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024  # 2 MiB hard cap

SVG_DANGEROUS_PATTERNS = [
    re.compile(r"<script\b", re.IGNORECASE),
    re.compile(r"\bon[a-z]+\s*=", re.IGNORECASE),
    re.compile(r"javascript\s*:", re.IGNORECASE),
    re.compile(r"<foreignObject\b", re.IGNORECASE),
    re.compile(r"(?:href|xlink:href)\s*=\s*['\"]\s*https?://", re.IGNORECASE),
]


def safe_filename_stem(symbol: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(symbol or "").strip())


def compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    """Perceptual difference hash for detecting duplicate/generic globe icons across differing encodings.

    Composites RGBA onto white before grayscale conversion so dark-on-transparent genuine logos
    do not collapse to 0000000000000000.
    """
    rgba = img.convert("RGBA")
    bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    bg.alpha_composite(rgba)
    gray = bg.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())
    bits = []
    for row in range(hash_size):
        for col in range(hash_size):
            left = pixels[row * (hash_size + 1) + col]
            right = pixels[row * (hash_size + 1) + col + 1]
            bits.append("1" if left > right else "0")
    return f"{int(''.join(bits), 2):0{hash_size * hash_size // 4}x}"


def sanitize_svg(svg_text: str) -> Tuple[bool, str, str]:
    """Validate & sanitize SVG content. Rejects scripts, event handlers, foreignObject, and external refs."""
    for pat in SVG_DANGEROUS_PATTERNS:
        if pat.search(svg_text):
            return False, "", f"blocked_unsafe_svg_pattern:{pat.pattern}"
    cleaned = re.sub(r"<!DOCTYPE[^>]*>", "", svg_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"<!ENTITY[^>]*>", "", cleaned, flags=re.IGNORECASE)
    return True, cleaned, "ok"


def validate_safe_external_url(url: str) -> Tuple[bool, str]:
    """SSRF guard: allow only http/https to publicly routable IP addresses (no localhost/RFC1918/metadata)."""
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False, "invalid_url"
    if parsed.scheme not in {"http", "https"}:
        return False, f"disallowed_scheme:{parsed.scheme}"
    host = parsed.hostname
    if not host:
        return False, "missing_host"
    if host.lower() in {"localhost", "metadata.google.internal"}:
        return False, "blocked_host"
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False, "dns_failed"
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, "invalid_ip"
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False, f"blocked_nonpublic_ip:{ip_str}"
    return True, "ok"


def detect_magic_mime(data: bytes) -> Optional[str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    head = data[:256].lstrip()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in data[:1024].lower()):
        return "image/svg+xml"
    return None


def safe_fetch_bytes(url: str, timeout: float = 8.0, session: Optional[requests.Session] = None) -> Tuple[Optional[bytes], Optional[str], str]:
    """Download image bytes with SSRF guard, redirect re-validation, Content-Type and size caps."""
    sess = session or requests.Session()
    sess.headers.setdefault("User-Agent", "Schatzsuche40LogoAudit/1.0 (+https://schatzsuche40.de)")
    cur_url = url
    for _ in range(4):
        ok, reason = validate_safe_external_url(cur_url)
        if not ok:
            return None, None, f"ssrf_blocked:{reason}"
        try:
            resp = sess.get(cur_url, timeout=timeout, stream=True, allow_redirects=False)
        except Exception as exc:
            return None, None, f"fetch_error:{type(exc).__name__}"
        if resp.status_code in {301, 302, 303, 307, 308}:
            loc = resp.headers.get("Location")
            if not loc:
                return None, None, "redirect_no_location"
            cur_url = urllib.parse.urljoin(cur_url, loc)
            continue
        if resp.status_code != 200:
            return None, None, f"http_{resp.status_code}"
        ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        buf = bytearray()
        for chunk in resp.iter_content(chunk_size=16384):
            buf.extend(chunk)
            if len(buf) > MAX_DOWNLOAD_BYTES:
                return None, None, "file_too_large"
        raw = bytes(buf)
        magic = detect_magic_mime(raw)
        if not magic:
            return None, None, f"invalid_magic:{ctype}"
        if ctype and ctype not in ALLOWED_IMAGE_CONTENT_TYPES and not ctype.startswith("image/"):
            return None, None, f"disallowed_content_type:{ctype}"
        return raw, magic, "ok"
    return None, None, "too_many_redirects"


def discover_official_logo_candidates(website_url: str, timeout: float = 7.0, session: Optional[requests.Session] = None) -> List[str]:
    """Extract official logo/touch-icon URLs ONLY from the verified company website HTML (no domain guessing)."""
    if not website_url:
        return []
    url = website_url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    ok, _ = validate_safe_external_url(url)
    if not ok:
        return []
    sess = session or requests.Session()
    sess.headers.setdefault("User-Agent", "Mozilla/5.0 (compatible; Schatzsuche40LogoAudit/1.0)")
    try:
        resp = sess.get(url, timeout=timeout, allow_redirects=True)
        if resp.status_code != 200 or "text/html" not in (resp.headers.get("Content-Type") or "").lower():
            return []
        base = resp.url
        soup = BeautifulSoup(resp.text[:300000], "html.parser")
    except Exception:
        return []

    found: List[Tuple[int, str]] = []
    # Priority 1: apple-touch-icon & high-res PNG icons
    for link in soup.find_all("link", href=True):
        rel = " ".join(link.get("rel") or []).lower()
        href = urllib.parse.urljoin(base, link["href"].strip())
        if "apple-touch-icon" in rel:
            sizes = str(link.get("sizes") or "")
            px = int(sizes.split("x")[0]) if "x" in sizes and sizes.split("x")[0].isdigit() else 180
            found.append((100 + px, href))
        elif "icon" in rel:
            sizes = str(link.get("sizes") or "")
            px = int(sizes.split("x")[0]) if "x" in sizes and sizes.split("x")[0].isdigit() else 32
            if not href.lower().endswith(".svg"):
                found.append((20 + px, href))

    # Priority 2: JSON-LD Organization.logo
    for script in soup.find_all("script", type="application/ld+json"):
        raw = (script.string or "").strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        items = obj if isinstance(obj, list) else [obj]
        for item in items:
            if not isinstance(item, dict):
                continue
            graph = item.get("@graph") if isinstance(item.get("@graph"), list) else [item]
            for node in graph:
                if not isinstance(node, dict):
                    continue
                raw_t = node.get("@type")
                node_types = raw_t if isinstance(raw_t, list) else [raw_t]
                if any(t in {"Organization", "Corporation"} for t in node_types if isinstance(t, str)):
                    lg = node.get("logo")
                    if isinstance(lg, str):
                        found.append((250, urllib.parse.urljoin(base, lg)))
                    elif isinstance(lg, dict) and isinstance(lg.get("url"), str):
                        found.append((250, urllib.parse.urljoin(base, lg["url"])))

    # Priority 3: og:image only if filename contains 'logo'
    og = soup.find("meta", property="og:image")
    if og and og.get("content") and "logo" in og["content"].lower():
        found.append((90, urllib.parse.urljoin(base, og["content"].strip())))

    # Dedupe preserving highest priority first
    found.sort(key=lambda x: -x[0])
    seen: set[str] = set()
    out: List[str] = []
    for _, href in found:
        if href not in seen and href.startswith(("http://", "https://")):
            seen.add(href)
            out.append(href)
    return out[:6]


def inspect_local_logo_file(path: Path) -> Dict[str, Any]:
    """Forensically inspect one local logo file (magic bytes, decode, alpha, contrast, white-box, dHash)."""
    size = path.stat().st_size
    if size == 0:
        return {"valid": False, "issue": "zero_byte", "size_bytes": 0}
    raw = path.read_bytes()
    magic = detect_magic_mime(raw)
    sha = compute_sha256_bytes(raw)
    if magic is None:
        return {"valid": False, "issue": "invalid_magic_bytes", "size_bytes": size, "sha256": sha}
    try:
        img = Image.open(BytesIO(raw))
        img.verify()
        img = Image.open(BytesIO(raw)).convert("RGBA")
    except Exception as exc:
        return {"valid": False, "issue": f"corrupt_decode:{type(exc).__name__}", "size_bytes": size, "sha256": sha, "mime_type": magic}

    w, h = img.size
    aspect = round(w / max(1, h), 3)
    dhash = compute_dhash(img)
    alpha = img.getchannel("A")
    a_bbox = alpha.getbbox()
    if a_bbox is None:
        return {"valid": False, "issue": "fully_transparent", "size_bytes": size, "sha256": sha, "mime_type": magic, "width": w, "height": h, "dhash": dhash}

    # Estimate luminance & white-box / low-contrast-on-dark risk
    small = img.resize((32, 32), Image.Resampling.BILINEAR)
    px = list(small.getdata())
    trans_frac = sum(1 for (_, _, _, a) in px if a < 32) / len(px)
    opaque = [(r, g, b) for (r, g, b, a) in px if a >= 128]
    mean_luma = (sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b in opaque) / len(opaque)) if opaque else 0.0
    corners = [px[0], px[31], px[31 * 32], px[32 * 32 - 1]]
    white_corners = sum(1 for (r, g, b, a) in corners if a > 220 and r > 240 and g > 240 and b > 240)

    issues = []
    if w < 32 or h < 32:
        issues.append("tiny_icon_lt32px")
    elif w <= 64 and h <= 64:
        issues.append("small_icon_le64px")
    if trans_frac > 0.15 and mean_luma < 65:
        issues.append("dark_on_transparent_low_contrast")
    if white_corners == 4 and aspect < 1.8:
        issues.append("opaque_white_box")
    if aspect > 8.0 or aspect < 0.15:
        issues.append("extreme_aspect_ratio")
    if path.suffix.lower() == ".png" and magic == "image/jpeg":
        issues.append("jpeg_photo_disguised_as_png")
    if aspect < 0.85 and trans_frac < 0.05:
        issues.append("suspect_portrait_photo")

    return {
        "valid": True,
        "issue": ",".join(issues),
        "size_bytes": size,
        "sha256": sha,
        "dhash": dhash,
        "mime_type": magic,
        "width": w,
        "height": h,
        "aspect": aspect,
        "mean_luma": round(mean_luma, 1),
        "trans_frac": round(trans_frac, 3),
    }


def audit_all_logos(
    stock_df: pd.DataFrame,
    logo_dir: Path,
    *,
    website_map: Optional[Dict[str, Dict[str, Any]]] = None,
    official_known_ok: Optional[Dict[str, str]] = None,
    confirmed_wrong_ids: Optional[set[str]] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Audit EVERY row in stock_df + EVERY file in logo_dir (never skips existing logos)."""
    wmap = website_map or {}
    known_ok = official_known_ok or {}
    wrong_ids = {str(x).strip().upper() for x in (confirmed_wrong_ids or set()) if str(x).strip()}

    # 1. Inspect every physical file in logo_dir
    file_info: Dict[str, Dict[str, Any]] = {}
    sha_counts: Counter[str] = Counter()
    dhash_counts: Counter[str] = Counter()
    for p in sorted(logo_dir.glob("*")):
        if not p.is_file():
            continue
        info = inspect_local_logo_file(p)
        info["path"] = str(p.relative_to(logo_dir.parents[1])) if "static" in p.parts else str(p)
        file_info[p.stem] = info
        if info.get("sha256"):
            sha_counts[info["sha256"]] += 1
        if info.get("dhash"):
            dhash_counts[info["dhash"]] += 1

    # Map duplicate hashes across DISTINCT companies to detect generic globe/fallback reuse (>= 3 distinct companies!)
    # Legitimate share classes of the same company (e.g. GOOG/GOOGL, FOX/FOXA) share a logo cleanly.
    sha_companies: Dict[str, set[str]] = defaultdict(set)
    dhash_companies: Dict[str, set[str]] = defaultdict(set)
    for _, srow in stock_df.iterrows():
        sym = str(srow.get("Symbol") or "").strip()
        yt = str(srow.get("valid_yahoo_ticker") or sym).strip()
        raw_name = str(srow.get("resolved_name") or srow.get("Security") or sym).strip().upper()
        co_key = re.sub(r"[^A-Z0-9]+", "", re.sub(r"\b(INC|CORP|CORPORATION|LTD|LIMITED|PLC|AG|SE|SA|NV|CLASS [A-C]|CL [A-C])\b", "", raw_name)) or yt
        matched_stem = next((c for c in (yt, sym, safe_filename_stem(yt), safe_filename_stem(sym)) if c and c in file_info), None)
        if matched_stem:
            fi = file_info[matched_stem]
            if fi.get("sha256"):
                sha_companies[fi["sha256"]].add(co_key)
            if fi.get("dhash"):
                dhash_companies[fi["dhash"]].add(co_key)

    dup_shas = {h for h, cos in sha_companies.items() if len(cos) >= 3}
    dup_dhashes = {h for h, cos in dhash_companies.items() if len(cos) >= 4}

    rows: List[Dict[str, Any]] = []
    seen_stems: set[str] = set()
    now_iso = datetime.now(timezone.utc).isoformat()

    for _, srow in stock_df.iterrows():
        sym = str(srow.get("Symbol") or "").strip()
        yt = str(srow.get("valid_yahoo_ticker") or sym).strip()
        name = str(srow.get("resolved_name") or srow.get("Security") or sym).strip()
        wm = wmap.get(yt) or wmap.get(sym) or {}
        website = str(wm.get("website") or "").strip()
        domain = urllib.parse.urlparse(website if website.startswith("http") else f"https://{website}").hostname if website else ""

        # Match existing file (prefer exact yt, then sym, then sanitized)
        matched_stem = None
        for cand in (yt, sym, safe_filename_stem(yt), safe_filename_stem(sym)):
            if cand and cand in file_info:
                matched_stem = cand
                break
        if matched_stem is None and "." in sym and sym.split(".")[0] in file_info:
            # Ambiguous fallback match (e.g. different exchange sharing base symbol!)
            matched_stem = sym.split(".")[0]
            fallback_base_match = True
        else:
            fallback_base_match = False

        notes: List[str] = []
        if matched_stem is None:
            status = "MISSING"
            info = {}
            notes.append("no_local_file")
        else:
            seen_stems.add(matched_stem)
            info = file_info[matched_stem]
            if yt.upper() in wrong_ids or sym.upper() in wrong_ids:
                status = "REPLACE"
                notes.append("visual_audit_confirmed_wrong_identity")
            elif not info.get("valid"):
                status = "REPLACE"
                notes.append(info.get("issue") or "corrupt_file")
            elif fallback_base_match:
                status = "AMBIGUOUS"
                notes.append(f"base_symbol_fallback:{matched_stem}")
            elif info.get("sha256") in dup_shas:
                status = "REPLACE"
                notes.append(f"duplicate_sha256_x{sha_counts[info['sha256']]}")
            elif info.get("dhash") in dup_dhashes:
                status = "REPLACE"
                notes.append(f"generic_duplicate_dhash_x{dhash_counts[info['dhash']]}")
            elif "tiny_icon_lt32px" in (info.get("issue") or ""):
                status = "REPLACE"
                notes.append("tiny_icon_lt32px")
            elif "jpeg_photo_disguised_as_png" in (info.get("issue") or "") or "suspect_portrait_photo" in (info.get("issue") or ""):
                status = "REPLACE"
                notes.append(info["issue"])
            else:
                if info.get("issue"):
                    notes.append(info["issue"])
                if yt in known_ok or sym in known_ok:
                    status = "OK"
                    notes.append("verified_first_party_or_curated")
                else:
                    # Existing valid non-duplicate file awaiting domain/source verification
                    status = "OK"
                    notes.append("legacy_valid_needs_source_review")

        src_url = known_ok.get(yt) or known_ok.get(sym) or ("legacy_local_unattributed" if matched_stem else "")
        rights = "VERIFIED_BRAND_ASSET" if (yt in known_ok or sym in known_ok) else ("LEGACY_UNVERIFIED_ATTRIBUTION" if matched_stem else "NONE")

        rows.append({
            "company_id": yt,
            "symbol": sym,
            "valid_yahoo_ticker": yt,
            "official_name": name,
            "verified_domain": domain or "",
            "logo_source_url": src_url,
            "rights_status": rights,
            "fetched_at": now_iso if matched_stem else "",
            "local_path": info.get("path", ""),
            "sha256": info.get("sha256", ""),
            "dhash": info.get("dhash", ""),
            "mime_type": info.get("mime_type", ""),
            "width": info.get("width", 0),
            "height": info.get("height", 0),
            "size_bytes": info.get("size_bytes", 0),
            "status": status,
            "audit_notes": ";".join(notes),
        })

    audit_df = pd.DataFrame(rows)
    orphan_files = sorted(set(file_info.keys()) - seen_stems)
    summary = {
        "timestamp_utc": now_iso,
        "total_listings_audited": len(audit_df),
        "total_logo_files_on_disk": len(file_info),
        "orphan_logo_files": len(orphan_files),
        "orphan_sample": orphan_files[:20],
        "status_counts": audit_df["status"].value_counts().to_dict(),
        "duplicate_sha256_clusters": {h[:12]: int(c) for h, c in sha_counts.items() if c >= 3},
        "duplicate_dhash_clusters": {h: int(c) for h, c in dhash_counts.items() if c >= 4},
        "rights_counts": audit_df["rights_status"].value_counts().to_dict(),
    }
    return audit_df, summary


def build_contact_sheet(
    items: List[Dict[str, Any]],
    out_path: Path,
    *,
    title: str,
    cols: int = 8,
    cell_w: int = 160,
    cell_h: int = 130,
) -> None:
    """Render visual contact sheet PNG on dark card background for fast human/agent QA."""
    if not items:
        return
    rows_n = (len(items) + cols - 1) // cols
    header_h = 56
    W = cols * cell_w + 20
    H = header_h + rows_n * cell_h + 20
    canvas = Image.new("RGB", (W, H), (15, 23, 42))
    draw = ImageDraw.Draw(canvas)
    try:
        f_title = ImageFont.truetype("arial.ttf", 22)
        f_lbl = ImageFont.truetype("arial.ttf", 12)
    except Exception:
        f_title = ImageFont.load_default()
        f_lbl = ImageFont.load_default()

    draw.text((16, 16), f"{title} ({len(items)} items)", fill=(248, 250, 252), font=f_title)
    status_colors = {
        "OK": (16, 185, 129),
        "REPLACE": (245, 158, 11),
        "MISSING": (239, 68, 68),
        "AMBIGUOUS": (168, 85, 247),
        "RIGHTS_HOLD": (148, 163, 184),
    }

    for idx, item in enumerate(items):
        r, c = divmod(idx, cols)
        x0 = 10 + c * cell_w
        y0 = header_h + r * cell_h
        st = str(item.get("status") or "MISSING").upper()
        bcol = status_colors.get(st, (100, 116, 139))
        draw.rounded_rectangle([x0 + 4, y0 + 4, x0 + cell_w - 4, y0 + cell_h - 4], radius=8, fill=(30, 41, 59), outline=bcol, width=2)

        lp = item.get("local_path_abs")
        if lp and Path(lp).exists():
            try:
                im = Image.open(lp).convert("RGBA")
                scale = min((cell_w - 28) / max(1, im.width), (cell_h - 52) / max(1, im.height))
                nw, nh = max(1, int(im.width * scale)), max(1, int(im.height * scale))
                im = im.resize((nw, nh), Image.Resampling.LANCZOS)
                px = x0 + (cell_w - nw) // 2
                py = y0 + 10 + (cell_h - 52 - nh) // 2
                # Dark-mode readable backing pill if logo is very dark transparent
                small_chk = im.resize((24, 24), Image.Resampling.BILINEAR)
                spx = list(small_chk.getdata())
                s_trans = sum(1 for (_, _, _, a) in spx if a < 32) / len(spx)
                s_opaque = [(r, g, b) for (r, g, b, a) in spx if a >= 128]
                s_luma = (sum(0.299 * r + 0.587 * g + 0.114 * b for r, g, b in s_opaque) / len(s_opaque)) if s_opaque else 255.0
                if s_luma < 75 and s_trans > 0.15:
                    draw.rounded_rectangle([px - 6, py - 4, px + nw + 6, py + nh + 4], radius=6, fill=(241, 245, 249))
                canvas_rgba = canvas.convert("RGBA")
                canvas_rgba.alpha_composite(im, (px, py))
                canvas = canvas_rgba.convert("RGB")
                draw = ImageDraw.Draw(canvas)
            except Exception:
                draw.text((x0 + 14, y0 + 40), "ERR", fill=(239, 68, 68), font=f_lbl)
        else:
            draw.text((x0 + 48, y0 + 40), "MISSING", fill=(248, 113, 113), font=f_lbl)

        sym = str(item.get("symbol") or "")[:14]
        lbl = f"{sym} [{st[:4]}]"
        draw.text((x0 + 10, y0 + cell_h - 24), lbl, fill=(226, 232, 240), font=f_lbl)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)
