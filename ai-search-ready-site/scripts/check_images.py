#!/usr/bin/env python3
"""
check_images.py: refuse images that will hurt a deployed site.

Run it on the folder you publish (or your source folder) before every deploy:

  1. Inline data: images. Any base64 data:image/... in HTML, CSS, JS, JSX or JSON
     over --max-inline-kb (default 2 KB, so tiny icons pass) is an error. Inlined
     screenshots are how a homepage grows to megabytes that crawlers truncate.
  2. Case-exact paths. Every image path referenced from those files must match
     the spelling on disk component by component. macOS and Windows disks are
     case-insensitive, most hosts (Netlify, Vercel, Cloudflare Pages, GitHub
     Pages, any Linux server) are not: "img/Hero.jpg" works locally and 404s live.
  3. Missing and empty files. A referenced file that does not exist, or any
     image file of 0 bytes.
  4. Location data. JPEG Exif GPS and XMP, PNG eXIf / iTXt / zTXt raw profiles,
     WebP EXIF/XMP, and a best-effort byte scan for HEIC/AVIF/TIFF. Phone photos
     carry the place they were taken; publishing one can publish your address.
     Inline data: images are decoded and checked too.

Optional: --max-image-kb N warns about image files larger than N KB.

Standard library only. Python 3.9+. Exit status 1 when any error is found, 2 when
the folder itself cannot be checked. Unreadable files and broken links are warnings.

Usage:
  python3 check_images.py public/
  python3 check_images.py . --source src/site-data.jsx --site-url https://example.com
  python3 check_images.py public/ --json > image-report.json
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import struct
import sys
import urllib.parse
import zlib
from typing import Any, Dict, List, Optional, Tuple

TEXT_EXTS = (".html", ".htm", ".css", ".scss", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
             ".json", ".md", ".mdx", ".vue", ".svelte", ".astro", ".xml", ".txt", ".webmanifest")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg", ".ico", ".heic", ".heif", ".tif", ".tiff", ".bmp")
SKIP_DIRS = {"node_modules", ".git", ".hg", ".svn", "__pycache__", ".netlify", ".vercel", ".wrangler", ".cache"}

DATA_URI_RE = re.compile(r"data:image/([a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\\]+)")
ATTR_RE = re.compile(r"""\b(?:src|href|poster|data-src|data-original|content|xlink:href)\s*=\s*["']([^"'<>]+)["']""", re.I)
SRCSET_RE = re.compile(r"""\b(?:srcset|data-srcset)\s*=\s*["']([^"']+)["']""", re.I)
CSS_URL_RE = re.compile(r"""url\(\s*['"]?([^'")]+?)['"]?\s*\)""", re.I)
QUOTED_RE = re.compile(r"""["'`]([^"'`\s<>(){}]+\.(?:png|jpe?g|gif|webp|avif|svg|ico|heic|heif|tiff?|bmp))(?:[?#][^"'`\s]*)?["'`]""", re.I)
MD_IMG_RE = re.compile(r"""!\[[^\]]*\]\(\s*<?([^)\s>]+)>?""")


# --------------------------------------------------------------------------- location detection

GPS_COORD_TAGS = (0x0002, 0x0004)          # GPSLatitude, GPSLongitude
GPS_IFD_POINTER = 0x8825


def tiff_gps(t: bytes) -> Optional[str]:
    """Inspect a TIFF/Exif block. Returns 'coordinates' when the GPS IFD holds a
    latitude or longitude, 'gps-ifd' when a GPS IFD exists without them, else None."""
    if len(t) < 8 or t[:2] not in (b"II", b"MM"):
        return None
    end = "<" if t[:2] == b"II" else ">"
    try:
        if struct.unpack(end + "H", t[2:4])[0] != 42:
            return None
        ifd0 = struct.unpack(end + "I", t[4:8])[0]
        if ifd0 + 2 > len(t):
            return None
        n = struct.unpack(end + "H", t[ifd0:ifd0 + 2])[0]
        gps_off = None
        for k in range(min(n, 512)):
            e = t[ifd0 + 2 + 12 * k: ifd0 + 14 + 12 * k]
            if len(e) < 12:
                break
            tag = struct.unpack(end + "H", e[:2])[0]
            if tag == GPS_IFD_POINTER:
                gps_off = struct.unpack(end + "I", e[8:12])[0]
                break
        if gps_off is None:
            return None
        if gps_off + 2 > len(t):
            return "gps-ifd"
        m = struct.unpack(end + "H", t[gps_off:gps_off + 2])[0]
        for k in range(min(m, 512)):
            e = t[gps_off + 2 + 12 * k: gps_off + 14 + 12 * k]
            if len(e) < 12:
                break
            if struct.unpack(end + "H", e[:2])[0] in GPS_COORD_TAGS:
                return "coordinates"
        return "gps-ifd"
    except struct.error:
        return None


def xmp_has_gps(b: bytes) -> bool:
    return b"GPSLatitude" in b or b"GPSLongitude" in b


def _raw_profile_exif(text: bytes) -> Optional[str]:
    """ImageMagick stores Exif in PNG text chunks as 'Raw profile type exif':
    '\\nexif\\n   1234\\n4578696600...' (hex). Decode and inspect it."""
    lines = text.strip().split(b"\n")
    if len(lines) < 3:
        return None
    hexdata = b"".join(l.strip() for l in lines[2:])
    try:
        blob = bytes.fromhex(hexdata.decode("ascii"))
    except ValueError:
        return None
    i = blob.find(b"Exif\x00\x00")
    return tiff_gps(blob[i + 6:] if i >= 0 else blob)


def location_tag(b: bytes) -> Optional[Tuple[str, str]]:
    """Return (where, kind) when picture bytes carry a location, else None.
    kind is 'coordinates', 'gps-ifd' (GPS block without coordinates) or 'xmp'."""
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        i = 8
        while i + 8 <= len(b):
            ln, kind = struct.unpack(">I4s", b[i:i + 8])
            data = b[i + 8:i + 8 + ln]
            if kind == b"eXIf":
                r = tiff_gps(data)
                if r:
                    return ("PNG eXIf chunk", r)
            elif kind in (b"iTXt", b"tEXt", b"zTXt"):
                key, _, rest = data.partition(b"\x00")
                text = rest
                try:
                    if kind == b"zTXt":
                        text = zlib.decompress(rest[1:])
                    elif kind == b"iTXt":
                        comp_flag = rest[0:1]
                        after = rest[2:]
                        _lang, _, after = after.partition(b"\x00")
                        _tkey, _, text = after.partition(b"\x00")
                        if comp_flag == b"\x01":
                            text = zlib.decompress(text)
                except (zlib.error, IndexError):
                    text = rest
                if key.lower().startswith(b"raw profile type") and (b"exif" in key.lower() or b"app1" in key.lower()):
                    r = _raw_profile_exif(text)
                    if r:
                        return ("PNG %s raw Exif profile" % kind.decode(), r)
                if xmp_has_gps(text):
                    return ("PNG %s (XMP)" % kind.decode(), "xmp")
            elif kind == b"IEND":
                break
            i += 12 + ln
        return None
    if b[:2] == b"\xff\xd8":
        i = 2
        while i + 4 <= len(b) and b[i] == 0xFF:
            while i + 1 < len(b) and b[i + 1] == 0xFF:     # fill bytes before a marker
                i += 1
            if i + 4 > len(b):
                break
            marker = b[i + 1]
            if marker == 0xDA:                               # start of scan: no more metadata
                break
            if marker == 0xD8 or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            ln = struct.unpack(">H", b[i + 2:i + 4])[0]
            seg = b[i + 4:i + 2 + ln]
            if marker == 0xE1:
                if seg[:6] == b"Exif\x00\x00":
                    r = tiff_gps(seg[6:])
                    if r:
                        return ("JPEG APP1 Exif", r)
                elif seg[:4] == b"http" and xmp_has_gps(seg):
                    return ("JPEG APP1 XMP", "xmp")
            i += 2 + ln
        return None
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        i = 12
        while i + 8 <= len(b):
            kind = b[i:i + 4]
            ln = struct.unpack("<I", b[i + 4:i + 8])[0]
            data = b[i + 8:i + 8 + ln]
            if kind == b"EXIF":
                r = tiff_gps(data[6:] if data[:6] == b"Exif\x00\x00" else data)
                if r:
                    return ("WebP EXIF chunk", r)
            elif kind == b"XMP " and xmp_has_gps(data):
                return ("WebP XMP chunk", "xmp")
            i += 8 + ln + (ln & 1)
        return None
    if b[:4] in (b"II*\x00", b"MM\x00*"):
        r = tiff_gps(b)
        return ("TIFF", r) if r else None
    # HEIC/AVIF and anything else: best-effort scan for an embedded Exif block or XMP.
    start = 0
    while True:
        j = b.find(b"Exif\x00\x00", start)
        if j < 0:
            break
        r = tiff_gps(b[j + 6:])
        if r:
            return ("embedded Exif (byte scan)", r)
        start = j + 6
    if xmp_has_gps(b):
        return ("embedded XMP (byte scan)", "xmp")
    return None


# --------------------------------------------------------------------------- reference extraction

def iter_refs(text: str, ext: str) -> List[str]:
    refs: List[str] = []
    if ext in (".html", ".htm", ".vue", ".svelte", ".astro", ".jsx", ".tsx", ".md", ".mdx", ".xml"):
        refs += ATTR_RE.findall(text)
        for srcset in SRCSET_RE.findall(text):
            refs += [part.strip().split()[0] for part in srcset.split(",") if part.strip()]
    if ext in (".css", ".scss", ".html", ".htm", ".vue", ".svelte", ".astro", ".jsx", ".tsx"):
        refs += CSS_URL_RE.findall(text)
    if ext in (".md", ".mdx"):
        # Markdown is often notes, not pages: read real image syntax only, not every quoted
        # or backticked path in the prose (those are examples far more often than references).
        refs += MD_IMG_RE.findall(text)
        return refs
    refs += QUOTED_RE.findall(text)
    return refs


def clean_ref(ref: str, site_hosts: List[str]) -> Optional[str]:
    r = ref.strip()
    if not r or r.startswith(("data:", "#", "mailto:", "tel:", "javascript:", "about:", "blob:")):
        return None
    if "${" in r or "{{" in r or "<%" in r or r.startswith("{"):
        return None                                   # template expression, cannot resolve statically
    if "*" in r or any(c.isspace() for c in r.strip()):
        return None                                   # a glob or prose, not a path
    if r.startswith("//"):
        r = "https:" + r
    if re.match(r"^[a-z][a-z0-9+.-]*:", r, re.I):
        parts = urllib.parse.urlsplit(r)
        if parts.netloc.lower() not in site_hosts:
            return None                               # another site's image
        r = parts.path or "/"
    elif site_hosts and r.split("/", 1)[0].lower() in site_hosts:
        r = "/" + r.split("/", 1)[1] if "/" in r else "/"   # "example.com/og.png" written without a scheme
    r = r.split("#", 1)[0].split("?", 1)[0]
    if not r.lower().endswith(IMAGE_EXTS):
        return None
    return urllib.parse.unquote(r)


def exact_path(root: str, rel: str) -> Tuple[str, Optional[str]]:
    """Walk rel under root comparing each component with os.listdir.
    Returns ('ok', None), ('case', actual_spelling) or ('missing', None)."""
    cur = root
    actual: List[str] = []
    mismatch = False
    for part in [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]:
        if part == "..":
            cur = os.path.dirname(cur)
            actual.append("..")
            continue
        try:
            entries = os.listdir(cur)
        except OSError:
            return ("missing", None)
        if part in entries:
            actual.append(part)
            cur = os.path.join(cur, part)
            continue
        lower = [e for e in entries if e.lower() == part.lower()]
        if not lower:
            return ("missing", None)
        mismatch = True
        actual.append(lower[0])
        cur = os.path.join(cur, lower[0])
    if not os.path.isfile(cur):
        return ("missing", None)
    return ("case", "/".join(actual)) if mismatch else ("ok", None)


# --------------------------------------------------------------------------- the check

def walk_files(root: str) -> List[str]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(filenames):
            out.append(os.path.join(dirpath, name))
    return out


def check(root: str, sources: List[str], site_hosts: List[str], max_inline_kb: float,
          max_image_kb: float, max_text_mb: float = 50.0) -> Dict[str, Any]:
    root = os.path.abspath(root)
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    stats = {"text_files": 0, "image_files": 0, "references": 0, "inline_images": 0}

    def rel(p: str) -> str:
        return os.path.relpath(p, root).replace(os.sep, "/")

    files = walk_files(root)
    text_files = [f for f in files if f.lower().endswith(TEXT_EXTS)]
    for s in sources:
        full = os.path.abspath(s)
        if full not in text_files:
            text_files.append(full)
    seen_refs: Dict[Tuple[str, str], bool] = {}

    for tf in text_files:
        try:
            if os.path.getsize(tf) > max_text_mb * 1_000_000:
                warnings.append({"file": rel(tf), "problem": "skipped: larger than %s MB" % max_text_mb})
                continue
            with open(tf, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError as e:
            warnings.append({"file": rel(tf), "problem": "unreadable (%s)" % (e.strerror or e)})
            continue
        stats["text_files"] += 1
        ext = os.path.splitext(tf)[1].lower()

        for k, m in enumerate(DATA_URI_RE.finditer(text), 1):
            stats["inline_images"] += 1
            payload = m.group(2).replace("\\/", "/").replace("\\", "")
            size = len(payload) * 3 // 4
            line = text.count("\n", 0, m.start()) + 1
            if size > max_inline_kb * 1024:
                errors.append({"file": rel(tf), "line": line, "problem": "inline data:image/%s of %s bytes; save it as a "
                               "file and reference it by URL" % (m.group(1), format(size, ","))})
            try:
                raw = base64.b64decode(payload + "=" * (-len(payload) % 4))
            except (ValueError, TypeError):
                raw = b""
            loc = location_tag(raw) if raw else None
            if loc and loc[1] != "gps-ifd":
                errors.append({"file": rel(tf), "line": line, "problem": "inline picture %d carries a location (%s, %s)"
                               % (k, loc[0], loc[1])})

        for ref in iter_refs(text, ext):
            r = clean_ref(ref, site_hosts)
            if not r:
                continue
            key = (os.path.dirname(tf), r)
            if key in seen_refs:
                continue
            seen_refs[key] = True
            stats["references"] += 1
            if r.startswith("/"):
                candidates = [(root, r.lstrip("/"))]
            else:
                candidates = [(os.path.dirname(tf), r), (root, r)]   # relative to the file, then to the site root
            results = [(base, cand, exact_path(base, cand)) for base, cand in candidates]
            if any(res[0] == "ok" for _, _, res in results):
                continue
            case_hits = [(base, cand, res) for base, cand, res in results if res[0] == "case"]
            if case_hits:
                base, cand, res = case_hits[0]
                errors.append({"file": rel(tf), "ref": ref, "problem": "case mismatch: disk spells it %s; works on macOS "
                               "and Windows, 404s on case-sensitive hosts" % rel(os.path.join(base, res[1]))})
            else:
                errors.append({"file": rel(tf), "ref": ref, "problem": "referenced image not found"})

    for f in files:
        if not f.lower().endswith(IMAGE_EXTS):
            continue
        stats["image_files"] += 1
        try:
            size = os.path.getsize(f)
        except OSError as e:                      # a broken symlink, or a file removed mid-run
            warnings.append({"file": rel(f), "problem": "unreadable or broken link (%s)" % (e.strerror or e)})
            continue
        if size == 0:
            errors.append({"file": rel(f), "problem": "empty file (0 bytes)"})
            continue
        if max_image_kb and size > max_image_kb * 1024:
            warnings.append({"file": rel(f), "problem": "%s KB, over the %s KB budget" % (size // 1024, max_image_kb)})
        if f.lower().endswith(".svg"):
            continue
        try:
            with open(f, "rb") as fh:
                data = fh.read()
        except OSError as e:
            warnings.append({"file": rel(f), "problem": "unreadable (%s)" % (e.strerror or e)})
            continue
        loc = location_tag(data)
        if loc:
            if loc[1] == "gps-ifd":
                warnings.append({"file": rel(f), "problem": "has a GPS block without coordinates (%s); strip metadata "
                                 "to be safe" % loc[0]})
            else:
                errors.append({"file": rel(f), "problem": "carries a location (%s, %s); strip metadata before "
                               "publishing" % (loc[0], loc[1])})
    return {"root": os.path.basename(root) or root, "stats": stats, "errors": errors, "warnings": warnings}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Check a site folder for images that will hurt it once deployed.")
    ap.add_argument("root", help="folder to check (the publish folder, or the source root)")
    ap.add_argument("--source", action="append", default=[], help="extra text file to scan for image references")
    ap.add_argument("--site-url", action="append", default=[],
                    help="your site's URL; absolute image URLs on this host are checked as local files")
    ap.add_argument("--max-inline-kb", type=float, default=2.0, help="largest inline data: image allowed (KB)")
    ap.add_argument("--max-image-kb", type=float, default=0, help="warn about image files over this size (0 = off)")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    args = ap.parse_args(argv)

    if not os.path.isdir(args.root):
        print("ERROR: %s is not a folder" % args.root, file=sys.stderr)
        return 2
    hosts = [urllib.parse.urlsplit(u if "://" in u else "https://" + u).netloc.lower() for u in args.site_url]
    report = check(args.root, args.source, hosts, args.max_inline_kb, args.max_image_kb)
    if args.json:
        print(json.dumps(report, indent=1))
    else:
        s = report["stats"]
        print("Checked %d text files, %d image files, %d image references, %d inline images."
              % (s["text_files"], s["image_files"], s["references"], s["inline_images"]))
        for e in report["errors"]:
            where = e["file"] + (":%d" % e["line"] if "line" in e else "")
            print("ERROR   %s  %s%s" % (where, e["problem"], ("  (ref: %s)" % e["ref"]) if "ref" in e else ""))
        for w in report["warnings"]:
            print("warning %s  %s" % (w["file"], w["problem"]))
        print("%d error(s), %d warning(s)." % (len(report["errors"]), len(report["warnings"])))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
