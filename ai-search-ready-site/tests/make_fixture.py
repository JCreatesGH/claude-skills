#!/usr/bin/env python3
"""
Build a small, deliberately broken static site to try the audit on, and the
byte-level image builders the tests use. Everything in it is fictional.

  python3 tests/make_fixture.py /tmp/fixture-site
  python3 tests/make_fixture.py --sample-tree /tmp/sample-site   # source files for site.example.json
  python3 -m http.server 8765 --bind 127.0.0.1 --directory /tmp/fixture-site
  python3 scripts/crawl_audit.py http://127.0.0.1:8765/ --entity "Example Person" --delay 0 --no-probes --out /tmp/audit
  python3 scripts/check_images.py /tmp/fixture-site

What is broken on purpose (each mirrors a real failure):
  index.html   JavaScript-only page: empty #root, the only text is a "requires
               JavaScript" notice inside a <noscript><div> in <head>, which ends
               <head> early so the description, canonical and og:title after it
               are ignored. 150 KB of inline base64 image data. No lang.
  sitemap.xml  stale: lists a slash-less URL (301) and a page that is gone (404).
  blog/first-post/  canonical points at the slash-less URL (301), an <img> whose
               path differs in case from the file on disk, a link to a 404.
  about.html   pictures with GPS location (JPEG Exif, PNG eXIf) and an empty file.
  no robots.txt, no llms.txt, no JSON-LD anywhere.

Python 3.9+, standard library only.
"""
from __future__ import annotations

import base64
import calendar
import io
import os
import struct
import sys
import threading
import zlib
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Iterable, Optional, Tuple

# 8x8 JPEG made for this project (macOS sips from a generated PNG). It already carries
# an Exif block WITHOUT GPS, which is what most edited or exported pictures look like.
TINY_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQAASABIAAD/4QBMRXhpZgAATU0AKgAAAAgAAYdpAAQAAAABAAAAGgAAAAAAA6ABAAMAAAABAAEAAKACAAQAAAAB"
    "AAAACKADAAQAAAABAAAACAAAAAD/7QA4UGhvdG9zaG9wIDMuMAA4QklNBAQAAAAAAAA4QklNBCUAAAAAABDUHYzZjwCyBOmACZjs+EJ+"
    "/8AAEQgACAAIAwEiAAIRAQMRAf/EAB8AAAEFAQEBAQEBAAAAAAAAAAABAgMEBQYHCAkKC//EALUQAAIBAwMCBAMFBQQEAAABfQECAwAE"
    "EQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0"
    "dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5"
    "+v/EAB8BAAMBAQEBAQEBAQEAAAAAAAABAgMEBQYHCAkKC//EALURAAIBAgQEAwQHBQQEAAECdwABAgMRBAUhMQYSQVEHYXETIjKBCBRC"
    "kaGxwQkjM1LwFWJy0QoWJDThJfEXGBkaJicoKSo1Njc4OTpDREVGR0hJSlNUVVZXWFlaY2RlZmdoaWpzdHV2d3h5eoKDhIWGh4iJipKT"
    "lJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uLj5OXm5+jp6vLz9PX29/j5+v/bAEMACQkJCQkJEAkJEBYQ"
    "EBAWHhYWFhYeJh4eHh4eJi4mJiYmJiYuLi4uLi4uLjc3Nzc3N0BAQEBASEhISEhISEhISP/bAEMBCwwMEhESHxERH0szKjNLS0tLS0tL"
    "S0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS//dAAQAAf/aAAwDAQACEQMRAD8A5miiiszyz//Z"
)


def tiny_jpeg() -> bytes:
    return base64.b64decode(TINY_JPEG_B64)


# --------------------------------------------------------------------------- byte builders

def tiff_gps_block(coords: bool = True, big_endian: bool = False, gps_pointer: bool = True) -> bytes:
    """A TIFF/Exif block whose IFD0 points at a GPS IFD. With coords=True the GPS IFD
    holds GPSLatitudeRef + GPSLatitude (40 deg 26' 46" N, a made-up spot)."""
    e = ">" if big_endian else "<"
    head = (b"MM" if big_endian else b"II") + struct.pack(e + "H", 42) + struct.pack(e + "I", 8)
    gps_off = 8 + 2 + 12 + 4
    tag = 0x8825 if gps_pointer else 0x010F          # 0x010F = Make, a harmless tag
    ifd0 = struct.pack(e + "H", 1) + struct.pack(e + "HHI", tag, 4, 1) + struct.pack(e + "I", gps_off) + struct.pack(e + "I", 0)
    entries = [struct.pack(e + "HHI", 0x0000, 1, 4) + bytes([2, 3, 0, 0])]         # GPSVersionID
    n = 3 if coords else 1
    data_off = gps_off + 2 + 12 * n + 4
    extra = b""
    if coords:
        entries.append(struct.pack(e + "HHI", 0x0001, 2, 2) + b"N\x00\x00\x00")    # GPSLatitudeRef
        entries.append(struct.pack(e + "HHII", 0x0002, 5, 3, data_off))           # GPSLatitude (3 rationals)
        extra = b"".join(struct.pack(e + "II", v, 1) for v in (40, 26, 46))
    gps = struct.pack(e + "H", len(entries)) + b"".join(entries) + struct.pack(e + "I", 0)
    return head + ifd0 + gps + extra


