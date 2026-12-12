"""Tests for scripts/inject_seo.py. Run: python3 -m unittest discover -s tests -v"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import crawl_audit as ca  # noqa: E402
import inject_seo as inj  # noqa: E402

HEAD = """<!-- seo:begin (test) -->
<meta name="description" content="New description">
<link rel="canonical" href="https://example.com/">
<meta property="og:title" content="New title">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"WebSite","name":"Example \\u003c/script\\u003e"}</script>
<!-- seo:end -->
"""
PRERENDER = """<!-- prerender:begin (test) -->
<div class="seo-prerender"><h1>Example Studio</h1><p>The workshop of Example Person.</p><a href="/about/">About</a></div>
<!-- prerender:end -->
"""
PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Old</title>
<noscript><style>#l{display:none}</style><div>This page requires JavaScript to display.</div></noscript>
<meta name="description" content="Old description">
<link rel="canonical" href="https://example.com/index.html">
<link rel="stylesheet" href="/app.css">
</head>
<body>
<div id="root"></div>
<script src="/app.js"></script>
</body>
</html>
"""


def opts(**kw):
    base = dict(mount="root", after=None, force_mount=False, lang=None, fix_head_noscript=False,
                ensure_viewport=False, bundler=False)
    base.update(kw)
    return argparse.Namespace(**base)


def parse(doc):
    f = ca.Fetched("https://example.com/")
    f.status = 200
    f.headers = {"content-type": "text/html"}
    f.body = doc.encode()
    return ca.analyze_html("https://example.com/", f, "example.com", ["Example Person"])


class InjectTests(unittest.TestCase):
    def full(self, doc, **kw):
        frags = {"head": HEAD, "prerender": PRERENDER, "title": "Example Studio: apps & writing"}
        o = opts(lang="en", fix_head_noscript=True, ensure_viewport=True, **kw)
        return inj.process(doc, o, frags)

    def test_full_injection_fixes_what_the_audit_flags(self):
        before = parse(PAGE)
        self.assertEqual(before["head_end"]["how"], "implicit")
        out, report = self.full(PAGE)
        after = parse(out)
        self.assertEqual(after["head_end"]["how"], "explicit")
        self.assertEqual(after["late_head_tags"], [])
        self.assertEqual(after["lang"], "en")
        self.assertTrue(after["viewport"])
        self.assertEqual(after["canonical_count"], 1)
        self.assertEqual(after["canonical"], "https://example.com/")
        self.assertEqual(after["description"], "New description")
        self.assertEqual(after["jsonld"]["count"], 1)
        self.assertEqual(after["title"], "Example Studio: apps & writing")
        self.assertGreater(after["words"], before["words"])
        self.assertEqual(after["entities"]["Example Person"]["visible"], 1)
        self.assertIn('<link rel="stylesheet" href="/app.css">', out)       # unrelated tags untouched
        self.assertIn("<noscript><style>#l{display:none}</style></noscript>", out)
        self.assertRegex(out, r"<body>\n<noscript><div>This page requires JavaScript to display.</div></noscript>")
        self.assertTrue(any("removed 2 duplicate" in line for line in report))

    def test_idempotent(self):
        once, _ = self.full(PAGE)
        twice, report = self.full(once)
        self.assertEqual(once, twice)
        self.assertEqual(report, [])
        self.assertEqual(once.count("<!-- seo:begin"), 1)
        self.assertEqual(once.count("<!-- prerender:begin"), 1)

    def test_regenerated_block_replaces_old_one(self):
        once, _ = self.full(PAGE)
        newer = inj.process(once, opts(), {"head": HEAD.replace("New description", "Newer"), "prerender": PRERENDER})[0]
        self.assertIn('content="Newer"', newer)
        self.assertNotIn('content="New description"', newer)

    def test_refuses_to_overwrite_a_mount_with_content(self):
        page = PAGE.replace('<div id="root"></div>', '<div id="root"><p>hand written</p></div>')
        with self.assertRaises(inj.InjectError):
            inj.process(page, opts(), {"prerender": PRERENDER})
        out, _ = inj.process(page, opts(force_mount=True), {"prerender": PRERENDER})
        self.assertNotIn("hand written", out)

    def test_force_mount_replaces_nested_content_up_to_the_mounts_own_close_tag(self):
        nested = '<div id="root"><div class="spinner"><span>Loading</span></div><!-- </div> --></div>'
        page = PAGE.replace('<div id="root"></div>', nested + "\n<footer>kept</footer>")
        out, _ = inj.process(page, opts(force_mount=True), {"prerender": PRERENDER})
        self.assertNotIn("spinner", out)
        self.assertIn("<footer>kept</footer>", out)
        body = out.split("<body>", 1)[1]
        self.assertEqual(len(re.findall(r"<div\b", body)), body.count("</div>"), "balanced <div> tags")
        self.assertIn('<div id="root">\n<!-- prerender:begin', out)
        self.assertRegex(out, r"<!-- prerender:end -->\n</div>\n<footer>kept</footer>")
        again, _ = inj.process(out, opts(force_mount=True), {"prerender": PRERENDER})
        self.assertEqual(again, out)

    def test_mount_id_must_match_exactly(self):
        page = PAGE.replace('<div id="root"></div>', '<div data-id="root">a</div><div id="root-2">b</div><div id="root"></div>')
        out, _ = inj.process(page, opts(), {"prerender": PRERENDER})
        self.assertIn('<div data-id="root">a</div><div id="root-2">b</div><div id="root">\n<!-- prerender:begin', out)

    def test_after_anchor(self):
        page = PAGE.replace('<div id="root"></div>', '<div id="loading">Loading...</div>')
        out, _ = inj.process(page, opts(after='<div id="loading">'), {"prerender": PRERENDER})
        self.assertIn('<div id="loading">Loading...</div>\n<!-- prerender:begin', out)
        self.assertEqual(inj.process(out, opts(after='<div id="loading">'), {"prerender": PRERENDER})[0], out)

    def test_fragment_without_markers_gets_wrapped(self):
        out, _ = inj.process(PAGE, opts(), {"head": '<meta name="author" content="Example Person">'})
        self.assertIn("<!-- seo:begin (inserted by inject_seo.py) -->", out)
        again, _ = inj.process(out, opts(), {"head": '<meta name="author" content="Example Person">'})
        self.assertEqual(out, again)

    def test_after_h1_byline(self):
        post = "<html><head><title>P</title></head><body><article><h1>Post</h1><p>text</p></article></body></html>"
        byline = "<!-- byline:begin -->\n<p>By Example Person</p>\n<!-- byline:end -->\n"
        out = inj.inject_after_h1(post, byline)
        self.assertIn("</h1>\n<!-- byline:begin", out)
        self.assertEqual(inj.inject_after_h1(out, byline), out)

    def test_duplicate_blocks_are_an_error(self):
        doubled = PAGE.replace("</head>", "<!-- seo:begin --><!-- seo:end --><!-- seo:begin --><!-- seo:end --></head>")
        with self.assertRaises(inj.InjectError):
            inj.process(doubled, opts(), {"head": HEAD})


