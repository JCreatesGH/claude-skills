"""Tests for scripts/lint_listing.py. Run: python3 -m unittest discover -s tests"""
from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import lint_listing as L  # noqa: E402


def load(name):
    return json.loads((ROOT / "examples" / name).read_text(encoding="utf-8"))


def find(rows, status, where=None, check=None):
    return [r for r in rows if r["status"] == status
            and (where is None or r["where"] == where)
            and (check is None or check in r["check"])]


class CleanExample(unittest.TestCase):
    def test_clean_listing_has_no_fail_or_warn(self):
        rows = L.lint(load("listing.example.json"), L.Options(typography=True, max_caption_words=6))
        self.assertEqual(find(rows, "FAIL"), [])
        self.assertEqual(find(rows, "WARN"), [])
        self.assertTrue(find(rows, "PASS", "en-US.description", "Terms of Use (EULA) link"))
        self.assertTrue(find(rows, "PASS", "en-US.description", "subscription terms (recommended)"))

    def test_cli_exit_codes(self):
        ok = subprocess.run([sys.executable, str(ROOT / "scripts" / "lint_listing.py"), str(ROOT / "examples" / "listing.example.json")], capture_output=True)
        bad = subprocess.run([sys.executable, str(ROOT / "scripts" / "lint_listing.py"), str(ROOT / "examples" / "listing.bad.json")], capture_output=True)
        self.assertEqual(ok.returncode, 0, ok.stdout.decode())
        self.assertEqual(bad.returncode, 1)


class BadExample(unittest.TestCase):
    def setUp(self):
        self.rows = L.lint(load("listing.bad.json"), L.Options(typography=True))

    def test_limits(self):
        self.assertTrue(find(self.rows, "FAIL", "en-US.subtitle", "length"))
        kw = find(self.rows, "FAIL", "en-US.keywords", "length")
        self.assertTrue(kw and "106/100 bytes" in kw[0]["detail"])
        # The same field is only 99 characters: counting characters would have passed it.
        self.assertLessEqual(len(load("listing.bad.json")["locales"]["en-US"]["keywords"]), 100)
        self.assertTrue(find(self.rows, "FAIL", "en-US.whatsNew", "required"))

    def test_price_words_in_every_price_field(self):
        for where in ("en-US.name", "en-US.subtitle", "en-US.promotionalText", "en-US.captions[1]", "en-US.page[Fishing]"):
            self.assertTrue(find(self.rows, "FAIL", where, "price word"), where)
        self.assertTrue(find(self.rows, "FAIL", "en-US.iap[Tide Plus Monthly Subscription Pass]", "price word"))

    def test_description_price_words_are_info_only(self):
        self.assertFalse(find(self.rows, "FAIL", "en-US.description", "price word"))
        self.assertTrue(find(self.rows, "INFO", "en-US.description", "price words"))

    def test_missing_eula_link_fails_and_terms_wording_only_warns(self):
        self.assertTrue(find(self.rows, "FAIL", "en-US.description", "Terms of Use (EULA) link"))
        r = find(self.rows, "WARN", "en-US.description", "subscription terms (recommended)")
        self.assertTrue(r)
        self.assertIn("cancel 24 hours before renewal", r[0]["detail"])
        self.assertFalse(find(self.rows, "FAIL", "en-US.description", "subscription terms"))

    def test_keyword_hygiene(self):
        self.assertTrue(find(self.rows, "WARN", "en-US.keywords", "duplicate"))
        self.assertTrue(find(self.rows, "WARN", "en-US.keywords", "spaces after commas"))
        self.assertTrue(find(self.rows, "WARN", "en-US.keywords", "repeats name/subtitle"))

    def test_other_checks(self):
        self.assertTrue(find(self.rows, "FAIL", "en-US.page[Fishing]", "page keywords"))
        self.assertTrue(find(self.rows, "FAIL", "en-US.reviewNotes", "placeholder"))
        self.assertTrue(find(self.rows, "FAIL", "en-US.name", "typography"))
        self.assertTrue(find(self.rows, "WARN", "en-US.description", "other platform"))
        self.assertTrue(find(self.rows, "WARN", "en-US.reviewNotes", "Kids Category"))
        self.assertTrue(find(self.rows, "FAIL", None, "name length"))
        self.assertTrue(find(self.rows, "FAIL", None, "description length"))

    def test_typography_is_opt_in(self):
        rows = L.lint(load("listing.bad.json"))
        self.assertFalse(find(rows, "FAIL", None, "typography"))