def jpeg_with_app1(payload: bytes, base: bytes = b"") -> bytes:
    b = base or tiny_jpeg()
    return b[:2] + b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload + b[2:]


def exif_payload(tiff: bytes) -> bytes:
    return b"Exif\x00\x00" + tiff


def xmp_payload(with_gps: bool = True) -> bytes:
    attrs = ' exif:GPSLatitude="40,26.767N" exif:GPSLongitude="79,58.933W"' if with_gps else ""
    xml = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           '<rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/"%s/></rdf:RDF></x:xmpmeta>' % attrs)
    return b"http://ns.adobe.com/xap/1.0/\x00" + xml.encode()


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def png_bytes(w: int = 8, h: int = 8, rgb: Tuple[int, int, int] = (47, 107, 74), extra: Iterable[bytes] = ()) -> bytes:
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + b"".join(extra) + png_chunk(b"IDAT", zlib.compress(raw, 9)) + png_chunk(b"IEND", b""))


def itxt_xmp(compressed: bool) -> bytes:
    text = xmp_payload(True).split(b"\x00", 1)[1]
    body = zlib.compress(text) if compressed else text
    return png_chunk(b"iTXt", b"XML:com.adobe.xmp\x00" + (b"\x01\x00" if compressed else b"\x00\x00") + b"\x00\x00" + body)


def ztxt_raw_exif(tiff: bytes) -> bytes:
    blob = b"Exif\x00\x00" + tiff
    hexed = blob.hex().encode()
    text = b"\nexif\n" + str(len(blob)).rjust(8).encode() + b"\n" + b"\n".join(hexed[i:i + 72] for i in range(0, len(hexed), 72)) + b"\n"
    return png_chunk(b"zTXt", b"Raw profile type exif\x00\x00" + zlib.compress(text))


