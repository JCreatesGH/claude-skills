"""Tests for scripts/crawl_audit.py. Run: python3 -m unittest discover -s tests -v

The served tests start a local http.server on 127.0.0.1 with a random port.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.robotparser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))

import crawl_audit as ca  # noqa: E402
import make_fixture as fx  # noqa: E402


class RobotsTests(unittest.TestCase):
    def test_longest_match_and_allow_wins_ties(self):
        r = ca.Robots("User-agent: *\nDisallow: /private/\nAllow: /private/press/\nDisallow: /a\nAllow: /a\n")
        self.assertFalse(r.allowed("AnyBot", "/private/notes"))
        self.assertTrue(r.allowed("AnyBot", "/private/press/kit"))
        self.assertTrue(r.allowed("AnyBot", "/a/b"))                 # equal length: Allow wins

    def test_named_group_replaces_star_group(self):
        # The trap build_seo.mjs avoids: GPTBot obeys only its own group, so the
        # Disallow under * does not apply to it.
        text = "User-agent: *\nDisallow: /drafts/\n\nUser-agent: GPTBot\nAllow: /\n"
        r = ca.Robots(text)
        self.assertFalse(r.allowed("Googlebot", "/drafts/x"))
        self.assertTrue(r.allowed("GPTBot", "/drafts/x"))
        self.assertTrue(r.has_group_for("gptbot"))

    def test_groups_with_several_agents_and_merging(self):
        r = ca.Robots("User-agent: GPTBot\nUser-agent: CCBot\nDisallow: /\n\nUser-agent: ccbot\nAllow: /open/\n")
        self.assertFalse(r.allowed("GPTBot", "/x"))
        self.assertTrue(r.allowed("CCBot", "/open/page"))
        self.assertFalse(r.allowed("CCBot", "/closed"))

    def test_wildcards_and_end_anchor(self):
        r = ca.Robots("User-agent: *\nDisallow: /*.pdf$\nDisallow: /search*q=\n")
        self.assertFalse(r.allowed("x", "/files/a.pdf"))
        self.assertTrue(r.allowed("x", "/files/a.pdf?download=1"))
        self.assertFalse(r.allowed("x", "/search?a=1&q=z"))

    def test_empty_disallow_comments_bom_and_sitemaps(self):
        r = ca.Robots("\ufeff# hi\nUser-agent: *\nDisallow:\nSitemap: https://example.com/sitemap.xml\n")
        self.assertTrue(r.allowed("x", "/anything"))
        self.assertEqual(r.sitemaps, ["https://example.com/sitemap.xml"])

    def test_robots_txt_itself_always_allowed(self):
        self.assertTrue(ca.Robots("User-agent: *\nDisallow: /\n").allowed("x", "/robots.txt"))

    def test_differs_from_urllib_robotparser_on_order(self):
        text = "User-agent: *\nDisallow: /\nAllow: /public/\n"
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(text.splitlines())
        self.assertFalse(rp.can_fetch("x", "/public/page"))          # file order: first match wins
        self.assertTrue(ca.Robots(text).allowed("x", "/public/page"))  # RFC 9309: longest match wins


class ParserTests(unittest.TestCase):
    def analyze(self, html, entities=()):
        f = ca.Fetched("https://example.com/")
        f.status = 200
        f.headers = {"content-type": "text/html; charset=utf-8"}
        f.body = html.encode("utf-8")
        return ca.analyze_html("https://example.com/", f, "example.com", list(entities))

    def test_noscript_div_in_head_ends_head(self):
        p = self.analyze("<html><head><title>T</title><noscript><div>Turn on JavaScript</div></noscript>"
                         '<meta name="description" content="d"><link rel="canonical" href="https://example.com/">'
                         "</head><body><div id='root'></div></body></html>")
        self.assertEqual(p["head_end"]["how"], "implicit")
        self.assertIn("<div> inside <noscript>", p["head_end"]["by"])
        self.assertEqual([t["tag"] for t in p["late_head_tags"]], ["meta description", "link rel=canonical"])
        self.assertTrue(p["requires_js_text"])
        self.assertEqual(p["empty_mount"], "root")

    def test_noscript_with_only_style_is_fine(self):
        p = self.analyze("<html><head><noscript><style>.x{}</style></noscript><meta name='description' content='d'>"
                         "</head><body><p>hello world</p></body></html>")
        self.assertEqual(p["head_end"]["how"], "explicit")
        self.assertEqual(p["late_head_tags"], [])

    def test_body_stylesheet_and_microdata_are_not_flagged(self):
        p = self.analyze('<html><head><title>x</title></head><body><link rel="stylesheet" href="a.css">'
                         '<div itemscope><meta itemprop="name" content="n"></div><svg><title>icon</title></svg>'
                         "<p>text</p></body></html>")
        self.assertEqual(p["late_head_tags"], [])
        self.assertEqual(p["title"], "x")

    def test_words_jsonld_identity_links_and_entities(self):
        ld = {"@context": "https://schema.org", "@graph": [
            {"@type": "Person", "@id": "https://example.com/#person", "name": "Example Person",
             "alternateName": ["E. Person"], "sameAs": ["https://social.example/@ep"]},
            {"@type": "WebSite", "name": "Example Studio"}]}
        html = ("<html lang='en'><head><title>Example Studio</title>"
                "<script type='application/ld+json'>%s</script>"
                "<script type='application/ld+json'>{bad json</script></head>"
                "<body><h1>Hi</h1><p>Example Person builds things. example person again.</p>"
                "<a href='/about/'>About</a> <a href='https://other.example/x#y'>x</a> <a href='mailto:a@b'>m</a>"
                "</body></html>") % json.dumps(ld)
        p = self.analyze(html, ["Example Person"])
        self.assertEqual(p["jsonld"]["count"], 2)
        self.assertEqual(len(p["jsonld"]["errors"]), 1)
        self.assertEqual(p["jsonld"]["identity"][0]["alternateName"], ["E. Person"])
        self.assertEqual(p["internal_links"], ["https://example.com/about/"])
        self.assertEqual(p["outbound_links"], ["https://other.example/x"])
        self.assertEqual(p["entities"]["Example Person"]["visible"], 2)
        self.assertEqual(p["entities"]["Example Person"]["jsonld"], 1)
        self.assertEqual(p["h1"], ["Hi"])

    def test_bundler_template_hidden_head(self):
        inner = ('<!DOCTYPE html><html lang="en"><head><meta name="description" content="real">'
                 '<link rel="canonical" href="https://example.com/"></head><body><div id="root"></div></body></html>')
        html = ("<html><head><title>T</title></head><body><div id='__bundler_loading'>Unpacking...</div>"
                "<script type='__bundler/template'>%s</script></body></html>") % json.dumps(inner).replace("</", "<\\/")
        p = self.analyze(html)
        self.assertTrue(p["bundler_template"])
        self.assertEqual(sorted(p["hidden_head"]), ["canonical", "description", "lang"])

    def test_sitemap_parsing(self):
        sm = ca.parse_sitemap(b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
                              b'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1"><url><loc>https://example.com/</loc>'
                              b"<lastmod>2026-01-01</lastmod><image:image><image:loc>https://example.com/a.jpg</image:loc>"
                              b"</image:image></url></urlset>")
        self.assertEqual((sm["urls"], sm["with_lastmod"], sm["images"]), (["https://example.com/"], 1, 1))
        idx = ca.parse_sitemap(b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap>'
                               b"<loc>https://example.com/s1.xml</loc></sitemap></sitemapindex>")
        self.assertEqual(idx["children"], ["https://example.com/s1.xml"])
        self.assertIn("error", ca.parse_sitemap(b"<html>not xml"))


def run_audit(origin, out, *extra):
    argv = [origin.rstrip("/") + "/", "--delay", "0", "--quiet", "--out", out] + list(extra)
    with contextlib.redirect_stdout(io.StringIO()):
        code = ca.main(argv)
    with open(os.path.join(out, "audit.json"), encoding="utf-8") as fh:
        return code, json.load(fh)


class ServedFixtureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.site = os.path.join(self.tmp.name, "site")
        self.out = os.path.join(self.tmp.name, "audit")

    def tearDown(self):
        self.tmp.cleanup()

    def test_broken_fixture_findings(self):
        os.makedirs(self.site)
        with fx.LocalServer(self.site) as srv:
            fx.build_site(self.site, srv.origin)
            code, r = run_audit(srv.origin, self.out, "--entity", "Example Person", "--fail-on", "critical")
        self.assertEqual(code, 1)
        codes = {f["code"]: f["severity"] for f in r["findings"]}
        expected = {
            "JS_ONLY_CONTENT": "critical", "HEAD_CLOSED_EARLY": "critical", "NO_JSONLD_HOME": "high",
            "NO_IDENTITY_SCHEMA": "high", "ENTITY_MISSING_HOME": "high", "BROKEN_INTERNAL_LINKS": "high",
            "CANONICAL_REDIRECTS": "medium", "INLINE_IMAGES": "medium", "ROBOTS_MISSING": "medium",
            "SITEMAP_BAD_URLS": "medium", "LLMS_MISSING": "low", "SITEMAP_NO_LASTMOD": "low",
        }
        for c, sev in expected.items():
            self.assertEqual(codes.get(c), sev, c)
        self.assertNotIn("SOFT_404", codes)
        self.assertEqual([f["severity"] for f in r["findings"]],
                         sorted((f["severity"] for f in r["findings"]), key=ca.SEV_RANK.get))
        home = r["pages"][0]
        self.assertLess(home["words"], 10)
        self.assertGreater(home["inline_images"]["bytes"], 100_000)
        matrix = {row["token"]: row for row in r["site"]["ai_matrix"]["rows"]}
        self.assertEqual(matrix["GPTBot"]["live"]["status"], 200)
        self.assertIsNone(matrix["Google-Extended"]["live"]["status"])
        with open(os.path.join(self.out, "audit.md"), encoding="utf-8") as fh:
            md = fh.read()
        self.assertIn("## Findings (most severe first)", md)
        self.assertIn("| GPTBot | OpenAI | training |", md)

    def test_spa_catch_all_serves_html_for_control_files(self):
        os.makedirs(self.site)
        with open(os.path.join(self.site, "index.html"), "w") as fh:
            fh.write("<!doctype html><html lang='en'><head><title>App</title></head><body><div id='app'></div>"
                     "<script src='/main.js'></script></body></html>")
        with fx.LocalServer(self.site, spa=True) as srv:
            code, r = run_audit(srv.origin, self.out, "--no-ua-matrix")
        codes = {f["code"] for f in r["findings"]}
        self.assertTrue({"CONTROL_FILE_IS_HTML", "SOFT_404", "JS_ONLY_CONTENT", "SITEMAP_MISSING"} <= codes, codes)
        self.assertEqual(code, 0)

    def test_robots_blocking_and_expect_local(self):
        os.makedirs(os.path.join(self.site, "new-section"))
        os.makedirs(os.path.join(self.site, "public", "only-local"))
        page = ("<!doctype html><html lang='en'><head><meta name='viewport' content='width=device-width'>"
                "<title>Example page title</title><link rel='canonical' href='%s'></head><body><h1>Hello</h1>"
                + "<p>" + "word " * 80 + "</p></body></html>")
        with fx.LocalServer(self.site) as srv:
            with open(os.path.join(self.site, "index.html"), "w") as fh:
                fh.write(page % (srv.origin + "/"))
            with open(os.path.join(self.site, "robots.txt"), "w") as fh:
                fh.write("User-agent: *\nAllow: /\n\nUser-agent: PerplexityBot\nUser-agent: GPTBot\nDisallow: /\n")
            # "report 2024.html" is a real page (not a sync copy) that never shipped; "index 2.html"
            # and "about 3.html" are sync copies, and the first of them did ship.
            for rel in ("public/index.html", "public/only-local/index.html", "public/index 2.html",
                        "public/about 3.html", "public/report 2024.html", "index 2.html"):
                with open(os.path.join(self.site, rel), "w") as fh:
                    fh.write("<p>x</p>")
            code, r = run_audit(srv.origin, self.out, "--no-ua-matrix", "--expect-local",
                                os.path.join(self.site, "public"))
        codes = {f["code"]: f for f in r["findings"]}
        self.assertIn("PerplexityBot", codes["AI_SEARCH_BLOCKED"]["title"])
        self.assertIn("GPTBot", codes["AI_TRAINING_BLOCKED"]["title"])
        missing = codes["LOCAL_PAGE_MISSING"]["urls"]
        self.assertEqual(sorted(missing), sorted([srv.origin + "/only-local/", srv.origin + "/report%202024.html"]))
        dupes = codes["SYNC_DUPLICATES"]
        self.assertIn("index 2.html (live in production)", dupes["evidence"])
        self.assertIn("about 3.html", dupes["evidence"])
        self.assertNotIn("report 2024", dupes["evidence"])
        self.assertIn("1 answering 200 in production", dupes["title"])
        self.assertNotIn("ROBOTS_MISSING", codes)

    def test_links_through_redirects_and_sitemap_canonicals(self):
        os.makedirs(os.path.join(self.site, "a"))
        body = "<p>" + "word " * 80 + "</p>"
        with fx.LocalServer(self.site) as srv:
            o = srv.origin
            pages = {
                "index.html": '<html lang="en"><head><title>Home page here</title><link rel="canonical" href="%s/">'
                              '</head><body><h1>Home</h1>%s<a href="/a">A</a></body></html>' % (o, body),
                "a/index.html": '<html lang="en"><head><title>Page A title</title><link rel="canonical" href="%s/a/">'
                                '</head><body><h1>A</h1>%s<a href="/">home</a></body></html>' % (o, body),
                "a.html": '<html lang="en"><head><title>Page A old copy</title><link rel="canonical" href="%s/a/">'
                          '</head><body><h1>A</h1>%s</body></html>' % (o, body),
                "sitemap.xml": '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>%s/</loc></url>'
                               "<url><loc>%s/a/</loc></url><url><loc>%s/a.html</loc></url></urlset>" % (o, o, o),
            }
            for rel, text in pages.items():
                with open(os.path.join(self.site, rel), "w") as fh:
                    fh.write(text)
            _, r = run_audit(o, self.out, "--no-ua-matrix", "--no-probes")
        codes = {f["code"]: f for f in r["findings"]}
        # /a 301s to /a/: the page is linked, just through a redirect
        self.assertNotIn("ORPHAN_WITHOUT_JS", codes)
        self.assertIn("LINKS_TO_REDIRECTS", codes)
        self.assertEqual(codes["SITEMAP_NOT_CANONICAL"]["urls"], [o + "/a.html"])
        self.assertNotIn("NOT_IN_SITEMAP", codes)

    def test_baseline_diff(self):
        os.makedirs(self.site)
        with fx.LocalServer(self.site) as srv:
            with open(os.path.join(self.site, "index.html"), "w") as fh:
                fh.write("<html><head><title>x</title></head><body><div id='root'></div><script src='a.js'></script></body></html>")
            run_audit(srv.origin, self.out, "--no-ua-matrix", "--no-probes")
            with open(os.path.join(self.site, "index.html"), "w") as fh:
                fh.write("<html lang='en'><head><title>Example title here</title></head><body><h1>Hi</h1><p>"
                         + "word " * 120 + "</p></body></html>")
            after = os.path.join(self.tmp.name, "after")
            _, r = run_audit(srv.origin, after, "--no-ua-matrix", "--no-probes",
                             "--baseline", os.path.join(self.out, "audit.json"))
        d = r["baseline_diff"]
        self.assertIn("JS_ONLY_CONTENT", [x["code"] for x in d["resolved"]])
        self.assertEqual(d["words"][0]["after"], 121)

    def write(self, rel, text):
        path = os.path.join(self.site, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    PAGE = ("<!doctype html><html lang='en'><head><meta name='viewport' content='width=device-width'>"
            "<title>Example page title</title><link rel='canonical' href='%s'></head><body><h1>Hello</h1>"
            "<p>" + "word " * 80 + "</p><a href='/about/'>About</a></body></html>")

    def test_robots_txt_503_means_everything_is_disallowed(self):
        os.makedirs(self.site)
        with fx.LocalServer(self.site) as srv:
            self.write("index.html", self.PAGE % (srv.origin + "/"))
            srv.handler.routes = {"/robots.txt": (503, {"Content-Type": "text/plain"}, b"busy")}
            code, r = run_audit(srv.origin, self.out, "--no-ua-matrix", "--no-probes", "--fail-on", "critical")
        codes = {f["code"]: f for f in r["findings"]}
        self.assertEqual(codes["ROBOTS_UNREACHABLE"]["severity"], "critical")
        self.assertIn("503", codes["ROBOTS_UNREACHABLE"]["title"])
        self.assertNotIn("ROBOTS_MISSING", codes)
        self.assertEqual(code, 1)
        matrix = {row["token"]: row for row in r["site"]["ai_matrix"]["rows"]}
        self.assertEqual(matrix["Googlebot"]["robots"], "blocked (robots.txt unreachable)")
        self.assertNotIn("AI_SEARCH_BLOCKED", codes, "covered by ROBOTS_UNREACHABLE, not double-reported")
        with open(os.path.join(self.out, "audit.md"), encoding="utf-8") as fh:
            self.assertIn("UNREACHABLE", fh.read())

    def test_robots_and_sitemap_redirects_are_followed(self):
        os.makedirs(self.site)
        with fx.LocalServer(self.site) as srv:
            o = srv.origin
            self.write("index.html", self.PAGE % (o + "/"))
            self.write("about/index.html", self.PAGE % (o + "/about/"))
            self.write("rules/robots.txt", "User-agent: *\nDisallow: /private/\nSitemap: %s/sitemap.xml\n" % o)
            self.write("maps/main.xml", '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>%s/</loc>'
                                        "<lastmod>2026-01-01</lastmod></url><url><loc>%s/about/</loc></url></urlset>" % (o, o))
            srv.handler.routes = {"/robots.txt": (301, {"Location": "/rules/robots.txt"}, b""),
                                  "/sitemap.xml": (302, {"Location": o + "/maps/main.xml"}, b"")}
            _, r = run_audit(o, self.out, "--no-ua-matrix", "--no-probes")
        codes = {f["code"] for f in r["findings"]}
        self.assertFalse({"ROBOTS_MISSING", "ROBOTS_UNREACHABLE", "SITEMAP_MISSING"} & codes, codes)
        self.assertEqual(r["site"]["robots"]["status"], 200)
        self.assertIn("/rules/robots.txt", r["site"]["robots"]["redirects"])
        self.assertEqual(r["site"]["sitemap"]["urls"], [o + "/", o + "/about/"])

    def test_start_url_redirecting_to_another_host_is_followed(self):
        os.makedirs(self.site)
        with fx.LocalServer(self.site) as srv:
            o = srv.origin                                  # http://127.0.0.1:PORT is the canonical host
            self.write("index.html", self.PAGE % (o + "/"))
            self.write("about/index.html", self.PAGE % (o + "/about/"))
            self.write("sitemap.xml", '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>%s/</loc>'
                                      "</url><url><loc>%s/about/</loc></url></urlset>" % (o, o))
            srv.handler.canonical_host = "127.0.0.1:%d" % srv.port
            code, r = run_audit("http://localhost:%d" % srv.port, self.out, "--no-ua-matrix", "--no-probes")
        self.assertEqual(code, 0)
        self.assertEqual(r["start"], o + "/")
        self.assertEqual(r["summary"]["html_200"], 2)
        codes = {f["code"]: f for f in r["findings"]}
        self.assertEqual(codes["START_REDIRECTS"]["severity"], "info")
        self.assertIn("localhost", codes["START_REDIRECTS"]["evidence"])
        self.assertNotIn("SITEMAP_MISSING", codes)

    def test_start_url_redirecting_to_an_error_exits_2(self):
        os.makedirs(self.site)
        with fx.LocalServer(self.site) as srv:
            srv.handler.routes = {"/old/": (301, {"Location": "/gone/"}, b"")}
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = ca.main([srv.origin + "/old/", "--quiet", "--delay", "0", "--out", self.out])
        self.assertEqual(code, 2)
        self.assertIn("redirects to %s/gone/, which answers 404; audit that URL" % srv.origin, err.getvalue())

    def test_bad_arguments_exit_2_not_1(self):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(ca.main(["ftp://example.com/", "--quiet", "--out", self.out]), 2)
            self.assertEqual(ca.main(["https://example.com/", "--quiet", "--out", self.out,
                                      "--baseline", os.path.join(self.tmp.name, "nope.json")]), 2)
            self.assertEqual(ca.main(["https://example.com/", "--quiet", "--out", self.out,
                                      "--expect-local", os.path.join(self.tmp.name, "nope")]), 2)
            # no scheme: https:// is assumed (with a note); nothing listens there, so it is a fetch error
            self.assertEqual(ca.main(["127.0.0.1:9", "--quiet", "--timeout", "2", "--out", self.out]), 2)
        self.assertIn("auditing https://127.0.0.1:9", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_unreachable_start_returns_2(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ca.main(["http://127.0.0.1:9/", "--quiet", "--timeout", "2", "--out", self.out]), 2)


if __name__ == "__main__":
    unittest.main()
