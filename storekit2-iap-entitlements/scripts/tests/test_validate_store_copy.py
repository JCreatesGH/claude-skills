from __future__ import annotations

import json
import os
import unittest

from helpers import EXAMPLES, TempDirTestCase, run_main

import validate_store_copy as copy_check

EXAMPLE = os.path.join(EXAMPLES, "store-listing.md")
REAL_PRIVACY = "https://notes.acme.test/privacy"


class StoreCopyTests(TempDirTestCase):
    def example(self, **replace: str) -> str:
        with open(EXAMPLE, encoding="utf-8") as handle:
            text = handle.read().replace("https://example.com/privacy", REAL_PRIVACY)
        for old, new in replace.items():
            text = text.replace(old.replace("_", " "), new)
        return self.write("listing.md", text)

    def check(self, path: str, *extra: str):
        return run_main(copy_check.main, [path, "--subscription", "--no-em-dash", *extra])

    def test_parse_listing_fields(self) -> None:
        fields = copy_check.parse_listing(EXAMPLE)
        self.assertEqual(fields["name"], "Example Notes: Quick Capture")
        self.assertIn("renews automatically", fields["description"])
        self.assertIn("review_notes", fields)
        self.assertNotIn("Replace every value", " ".join(fields.values()))

    def test_shipped_example_fails_only_on_its_placeholder_url(self) -> None:
        code, out = self.check(EXAMPLE, "--price", "$2.99", "--period", "month")
        self.assertEqual(code, 1, out)
        self.assertEqual(out.count("  FAIL "), 1, out)
        self.assertIn("FAIL no placeholder URL", out)

    def test_example_with_real_privacy_url_passes(self) -> None:
        code, out = self.check(self.example(), "--price", "$2.99", "--period", "month",
                               "--privacy-url", REAL_PRIVACY)
        self.assertEqual(code, 0, out)

    def test_missing_renewal_sentence_fails(self) -> None:
        path = self.example(**{"The subscription renews automatically unless you cancel it": "Cancel it"})
        code, out = self.check(path)
        self.assertEqual(code, 1)
        self.assertIn("FAIL Description says it renews automatically", out)

    def test_missing_eula_fails_unless_own_terms_given(self) -> None:
        with open(EXAMPLE, encoding="utf-8") as handle:
            text = handle.read().replace("https://example.com/privacy", REAL_PRIVACY)
        text = text.replace("https://www.apple.com/legal/internet-services/itunes/dev/stdeula/",
                            "https://notes.acme.test/terms")
        path = self.write("listing.md", text)
        code, out = self.check(path)
        self.assertEqual(code, 1)
        self.assertIn("FAIL Description links the Terms of Use (EULA)", out)
        self.assertEqual(self.check(path, "--terms-url", "https://notes.acme.test/terms")[0], 0)

    def test_wrong_price_and_missing_privacy_fail(self) -> None:
        code, out = self.check(self.example(), "--price", "$3.99")
        self.assertEqual(code, 1)
        self.assertIn("FAIL Description states the price $3.99", out)
        path = self.example(**{"Privacy Policy: " + REAL_PRIVACY: ""})
        code, out = self.check(path)
        self.assertEqual(code, 1)
        self.assertIn("FAIL Description links a privacy policy", out)

    def test_limits_keywords_and_em_dash(self) -> None:
        listing = {
            "name": "N" * 31,
            "subtitle": "Fine subtitle",
            "keywords": "notes, ideas,notes",
            "promotional_text": "Short \u2014 with an em dash",
            "description": "Plain description.",
        }
        path = self.write("listing.json", json.dumps(listing))
        code, out = run_main(copy_check.main, [path, "--no-em-dash"])
        self.assertEqual(code, 1)
        self.assertIn("FAIL Name length: 31/30 chars", out)
        self.assertIn("FAIL Keywords have no spaces around commas", out)
        self.assertIn("FAIL Keywords are unique: notes", out)
        self.assertIn("FAIL no em dashes: Promotional Text", out)

    def test_price_in_name_or_subtitle_fails(self) -> None:
        path = self.write("listing.json", json.dumps({"name": "Notes Pro", "subtitle": "Only $0.99 this week"}))
        code, out = run_main(copy_check.main, [path])
        self.assertEqual(code, 1)
        self.assertIn("FAIL Subtitle has no price (Guideline 2.3.7)", out)
        self.assertIn("PASS Name has no price", out)

    def test_keywords_are_measured_in_bytes(self) -> None:
        path = self.write("listing.json", json.dumps({"keywords": "é" * 51}))  # 51 chars, 102 bytes
        code, out = run_main(copy_check.main, [path])
        self.assertEqual(code, 1)
        self.assertIn("102/100 bytes", out)

    def test_empty_listing_fails(self) -> None:
        path = self.write("empty.md", "nothing here\n")
        self.assertEqual(run_main(copy_check.main, [path])[0], 1)

    def test_unreadable_listing_exits_2_without_a_traceback(self) -> None:
        code, out = run_main(copy_check.main, [self.path("missing.md")])
        self.assertEqual(code, 2, out)
        self.assertIn("FAIL cannot read", out)
        for name, text in (("list.json", "[1, 2]"), ("broken.json", "{not json")):
            code, out = run_main(copy_check.main, [self.write(name, text)])
            self.assertEqual(code, 2, out)


@unittest.skipUnless(os.environ.get("RUN_NETWORK_TESTS") == "1", "set RUN_NETWORK_TESTS=1 to fetch URLs")
class UrlCheckTests(unittest.TestCase):
    def test_apple_eula_is_reachable(self) -> None:
        ok, detail = copy_check.check_url("https://www.apple.com/legal/internet-services/itunes/dev/stdeula/")
        self.assertTrue(ok, detail)

    def test_invalid_domain_fails(self) -> None:
        ok, detail = copy_check.check_url("https://privacy.nonexistent-domain.invalid/policy", timeout=5)
        self.assertFalse(ok, detail)


if __name__ == "__main__":
    unittest.main()