def webp_with_exif(tiff: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return kind + struct.pack("<I", len(data)) + data + (b"\x00" if len(data) & 1 else b"")
    body = b"WEBP" + chunk(b"VP8X", bytes(10)) + chunk(b"EXIF", tiff)
    return b"RIFF" + struct.pack("<I", len(body)) + body


# --------------------------------------------------------------------------- the site

INDEX_HTML = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Example Studio</title>
<noscript><style>#loading{display:none}</style><div style="padding:2rem">This page requires JavaScript to display.</div></noscript>
<meta name="description" content="Small apps and long notes by Example Person.">
<link rel="canonical" href="/">
<meta property="og:title" content="Example Studio">
</head>
<body>
<div id="loading">Loading</div>
<div id="root"></div>
<script>window.__DATA__ = {"hero": "data:image/png;base64,%s"};</script>
<script src="/app.js"></script>
</body>
</html>
"""

APP_JS = """// Renders the whole page in the browser. A crawler without JavaScript never sees any of it.
document.getElementById('root').innerHTML =
  '<h1>Example Studio</h1><p>The workshop of Example Person.</p>' +
  '<a href="/blog/first-post/">Building the timer</a> <a href="/about.html">About</a>';
document.getElementById('loading').remove();
"""

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{origin}/</loc></url>
  <url><loc>{origin}/blog/first-post</loc></url>
  <url><loc>{origin}/about.html</loc></url>
  <url><loc>{origin}/old-page/</loc></url>
</urlset>
"""

POST_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Building the timer in a weekend</title>
<meta name="description" content="What went fast, what did not, and why review took longer than the code.">
<link rel="canonical" href="/blog/first-post">
</head>
<body>
<article>
<h1>Building the timer in a weekend</h1>
<img src="/img/Photo.jpg" alt="The timer on a kitchen counter">
<p>The code took a weekend. Everything around it took a month: screenshots in four sizes, a privacy
policy, an age rating questionnaire, a support page and a review queue that does not care how small the
app is. This post walks through the parts that went fast and the parts that did not, with the numbers.</p>
<p>The timer runs several countdowns at once and reads them out loud, which turned out to be the hard
part: audio sessions, interruptions from phone calls, and a lock screen that keeps the timers honest.
Each of those had a fix that took ten minutes once it was understood and a day before that.</p>
<p>Read more <a href="/about.html">about the studio</a>, or the <a href="/missing-page/">old changelog</a>.</p>
</article>
</body>
</html>
"""

ABOUT_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>About Example Studio</title>
<meta name="description" content="Who runs Example Studio.">
</head>
<body>
<h1>About</h1>
<p>Example Studio is a one-person workshop. It makes small apps and writes about building them,
mostly on weekends, mostly for people who want a tool that does one thing well and then gets out
of the way. Nothing here needs an account, and nothing phones home.</p>
<img src="img/beach.jpg" alt="A beach">
<img src="img/map.png" alt="A map">
<img src="img/empty.png" alt="Nothing">
<p><a href="/">Home</a></p>
</body>
</html>
"""


def build_site(root: str, origin: str = "http://127.0.0.1:8765") -> str:
    os.makedirs(os.path.join(root, "blog", "first-post"), exist_ok=True)
    os.makedirs(os.path.join(root, "img"), exist_ok=True)
    inline = base64.b64encode(os.urandom(110_000)).decode()       # ~150 KB of base64
    files = {
        "index.html": INDEX_HTML % inline,
        "app.js": APP_JS,
        "sitemap.xml": SITEMAP_XML.format(origin=origin.rstrip("/")),
        "blog/first-post/index.html": POST_HTML,
        "about.html": ABOUT_HTML,
    }
    for rel, text in files.items():
        with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
            fh.write(text)
    images = {
        "img/photo.jpg": tiny_jpeg(),                                              # clean (Exif, no GPS)
        "img/beach.jpg": jpeg_with_app1(exif_payload(tiff_gps_block(True))),      # GPS in Exif
        "img/map.png": png_bytes(extra=[png_chunk(b"eXIf", tiff_gps_block(True))]),
        "img/empty.png": b"",
    }
    for rel, data in images.items():
        with open(os.path.join(root, rel), "wb") as fh:
            fh.write(data)
    return root


# --------------------------------------------------------------------------- source files for the sample data

# Every file templates/site.example.json names, with the date it was "last edited", so the generator
# has real per-page dates to put in <lastmod> (examples/generated/ is built from this tree).
SAMPLE_TREE = {
    "index.html": "2026-05-01",
    "data/site-data.json": "2026-05-20",
    "timer/index.html": "2026-02-01",
    "planner/index.html": "2026-04-11",
    "blog/building-the-timer/index.html": "2026-03-02",
    "blog/local-first-planner/index.html": "2026-05-18",
    "about/index.html": "2026-01-15",
    "privacy/index.html": "2025-11-03",
    "drafts/index.html": "2026-05-30",
}


def build_sample_tree(root: str) -> str:
    for rel, day in SAMPLE_TREE.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{}\n" if rel.endswith(".json") else "<!DOCTYPE html><title>%s</title>\n" % rel)
        t = calendar.timegm(tuple(int(x) for x in day.split("-")) + (12, 0, 0))   # noon UTC
        os.utime(path, (t, t))
    return root


# --------------------------------------------------------------------------- a local server for tests

class _Quiet(SimpleHTTPRequestHandler):
    spa_fallback = False
    # path -> (status, headers, body): canned answers, e.g. a robots.txt that returns 503
    routes: Dict[str, Tuple[int, Dict[str, str], bytes]] = {}
    # "127.0.0.1:PORT": requests with any other Host header get a 301 there (an apex -> www redirect)
    canonical_host: Optional[str] = None

    def log_message(self, *args):  # keep test output clean
        pass

    def _canned(self, status: int, headers: Dict[str, str], body: bytes):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        return io.BytesIO(body)

    def send_head(self):
        if self.canonical_host and self.headers.get("Host") != self.canonical_host:
            return self._canned(301, {"Location": "http://%s%s" % (self.canonical_host, self.path)}, b"")
        route = self.routes.get(self.path.split("?", 1)[0])
        if route:
            return self._canned(*route)
        if self.spa_fallback:
            path = self.translate_path(self.path)
            if not os.path.exists(path):
                self.path = "/index.html"
        return super().send_head()


class LocalServer:
    """Serve a folder on 127.0.0.1 with a random port. spa=True answers every unknown
    path with index.html and status 200, like a catch-all SPA rewrite."""

    def __init__(self, root: str, spa: bool = False):
        # one handler class per server, so tests can set .routes and .canonical_host on it
        self.handler = type("Handler", (_Quiet,), {"spa_fallback": spa, "routes": {}, "canonical_host": None})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), partial(self.handler, directory=root))
        self.port = self.httpd.server_address[1]
        self.origin = "http://127.0.0.1:%d" % self.port
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "LocalServer":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: make_fixture.py OUTDIR [ORIGIN]\n       make_fixture.py --sample-tree OUTDIR", file=sys.stderr)
        sys.exit(2)
    if sys.argv[1] == "--sample-tree":
        if len(sys.argv) < 3:
            print("usage: make_fixture.py --sample-tree OUTDIR", file=sys.stderr)
            sys.exit(2)
        print("sample source tree written to %s" % build_sample_tree(sys.argv[2]))
        sys.exit(0)
    out = build_site(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8765")
    print("fixture site written to %s" % out)