class BundlerTests(unittest.TestCase):
    INNER = ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="UTF-8"><title>Example Studio</title>'
             '<meta name="description" content="Inner"><script>var s = "</script>";</script></head>'
             '<body>\n<div id="root"></div>\n<script type="text/babel" src="abc"></script>\n</body></html>')

    def shell(self):
        template = json.dumps(self.INNER).replace("</", "<\\/")
        return ('<!DOCTYPE html>\n<html>\n<head>\n<meta charset="utf-8">\n<title>Example Studio</title>\n'
                '<noscript><style>#__bundler_loading{display:none}</style><div>This page requires JavaScript to display.</div></noscript>\n'
                '</head>\n<body>\n<div id="__bundler_loading">Unpacking...</div>\n'
                '<script type="__bundler/manifest">{}</script>\n'
                '<script type="__bundler/template">\n' + template + '\n</script>\n</body>\n</html>\n')

    def run_bundler(self, doc):
        o = opts(bundler=True, lang="en", fix_head_noscript=True, after='<div id="__bundler_loading">')
        return inj.process(doc, o, {"head": HEAD, "prerender": PRERENDER})

    def test_both_layers_and_escaping(self):
        out, _ = self.run_bundler(self.shell())
        m = re.search(r'<script type="__bundler/template">(.*?)</script>', out, re.S)
        self.assertIsNotNone(m)
        self.assertNotIn("</", m.group(1))                     # no inner </script> can end the outer tag
        inner = json.loads(m.group(1))
        self.assertIn('<div id="root">\n<!-- prerender:begin', inner)
        self.assertIn("<!-- seo:begin", inner)
        self.assertNotIn('content="Inner"', inner)             # deduped by the block's description
        # the outer shell is what a crawler without JavaScript reads
        outer = parse(out)
        self.assertEqual(outer["head_end"]["how"], "explicit")
        self.assertEqual(outer["description"], "New description")
        self.assertEqual(outer["jsonld"]["count"], 1)
        self.assertGreater(outer["words"], 10)
        self.assertEqual(outer["lang"], "en")
        self.assertIn("<!-- seo-outer:begin", out)
        self.assertIn("<!-- prerender-outer:begin", out)
        self.assertEqual(outer["hidden_head"], {})

    def test_bundler_idempotent(self):
        once, _ = self.run_bundler(self.shell())
        twice, _ = self.run_bundler(once)
        self.assertEqual(once, twice)


class CliTests(unittest.TestCase):
    def test_check_mode_and_in_place(self):
        with tempfile.TemporaryDirectory() as d:
            page = os.path.join(d, "index.html")
            head = os.path.join(d, "head.html")
            meta = os.path.join(d, "meta.json")
            with open(page, "w") as fh:
                fh.write(PAGE)
            with open(head, "w") as fh:
                fh.write(HEAD)
            with open(meta, "w") as fh:
                json.dump({"title": "Example Studio"}, fh)
            args = [page, "--head", head, "--meta", meta, "--lang", "en", "--fix-head-noscript"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(inj.main(args + ["--check"]), 1)
                self.assertEqual(inj.main(args + ["--in-place"]), 0)
                self.assertEqual(inj.main(args + ["--check"]), 0)
            with open(page) as fh:
                self.assertIn("<title>Example Studio</title>", fh.read())

    def test_errors_exit_2_so_check_exit_1_always_means_would_change(self):
        with tempfile.TemporaryDirectory() as d:
            page = os.path.join(d, "index.html")
            head = os.path.join(d, "head.html")
            meta = os.path.join(d, "meta.json")
            with open(page, "w") as fh:
                fh.write(PAGE)
            with open(head, "w") as fh:
                fh.write(HEAD)
            with open(meta, "w") as fh:
                fh.write("{not json")
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(inj.main([os.path.join(d, "missing.html"), "--head", head, "--check"]), 2)
                self.assertEqual(inj.main([page, "--head", os.path.join(d, "missing-head.html"), "--check"]), 2)
                self.assertEqual(inj.main([page, "--head", head, "--meta", meta, "--check"]), 2)
                self.assertEqual(inj.main([page, "--prerender", head, "--mount", "nope", "--check"]), 2)
                self.assertEqual(inj.main([page, "--head", head, "--check"]), 1)
            self.assertIn("ERROR:", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
