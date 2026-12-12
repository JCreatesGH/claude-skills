"""Tests for scripts/check_images.py. Run: python3 -m unittest discover -s tests -v"""
from __future__ import annotations

import base64
import contextlib
import io
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import check_images as ci  # noqa: E402
import make_fixture as fx  # noqa: E402


class LocationTagTests(unittest.TestCase):
    def test_clean_jpeg_with_exif_but_no_gps(self):
        self.assertIsNone(ci.location_tag(fx.tiny_jpeg()))

    def test_jpeg_exif_gps_little_and_big_endian(self):
        for big in (False, True):
            b = fx.jpeg_with_app1(fx.exif_payload(fx.tiff_gps_block(True, big_endian=big)))
            self.assertEqual(ci.location_tag(b), ("JPEG APP1 Exif", "coordinates"))

    def test_gps_block_without_coordinates_is_reported_separately(self):
        b = fx.jpeg_with_app1(fx.exif_payload(fx.tiff_gps_block(False)))
        self.assertEqual(ci.location_tag(b), ("JPEG APP1 Exif", "gps-ifd"))

    def test_exif_without_gps_pointer(self):
        b = fx.jpeg_with_app1(fx.exif_payload(fx.tiff_gps_block(True, gps_pointer=False)))
        self.assertIsNone(ci.location_tag(b))

    def test_jpeg_xmp(self):
        self.assertEqual(ci.location_tag(fx.jpeg_with_app1(fx.xmp_payload(True))), ("JPEG APP1 XMP", "xmp"))
        self.assertIsNone(ci.location_tag(fx.jpeg_with_app1(fx.xmp_payload(False))))

    def test_png_exif_chunk(self):
        b = fx.png_bytes(extra=[fx.png_chunk(b"eXIf", fx.tiff_gps_block(True))])
        self.assertEqual(ci.location_tag(b), ("PNG eXIf chunk", "coordinates"))

    def test_png_itxt_xmp_plain_and_compressed(self):
        self.assertEqual(ci.location_tag(fx.png_bytes(extra=[fx.itxt_xmp(False)]))[1], "xmp")
        # the original detector searched raw chunk bytes and missed compressed iTXt
        self.assertEqual(ci.location_tag(fx.png_bytes(extra=[fx.itxt_xmp(True)]))[1], "xmp")

    def test_png_ztxt_raw_profile_exif(self):
        b = fx.png_bytes(extra=[fx.ztxt_raw_exif(fx.tiff_gps_block(True))])
        self.assertEqual(ci.location_tag(b), ("PNG zTXt raw Exif profile", "coordinates"))

    def test_clean_png(self):
        self.assertIsNone(ci.location_tag(fx.png_bytes()))

    def test_webp_exif(self):
        self.assertEqual(ci.location_tag(fx.webp_with_exif(fx.tiff_gps_block(True))), ("WebP EXIF chunk", "coordinates"))

    def test_unknown_container_byte_scan(self):
        blob = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 40 + b"\x00\x00\x00\x06Exif\x00\x00" + fx.tiff_gps_block(True)
        self.assertEqual(ci.location_tag(blob), ("embedded Exif (byte scan)", "coordinates"))

    def test_truncated_input_does_not_raise(self):
        b = fx.jpeg_with_app1(fx.exif_payload(fx.tiff_gps_block(True)))
        for n in range(0, len(b), 7):
            ci.location_tag(b[:n])


class FolderCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, data):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if isinstance(data, bytes) else "w") as fh:
            fh.write(data)

    def test_fixture_site_errors(self):
        fx.build_site(self.root)
        r = ci.check(self.root, [], [], 2.0, 0)
        kinds = {e["problem"].split(":")[0].split(" (")[0] for e in r["errors"]}
        self.assertIn("case mismatch", kinds)
        self.assertTrue(any("inline data:image/png" in e["problem"] for e in r["errors"]))
        self.assertTrue(any(e["file"] == "img/beach.jpg" and "location" in e["problem"] for e in r["errors"]))
        self.assertTrue(any(e["file"] == "img/map.png" and "location" in e["problem"] for e in r["errors"]))
        self.assertTrue(any(e["file"] == "img/empty.png" and "empty" in e["problem"] for e in r["errors"]))
        self.assertFalse(any(e["file"] == "img/photo.jpg" for e in r["errors"]))
        self.assertEqual(len(r["errors"]), 5)

    def test_small_inline_icon_passes_and_large_fails(self):
        small = base64.b64encode(fx.png_bytes()).decode()
        large = base64.b64encode(os.urandom(5000)).decode()
        self.write("a.html", '<img src="data:image/png;base64,%s">' % small)
        self.write("b.css", '.x{background:url("data:image/png;base64,%s")}' % large)
        r = ci.check(self.root, [], [], 2.0, 0)
        self.assertEqual([e["file"] for e in r["errors"]], ["b.css"])

    def test_inline_gps_picture_is_refused_even_when_small(self):
        tagged = base64.b64encode(fx.jpeg_with_app1(fx.exif_payload(fx.tiff_gps_block(True)))).decode()
        self.write("post.html", '<img src="data:image/jpeg;base64,%s">' % tagged)
        r = ci.check(self.root, [], [], 64.0, 0)
        self.assertEqual(len(r["errors"]), 1)
        self.assertIn("carries a location", r["errors"][0]["problem"])

    def test_json_escaped_slashes_in_data_uri(self):
        payload = base64.b64encode(os.urandom(4000)).decode().replace("/", "\\/")
        self.write("data.json", '{"shot": "data:image/png;base64,%s"}' % payload)
        r = ci.check(self.root, [], [], 2.0, 0)
        self.assertEqual(len(r["errors"]), 1)

    def test_references_from_js_data_resolve_against_site_root(self):
        self.write("img/apps/one.jpg", fx.tiny_jpeg())
        self.write("src/data.jsx", "const D = { shots: ['img/apps/one.jpg', 'img/Apps/one.jpg', 'img/apps/two.jpg'] };")
        r = ci.check(self.root, [], [], 2.0, 0)
        msgs = sorted(e["problem"].split(":")[0] for e in r["errors"])
        self.assertEqual(msgs, ["case mismatch", "referenced image not found"])

    def test_absolute_urls_on_own_host_are_checked(self):
        self.write("img/og.png", fx.png_bytes())
        self.write("index.html", '<meta property="og:image" content="https://example.com/img/OG.png">'
                                 '<img src="https://cdn.other.example/x.png">')
        r = ci.check(self.root, [], ["example.com"], 2.0, 0)
        self.assertEqual(len(r["errors"]), 1)
        self.assertIn("case mismatch", r["errors"][0]["problem"])

    def test_template_expressions_and_srcset(self):
        self.write("img/a.png", fx.png_bytes())
        self.write("img/a@2x.png", fx.png_bytes())
        self.write("index.html", '<img src="${base}/x.png"><img srcset="img/a.png 1x, img/a@2x.png 2x" src="img/a.png">')
        r = ci.check(self.root, [], [], 2.0, 0)
        self.assertEqual(r["errors"], [])
        self.assertEqual(r["stats"]["references"], 2)

    def test_markdown_notes_globs_and_bare_host_refs(self):
        self.write("img/og.png", fx.png_bytes())
        self.write("NOTES.md", "Screens live in `site/*.png`; add yours as `shots/new-app.jpg`.\n"
                               "The card is example.com/img/og.png.\n\n![cover](img/missing.png)\n")
        self.write("index.html", "<p>See 'example.com/img/OG.png' and 'uploads/*.jpg'.</p>")
        r = ci.check(self.root, [], ["example.com"], 2.0, 0)
        found = sorted((e["file"], e["problem"].split(":")[0]) for e in r["errors"])
        self.assertEqual(found, [("NOTES.md", "referenced image not found"), ("index.html", "case mismatch")])

    def test_size_budget_warning(self):
        self.write("img/big.png", fx.png_bytes(w=300, h=300, rgb=(1, 2, 3)) + os.urandom(30_000))
        r = ci.check(self.root, [], [], 2.0, 10)
        self.assertEqual(len(r["warnings"]), 1)

    def test_cli_exit_codes(self):
        self.write("img/a.png", fx.png_bytes())
        self.write("index.html", '<img src="img/a.png">')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ci.main([self.root]), 0)
            self.write("img/b.jpg", fx.jpeg_with_app1(fx.exif_payload(fx.tiff_gps_block(True))))
            self.assertEqual(ci.main([self.root]), 1)

    def test_broken_symlinks_are_warnings_not_crashes(self):
        # exit 1 must mean "errors found", never "the script crashed"
        self.write("img/a.png", fx.png_bytes())
        self.write("index.html", '<img src="img/a.png">')
        os.symlink("does-not-exist.png", os.path.join(self.root, "img", "gone.png"))
        os.symlink("does-not-exist.html", os.path.join(self.root, "gone.html"))
        r = ci.check(self.root, [], [], 2.0, 0)
        self.assertEqual(r["errors"], [])
        self.assertTrue(any(w["file"] == "img/gone.png" and "broken link" in w["problem"] for w in r["warnings"]))
        self.assertTrue(any(w["file"] == "gone.html" and "unreadable" in w["problem"] for w in r["warnings"]))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ci.main([self.root]), 0)


if __name__ == "__main__":
    unittest.main()
