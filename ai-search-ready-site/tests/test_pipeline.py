"""End to end: site.json -> build_seo.mjs -> inject_seo.py -> served locally -> crawl_audit.py + check_images.py.

Starts from the same JavaScript-only shell the broken fixture uses and expects the audit to come back
with no critical or high findings. Needs `node` on PATH (skipped otherwise).
Run: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)

import check_images as ci  # noqa: E402
import crawl_audit as ca  # noqa: E402
import inject_seo as inj  # noqa: E402
import make_fixture as fx  # noqa: E402

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
</head>
<body>
<main>
<h1>{title}</h1>
<p>{body}</p>
<p><a href="/">Home</a></p>
</main>
</body>
</html>
"""
FILLER = ("Example Studio is a one-person workshop run by Example Person. This page exists so the "
          "pipeline test has a real page at every URL the sitemap lists, with enough plain words that "
          "the audit does not call it thin, and a link back home so it is not an orphan.")


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.site = os.path.join(self.tmp.name, "site")
        self.seo = os.path.join(self.tmp.name, "seo")
        os.makedirs(self.site)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, data):
        path = os.path.join(self.site, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if isinstance(data, bytes) else "w", encoding=None if isinstance(data, bytes) else "utf-8") as fh:
            fh.write(data)

    def test_generate_inject_audit(self):
        with fx.LocalServer(self.site) as srv:
            with open(os.path.join(SKILL, "templates", "site.example.json"), encoding="utf-8") as fh:
                data = json.load(fh)
            data["site"]["url"] = srv.origin
            for w in data["works"]:                    # keep every link on this host
                w.pop("offers", None)
                w["links"] = [l for l in w.get("links", []) if l["href"].startswith("/")]
            data_path = os.path.join(self.tmp.name, "site.json")
            with open(data_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)

            # the starting point: the JavaScript-only shell from the broken fixture, plus the pages
            # site.json names (written first: their files give the sitemap its <lastmod> dates)
            shell = fx.INDEX_HTML % "AAAA"
            shell = shell.replace('<script>window.__DATA__ = {"hero": "data:image/png;base64,AAAA"};</script>\n', "")
            self.write("index.html", shell)
            self.write("app.js", fx.APP_JS)
            self.write("data/site-data.json", "{}")
            for rel in ("timer/index.html", "planner/index.html", "about/index.html", "privacy/index.html"):
                self.write(rel, PAGE.format(title=rel.split("/")[0].title() + " at Example Studio", body=FILLER))
            for slug in ("building-the-timer", "local-first-planner"):
                self.write("blog/%s/index.html" % slug, PAGE.format(title="Post " + slug.replace("-", " "), body=FILLER * 2))
            for img in ("img/apps/example-timer.jpg", "img/example-person.jpg", "img/blog/timer-cover.jpg"):
                self.write(img, fx.tiny_jpeg())
            self.write("og-image.png", fx.png_bytes())

            gen = subprocess.run(
                ["node", os.path.join(SCRIPTS, "build_seo.mjs"), "--data", data_path, "--root", self.site,
                 "--out", self.site, "--fragments", self.seo, "--today", "2026-06-01", "--no-git"],
                capture_output=True, text=True)
            self.assertEqual(gen.returncode, 0, gen.stderr)
            self.assertNotIn("not found under --root", gen.stderr)

            # inject: home page and both posts, twice, to prove the second run changes nothing
            quiet = contextlib.redirect_stdout(io.StringIO())
            home = os.path.join(self.site, "index.html")
            args = [home, "--head", os.path.join(self.seo, "head.html"), "--prerender",
                    os.path.join(self.seo, "prerender.html"), "--meta", os.path.join(self.seo, "meta.json"),
                    "--lang", "en", "--fix-head-noscript", "--ensure-viewport"]
            with quiet:
                self.assertEqual(inj.main(args + ["--in-place"]), 0)
                self.assertEqual(inj.main(args + ["--check"]), 0)
                for slug in ("building-the-timer", "local-first-planner"):
                    post = os.path.join(self.site, "blog", slug, "index.html")
                    pargs = [post, "--head", os.path.join(self.seo, "posts", slug + ".head.html"),
                             "--after-h1", os.path.join(self.seo, "posts", slug + ".byline.html")]
                    self.assertEqual(inj.main(pargs + ["--in-place"]), 0)
                    self.assertEqual(inj.main(pargs + ["--check"]), 0)
                for slug in ("timer", "planner", "about", "privacy"):
                    page = os.path.join(self.site, slug, "index.html")
                    gargs = [page, "--head", os.path.join(self.seo, "pages", slug + ".head.html")]
                    self.assertEqual(inj.main(gargs + ["--in-place"]), 0)
                    self.assertEqual(inj.main(gargs + ["--check"]), 0)

            out = os.path.join(self.tmp.name, "audit")
            with contextlib.redirect_stdout(io.StringIO()):
                code = ca.main([srv.origin + "/", "--delay", "0", "--quiet", "--out", out, "--entity", "Example Person",
                                "--fail-on", "high"])
            with open(os.path.join(out, "audit.json"), encoding="utf-8") as fh:
                report = json.load(fh)

        bad = [(f["severity"], f["code"], f["evidence"]) for f in report["findings"] if f["severity"] in ("critical", "high")]
        self.assertEqual(bad, [])
        self.assertEqual(code, 0)
        home_page = report["pages"][0]
        self.assertGreater(home_page["words"], 80)
        self.assertGreaterEqual(home_page["jsonld"]["count"], 1)
        self.assertEqual(home_page["head_end"]["how"], "explicit")
        site = report["site"]
        self.assertEqual(site["robots"]["status"], 200)
        self.assertEqual(site["llms"]["status"], 200)
        self.assertTrue(site["sitemap"]["declared_in_robots"])
        self.assertEqual(site["sitemap"]["files"][0]["status"], 200)
        self.assertEqual(site["sitemap"]["files"][0]["with_lastmod"], 8)
        self.assertEqual(len(report["pages"]), 8)
        self.assertEqual([f["severity"] for f in report["findings"]], ["low"] * len(report["findings"]))
        codes = {f["code"] for f in report["findings"]}
        self.assertNotIn("SITEMAP_BAD_URLS", codes)
        self.assertNotIn("CANONICAL_REDIRECTS", codes)
        self.assertNotIn("BROKEN_INTERNAL_LINKS", codes)
        self.assertNotIn("CANONICAL_MISSING", codes)
        self.assertNotIn("DESCRIPTION_MISSING", codes)

        images = ci.check(self.site, [], [], 2.0, 0)
        self.assertEqual(images["errors"], [])

        with open(home, encoding="utf-8") as fh:
            html = fh.read()
        self.assertEqual(len(re.findall(r'rel="canonical"', html)), 1)
        self.assertEqual(html.count("<!-- seo:begin"), 1)


if __name__ == "__main__":
    unittest.main()