class Rules(unittest.TestCase):
    def base(self):
        return copy.deepcopy(load("listing.example.json"))

    def test_ambiguous_price_word_warns_and_allow_clears_it(self):
        d = self.base()
        d["locales"]["en-US"]["subtitle"] = "Price a job before you go"
        rows = L.lint(d)
        self.assertTrue(find(rows, "WARN", "en-US.subtitle", "price word?"))
        self.assertFalse(find(rows, "FAIL", "en-US.subtitle"))
        rows = L.lint(d, L.Options(allow=[r"price a job"]))
        self.assertFalse(find(rows, "WARN", "en-US.subtitle", "price word?"))

    def test_free_inside_words_is_not_flagged(self):
        d = self.base()
        d["locales"]["en-US"]["promotionalText"] = "Freezer inventory and a carefree start."
        self.assertFalse(find(L.lint(d), "FAIL", "en-US.promotionalText"))

    def test_free_compounds_warn_but_price_compounds_fail(self):
        d = self.base()
        loc = d["locales"]["en-US"]
        loc["subtitle"] = "Distraction-free writing"
        loc["promotionalText"] = "Free up your evenings: hands-free logging."
        rows = L.lint(d)
        self.assertFalse(find(rows, "FAIL", "en-US.subtitle"))
        self.assertTrue(find(rows, "WARN", "en-US.subtitle", "price word?"))
        self.assertFalse(find(rows, "FAIL", "en-US.promotionalText"))
        self.assertEqual(len(find(rows, "WARN", "en-US.promotionalText", "price word?")), 2)
        for text in ("Free tide tables", "Cost-free tide tables", "A free-to-play tide quiz", "Subscription-free"):
            loc["subtitle"] = text
            self.assertTrue(find(L.lint(d), "FAIL", "en-US.subtitle", "price word"), text)

    def test_localized_free_and_currency(self):
        d = self.base()
        d["locales"]["en-US"]["subtitle"] = "Kostenlos, jetzt 2,99 \u20ac"
        d["locales"]["en-US"]["promotionalText"] = "Now \u00a31.99 for launch week."
        rows = L.lint(d)
        self.assertTrue(find(rows, "FAIL", "en-US.subtitle", "price word"))
        self.assertTrue(find(rows, "FAIL", "en-US.promotionalText", "price word"))

    def test_eula_link_rules_by_locale(self):
        d = self.base()
        de = {"name": "Tidewise: Gezeiten", "subtitle": "Ebbe planen, offline", "keywords": "strand,ebbe,flut",
              "description": "Tidewise Plus verl\u00e4ngert sich automatisch, wenn es nicht mindestens 24 Stunden "
                             "vor Ablauf in den Einstellungen gek\u00fcndigt wird. Monatlich 1,99 \u20ac.\n\n"
                             "Nutzungsbedingungen: https://www.apple.com/legal/internet-services/itunes/dev/stdeula/"}
        d["locales"] = {"de-DE": de}
        rows = L.lint(d)
        self.assertEqual(find(rows, "FAIL", "de-DE.description"), [])
        self.assertTrue(find(rows, "PASS", "de-DE.description", "Terms of Use (EULA) link"))
        self.assertFalse(find(rows, "WARN", "de-DE.description", "subscription terms"))   # English-only check
        de["description"] = "Tidewise Plus kostet 1,99 \u20ac im Monat.\n\nMehr: https://example.com/de/info"
        self.assertTrue(find(L.lint(d), "WARN", "de-DE.description", "Terms of Use (EULA) link"))
        de["description"] = "Tidewise Plus kostet 1,99 \u20ac im Monat."
        self.assertTrue(find(L.lint(d), "FAIL", "de-DE.description", "Terms of Use (EULA) link"))   # no link at all
        d["app"]["customEula"] = True
        self.assertTrue(find(L.lint(d), "PASS", "de-DE.description", "Terms of Use (EULA) link"))

    def test_privacy_link_alone_is_not_a_eula_link(self):
        d = self.base()
        loc = d["locales"]["en-US"]
        loc["description"] = loc["description"].split("Terms of Use (EULA)")[0] + "Privacy Policy: https://example.com/privacy"
        self.assertTrue(find(L.lint(d), "FAIL", "en-US.description", "Terms of Use (EULA) link"))

    def test_page_keywords_use_live_keywords_when_known(self):
        d = self.base()
        loc = d["locales"]["en-US"]
        loc["customPages"][0]["keywords"] = ["rockpool", "tidepool"]
        self.assertTrue(find(L.lint(d), "FAIL", "en-US.page[Rockpool walks]", "page keywords"))
        loc["liveKeywords"] = "tidepool,rockpool,beach"
        self.assertFalse(find(L.lint(d), "FAIL", "en-US.page[Rockpool walks]", "page keywords"))

    def test_first_release_does_not_require_whats_new(self):
        d = self.base()
        d["app"]["isUpdate"] = False
        d["locales"]["en-US"]["whatsNew"] = ""
        self.assertFalse(find(L.lint(d), "FAIL", "en-US.whatsNew"))

    def test_forbidden_terms(self):
        d = self.base()
        d["locales"]["en-US"]["description"] += "\nThanks to Example Person for the idea."
        rows = L.lint(d, L.Options(forbid=["Example Person"]))
        self.assertTrue(find(rows, "FAIL", "en-US.description", "forbidden term"))

    def test_missing_review_notes_key_is_skipped_but_empty_warns(self):
        d = self.base()
        del d["locales"]["en-US"]["reviewNotes"]
        self.assertFalse(find(L.lint(d), "WARN", "en-US.reviewNotes"))
        d["locales"]["en-US"]["reviewNotes"] = ""
        self.assertTrue(find(L.lint(d), "WARN", "en-US.reviewNotes"))

    def test_sibling_overlap(self):
        a = self.base()
        b = self.base()
        b["locales"]["en-US"]["name"] = "Shoreline: Tide Planner"
        b["locales"]["en-US"]["subtitle"] = "Other subtitle"
        rows = L.lint(a, L.Options(siblings=[("sibling.json", b)]))
        self.assertTrue(find(rows, "WARN", "vs sibling.json", "shared keywords"))
        self.assertTrue(find(rows, "WARN", "vs sibling.json", "same first keyword"))
        self.assertTrue(find(rows, "WARN", "vs sibling.json", "shared word in app names"))
        self.assertTrue(find(rows, "WARN", "vs sibling.json", "shared 4-word phrases"))
        self.assertTrue(find(rows, "WARN", "vs sibling.json", "same review-notes opening"))
        self.assertTrue(find(rows, "WARN", "vs sibling.json", "shared IAP names"))

    def test_distinct_sibling_passes(self):
        a = self.base()
        b = {"locales": {"en-US": {"name": "Ledgerly", "subtitle": "Mileage log for couriers",
                                   "keywords": "mileage,courier,delivery,expenses,tax,odometer",
                                   "description": "Log each delivery run and export a mileage report at tax time."}}}
        rows = L.lint(a, L.Options(siblings=[("other.json", b)]))
        self.assertFalse(find(rows, "WARN", "vs other.json"))


class BadInput(unittest.TestCase):
    """Exit 1 means 'the listing has FAIL rows'. Bad input must exit 2."""

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "scripts" / "lint_listing.py"), *args], capture_output=True, text=True)

    def test_bad_input_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_json = Path(tmp) / "bad.json"
            bad_json.write_text("{not json", encoding="utf-8")
            array = Path(tmp) / "array.json"
            array.write_text("[1, 2]", encoding="utf-8")
            example = str(ROOT / "examples" / "listing.example.json")
            for args in ([str(Path(tmp) / "missing.json")], [str(bad_json)], [str(array)],
                         [example, "--allow", "price (a"], [example, "--forbid-file", str(Path(tmp) / "nope.txt")]):
                r = self.run_cli(*args)
                self.assertEqual(r.returncode, 2, (args, r.stderr))
                self.assertIn("error:", r.stderr)
                self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
