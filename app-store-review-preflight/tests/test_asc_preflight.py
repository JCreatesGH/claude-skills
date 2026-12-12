"""Offline tests for scripts/asc_preflight.py (no network, no real key).

Run: python3 -m unittest discover -s tests
The JWT tests generate a throwaway P-256 key with openssl and verify the
signature with openssl, so they need `openssl` on PATH.
"""
from __future__ import annotations

import argparse
import base64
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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import asc_preflight as P  # noqa: E402

API = P.API
APP = "1234567890"


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def raw_to_der(raw):
    def integer(b):
        b = b.lstrip(b"\x00") or b"\x00"
        if b[0] & 0x80:
            b = b"\x00" + b
        return b"\x02" + bytes([len(b)]) + b
    body = integer(raw[:32]) + integer(raw[32:])
    return b"\x30" + bytes([len(body)]) + body


def rel(type_, id_):
    return {"data": {"type": type_, "id": id_}}


# A small fake App Store Connect. Keys are paths without the query string,
# except where pagination needs the full path.
FAKE = {
    f"/v1/apps/{APP}": {"data": {"id": APP, "attributes": {
        "name": "Tidewise: Tide Log", "bundleId": "com.example.app", "primaryLocale": "en-US",
        "contentRightsDeclaration": "DOES_NOT_USE_THIRD_PARTY_CONTENT"}}},
    f"/v1/apps/{APP}/appStoreVersions": {"data": [
        {"id": "v0", "attributes": {"versionString": "1.0", "appStoreState": "READY_FOR_SALE", "createdDate": "2026-01-01T00:00:00Z"}},
        {"id": "v1", "attributes": {"versionString": "1.1", "appStoreState": "PREPARE_FOR_SUBMISSION", "createdDate": "2026-11-01T00:00:00Z",
                                    "copyright": "2026 Example Person", "releaseType": "AFTER_APPROVAL"}}]},
    "/v1/appStoreVersions/v1/build": {"data": {"id": "b1", "attributes": {"version": "7", "processingState": "VALID", "expired": False}}},
    "/v1/builds/b1/preReleaseVersion": {"data": {"id": "pre1", "attributes": {"version": "1.1"}}},
    "/v1/appStoreVersions/v1/appStoreVersionPhasedRelease": {"data": None},
    f"/v1/apps/{APP}/appInfos": {"data": [
        {"id": "i1", "attributes": {"state": "PREPARE_FOR_SUBMISSION", "appStoreAgeRating": "FOUR_PLUS"},
         "relationships": {"primaryCategory": rel("appCategories", "WEATHER")}}]},
    "/v1/appInfos/i1/ageRatingDeclaration": {"data": {"id": "i1", "attributes": dict(
        {k: "NONE" for k in P.AGE_REQUIRED}, advertising=False, ageAssurance=None, kidsAgeBand=None,
        developerAgeRatingInfoUrl=None)}},
    "/v1/appInfos/i1/appInfoLocalizations": {"data": [{"id": "il1", "attributes": {
        "locale": "en-US", "name": "Tidewise: Tide Log", "subtitle": "100% free tide planner",
        "privacyPolicyUrl": "https://example.com/privacy"}}]},
    "/v1/appStoreVersions/v1/appStoreVersionLocalizations": {"data": [{"id": "l1", "attributes": {
        "locale": "en-US", "description": "Tide windows for rockpool walks. Plus is $1.99 a month.",
        "keywords": "beach,coast,shore", "promotionalText": "", "whatsNew": "",
        "supportUrl": "https://example.com/support", "marketingUrl": None}}]},
    "/v1/appStoreVersions/v1/appStoreReviewDetail": {"data": {"id": "rd1", "attributes": {
        "contactFirstName": "Example", "contactLastName": "Person", "contactPhone": "",
        "contactEmail": "review@example.com", "demoAccountRequired": False,
        "notes": "Tidewise plans rockpool walks. No login. On a fresh install tap Load sample beaches."}}},
    f"/v1/apps/{APP}/subscriptionGroups": {"data": [{"id": "g1", "attributes": {}}], "included": [
        {"type": "subscriptions", "id": "s1", "attributes": {"name": "Plus Monthly", "productId": "com.example.app.plus.monthly",
                                                              "state": "READY_TO_SUBMIT", "subscriptionPeriod": "ONE_MONTH"}}]},
    f"/v1/apps/{APP}/appCustomProductPages": {"data": [
        {"id": "cpp1", "attributes": {"name": "Rockpools"},
         "relationships": {"appCustomProductPageVersions": {"data": [{"type": "appCustomProductPageVersions", "id": "cv1"}]}}}],
        "included": [{"type": "appCustomProductPageVersions", "id": "cv1", "attributes": {"state": "PREPARE_FOR_SUBMISSION"}}]},
    "/v1/appCustomProductPageVersions/cv1/appCustomProductPageLocalizations": {"data": [
        {"id": "cl1", "attributes": {"locale": "en-US", "promotionalText": "Rockpool tides, no cost."}}]},
    "/v1/appCustomProductPageLocalizations/cl1/searchKeywords": {"data": [
        {"type": "appKeywords", "id": "beach"}, {"type": "appKeywords", "id": "rockpool"}, {"type": "appKeywords", "id": "surf"}]},
    # The live (approved) version still has "rockpool"; the draft dropped it.
    "/v1/appStoreVersions/v0/appStoreVersionLocalizations": {"data": [{"id": "l0", "attributes": {
        "locale": "en-US", "keywords": "beach,rockpool,coast"}}]},
    "/v1/appStoreVersionLocalizations/l1/appScreenshotSets": {"data": [
        {"id": "ss1", "attributes": {"screenshotDisplayType": "APP_IPHONE_67"},
         "relationships": {"appScreenshots": {"data": [{"type": "appScreenshots", "id": "sh1"}, {"type": "appScreenshots", "id": "sh2"}]}}}],
        "included": [
            {"type": "appScreenshots", "id": "sh1", "attributes": {"fileName": "1.png", "assetDeliveryState": {"state": "COMPLETE"}}},
            {"type": "appScreenshots", "id": "sh2", "attributes": {"fileName": "2.png", "assetDeliveryState": {"state": "AWAITING_UPLOAD"}}}]},
    f"/v1/appPriceSchedules/{APP}/manualPrices": {"data": [{"id": "mp1"}]},
    f"/v1/apps/{APP}/appAvailabilityV2": {"data": {"id": "av1"}},
    "/v2/appAvailabilities/av1/territoryAvailabilities": {
        "data": [{"attributes": {"available": True}, "relationships": {"territory": rel("territories", "USA")}},
                 {"attributes": {"available": True}, "relationships": {"territory": rel("territories", "GBR")}},
                 {"attributes": {"available": False}, "relationships": {"territory": rel("territories", "CHN")}}],
        "links": {"next": API + "/v2/appAvailabilities/av1/territoryAvailabilities?cursor=Mg"}},
    "/v2/appAvailabilities/av1/territoryAvailabilities?cursor=Mg": {
        "data": [{"attributes": {"available": True}, "relationships": {"territory": rel("territories", "CAN")}}]},
    f"/v1/apps/{APP}/inAppPurchasesV2": {"data": [{"id": "iap1", "attributes": {"productId": "com.example.app.tip", "state": "MISSING_METADATA"}}]},
    "/v2/inAppPurchases/iap1/appStoreReviewScreenshot": {"data": None},
    "/v2/inAppPurchases/iap1/inAppPurchaseLocalizations": {"data": [
        {"id": "il-1", "attributes": {"locale": "en-US", "name": "Launch Discount Tip", "description": "A small thank-you"}}]},
    "/v1/subscriptions/s1/subscriptionLocalizations": {"data": [
        {"id": "sl-1", "attributes": {"locale": "en-US", "name": "Plus Monthly", "description": "Year-ahead tide calendars"}},
        {"id": "sl-2", "attributes": {"locale": "de-DE", "name": "Plus Monatlich", "description": "Kostenlos testen"}}]},
    "/v2/inAppPurchases/iap1/inAppPurchaseAvailability": {"data": {"id": "ia1"}},
    "/v1/inAppPurchaseAvailabilities/ia1/availableTerritories": {"data": [{"id": "USA"}]},
    "/v1/subscriptions/s1/appStoreReviewScreenshot": {"data": {"id": "shot"}},
    "/v1/subscriptions/s1/subscriptionAvailability": {"data": {"id": "sa1"}},
    "/v1/subscriptionAvailabilities/sa1/availableTerritories": {"data": [{"id": "USA"}, {"id": "GBR"}, {"id": "CAN"}]},
    "/v1/subscriptions/s1/introductoryOffers": {"data": [
        {"attributes": {"offerMode": "FREE_TRIAL", "duration": "ONE_WEEK"}, "relationships": {"territory": rel("territories", "USA")}}]},
    "/v1/reviewSubmissions": {"data": [{"id": "rs1", "attributes": {"state": "UNRESOLVED_ISSUES"}}]},
}


class FakeFetch:
    def __init__(self, table):
        self.table, self.paths = table, []

    def __call__(self, path):
        self.paths.append(path)
        if path in self.table:
            return 200, self.table[path]
        base = path.split("?")[0]
        if base in self.table:
            return 200, self.table[base]
        return 404, {"errors": [{"code": "NOT_FOUND", "detail": base}]}


def opts(**kw):
    d = dict(version=None, no_urls=True, skip_iaps=False, typography=False, forbid=[], allow=[], download_shots=None)
    d.update(kw)
    return argparse.Namespace(**d)


def find(rows, status, check, where=None):
    return [r for r in rows if r["status"] == status and check in r["check"] and (where is None or r["where"] == where)]


class PreflightAgainstFakeApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fetch = FakeFetch(FAKE)
        client = P.Client(fetch=cls.fetch)
        cls.rep, cls.listing = P.run(client, APP, opts())
        cls.rows = cls.rep.rows

    def test_picks_the_editable_version_and_checks_the_build(self):
        self.assertTrue(find(self.rows, "PASS", "target version"))
        self.assertIn("1.1", find(self.rows, "PASS", "target version")[0]["detail"])
        self.assertTrue(find(self.rows, "PASS", "build attached + VALID"))

    def test_shared_lint_rules_run_on_stored_copy(self):
        self.assertTrue(find(self.rows, "FAIL", "price word", "en-US.subtitle"))
        self.assertTrue(find(self.rows, "FAIL", "required", "en-US.whatsNew"))
        self.assertTrue(find(self.rows, "FAIL", "Terms of Use (EULA) link", "en-US.description"))  # no link, no custom EULA
        self.assertTrue(find(self.rows, "WARN", "subscription terms (recommended)", "en-US.description"))
        self.assertTrue(find(self.rows, "FAIL", "price word", "en-US.page[Rockpools]"))

    def test_page_keywords_compare_against_the_approved_version(self):
        r = find(self.rows, "FAIL", "page keywords", "en-US.page[Rockpools]")
        self.assertTrue(r)
        self.assertIn("surf", r[0]["detail"])           # in neither keyword field
        self.assertNotIn("rockpool", r[0]["detail"])    # dropped from the draft, still in the approved version
        self.assertIn("latest approved", r[0]["detail"])
        self.assertIn("/v1/appStoreVersions/v0/appStoreVersionLocalizations", self.fetch.paths)

    def test_stored_purchase_names_are_linted(self):
        self.assertTrue(find(self.rows, "FAIL", "price word", "en-US.iap[Launch Discount Tip]"))
        self.assertTrue(find(self.rows, "FAIL", "price word", "de-DE.iap[Plus Monatlich]"))  # locale with no version localization
        self.assertFalse([r for r in self.rows if r["where"] == "de-DE" and r["check"] == "required"])
        self.assertEqual(self.listing["locales"]["en-US"]["iaps"][0]["name"], "Launch Discount Tip")

    def test_age_rating_questionnaire(self):
        r = find(self.rows, "FAIL", "age rating questionnaire")
        self.assertTrue(r)
        self.assertIn("ageAssurance", r[0]["detail"])
        self.assertNotIn("kidsAgeBand", r[0]["detail"])       # optional, null is fine
        self.assertNotIn("developerAgeRatingInfoUrl", r[0]["detail"])

    def test_age_rating_answered_or_newer_questions(self):
        table = dict(FAKE)
        answered = {k: "NONE" for k in P.AGE_REQUIRED}
        table["/v1/appInfos/i1/ageRatingDeclaration"] = {"data": {"id": "i1", "attributes": dict(answered, kidsAgeBand=None)}}
        rep, _ = P.run(P.Client(fetch=FakeFetch(table)), APP, opts(skip_iaps=True))
        self.assertTrue(find(rep.rows, "PASS", "age rating questionnaire"))
        table["/v1/appInfos/i1/ageRatingDeclaration"] = {"data": {"id": "i1", "attributes": dict(answered, lootBox=None)}}
        rep, _ = P.run(P.Client(fetch=FakeFetch(table)), APP, opts(skip_iaps=True))
        self.assertTrue(find(rep.rows, "WARN", "age rating questionnaire"))
        self.assertFalse(find(rep.rows, "FAIL", "age rating questionnaire"))

    def test_custom_eula_satisfies_the_terms_link(self):
        table = dict(FAKE)
        table[f"/v1/apps/{APP}/endUserLicenseAgreement"] = {"data": {"type": "endUserLicenseAgreements", "id": "e1"}}
        rep, listing = P.run(P.Client(fetch=FakeFetch(table)), APP, opts(skip_iaps=True))
        self.assertTrue(find(rep.rows, "PASS", "Terms of Use (EULA) link", "en-US.description"))
        self.assertFalse(find(rep.rows, "FAIL", "Terms of Use (EULA) link"))
        self.assertTrue(listing["app"]["customEula"])

    def test_medical_category_gets_the_device_declaration_row(self):
        self.assertTrue(find(self.rows, "MANUAL", "web-only declarations"))
        table = dict(FAKE)
        table[f"/v1/apps/{APP}/appInfos"] = {"data": [
            {"id": "i1", "attributes": {"state": "PREPARE_FOR_SUBMISSION", "appStoreAgeRating": "FOUR_PLUS"},
             "relationships": {"primaryCategory": rel("appCategories", "HEALTH_AND_FITNESS")}}]}
        rep, _ = P.run(P.Client(fetch=FakeFetch(table)), APP, opts(skip_iaps=True))
        r = find(rep.rows, "MANUAL", "regulated medical device declaration")
        self.assertTrue(r and "Declare Regulated Medical Device" in r[0]["detail"])

    def test_review_contact(self):
        r = find(self.rows, "FAIL", "review contact")
        self.assertTrue(r and "contactPhone" in r[0]["detail"])

    def test_screenshots(self):
        r = find(self.rows, "FAIL", "screenshots", "en-US")
        self.assertTrue(r and "AWAITING_UPLOAD" in r[0]["detail"])
        self.assertTrue(find(self.rows, "WARN", "iPad screenshots", "en-US"))

    def test_screenshots_fall_back_to_asset_library_placements(self):
        table = dict(FAKE)
        table["/v1/appStoreVersionLocalizations/l1/appScreenshotSets"] = {"data": []}
        rep, _ = P.run(P.Client(fetch=FakeFetch(table)), APP, opts(skip_iaps=True))
        r = find(rep.rows, "FAIL", "screenshots", "en-US")
        self.assertTrue(r and "no screenshots uploaded" in r[0]["detail"])
        table["/v1/appStoreVersionLocalizations/l1/placements"] = {"data": [
            {"id": "pl1", "attributes": {"placementType": "APP_SCREENSHOT", "state": "PARENT_PREPARE_FOR_SUBMISSION"}}]}
        fetch = FakeFetch(table)
        rep, _ = P.run(P.Client(fetch=fetch), APP, opts(skip_iaps=True))
        self.assertTrue(find(rep.rows, "WARN", "screenshots", "en-US"))
        self.assertFalse(find(rep.rows, "FAIL", "screenshots", "en-US"))
        self.assertTrue(any("placements?filter%5BplacementType%5D=APP_SCREENSHOT" in x for x in fetch.paths))
        table["/v1/appStoreVersionLocalizations/l1/placements"]["data"].append(
            {"id": "pl2", "attributes": {"placementType": "APP_SCREENSHOT", "state": "FAILED"}})
        rep, _ = P.run(P.Client(fetch=FakeFetch(table)), APP, opts(skip_iaps=True))
        self.assertTrue(find(rep.rows, "FAIL", "screenshots", "en-US"))

    def test_pagination_and_availability(self):
        r = find(self.rows, "PASS", "availability")
        self.assertTrue(r and r[0]["detail"].startswith("3 territories"))

    def test_iap_and_subscription_checks(self):
        r = find(self.rows, "FAIL", "in-app purchase")
        self.assertTrue(r)
        self.assertIn("MISSING_METADATA", r[0]["detail"])
        self.assertIn("no review screenshot", r[0]["detail"])
        self.assertIn("not sold in 2", r[0]["detail"])
        self.assertTrue(find(self.rows, "PASS", "subscription"))
        self.assertTrue(find(self.rows, "WARN", "trial coverage"))

    def test_open_rejected_submission(self):
        r = find(self.rows, "WARN", "review submissions")
        self.assertTrue(r and "Update Review" in r[0]["detail"])

    def test_manual_rows_present(self):
        self.assertTrue(find(self.rows, "MANUAL", "App Privacy published"))

    def test_only_api_paths_requested(self):
        for p in self.fetch.paths:
            self.assertTrue(p.startswith("/v"), p)

    def test_dumped_listing_lints_offline(self):
        import lint_listing
        rows = lint_listing.lint({"app": self.listing["app"], "locales": {
            k: {f: v for f, v in c.items() if not f.startswith("_")} for k, c in self.listing["locales"].items()}})
        self.assertTrue([r for r in rows if r["status"] == "FAIL"])

    def test_live_only_app_is_audited_with_a_warning(self):
        table = dict(FAKE)
        table[f"/v1/apps/{APP}/appStoreVersions"] = {"data": [
            {"id": "v1", "attributes": {"versionString": "1.1", "appStoreState": "READY_FOR_SALE", "createdDate": "2026-11-01T00:00:00Z",
                                        "copyright": "2026 Example Person", "releaseType": "AFTER_APPROVAL"}}]}
        rep, _ = P.run(P.Client(fetch=FakeFetch(table)), APP, opts(skip_iaps=True))
        self.assertTrue(find(rep.rows, "WARN", "target version"))

    def test_missing_app_is_a_fail_not_a_crash(self):
        rep, listing = P.run(P.Client(fetch=FakeFetch({})), "999", opts())
        self.assertIsNone(listing)
        self.assertTrue(find(rep.rows, "FAIL", "app record"))


class ReadOnlyGuarantees(unittest.TestCase):
    def test_source_never_uses_a_write_method(self):
        src = (ROOT / "scripts" / "asc_preflight.py").read_text(encoding="utf-8")
        methods = re.findall(r'method\s*=\s*"([A-Z]+)"', src)
        self.assertTrue(methods)
        self.assertEqual(set(methods), {"GET"})
        for verb in ("POST", "PATCH", "DELETE", "PUT"):
            self.assertNotIn(f'"{verb}"', src)

    def test_token_is_never_sent_to_another_host(self):
        c = P.Client(key_id="X", issuer="Y", key_path="/nonexistent")
        with self.assertRaises(ValueError):
            c._http_get("https://example.com/v1/apps")

    def test_api_opener_refuses_redirects(self):
        c = P.Client(fetch=lambda p: (200, {}))
        self.assertTrue(any(isinstance(h, P._NoRedirect) for h in c._opener.handlers))
        self.assertIsNone(P._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example"))


class ScreenshotDownload(unittest.TestCase):
    def test_template_url_is_filled_and_sent_without_credentials(self):
        import io
        seen = {}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            seen["headers"] = dict(req.header_items())
            return Resp(b"\x89PNG fake")

        tmp = Path(tempfile.mkdtemp(prefix="asc-shot-test-"))
        orig = P.urllib.request.urlopen
        P.urllib.request.urlopen = fake_urlopen
        try:
            attrs = {"fileName": "01 home screen.png", "imageAsset": {
                "templateUrl": "https://is1-ssl.example/image/thumb/abc/{w}x{h}bb.{f}", "width": 1290, "height": 2796}}
            P.download_shot(attrs, tmp / "en-US" / "APP_IPHONE_67", 1)
        finally:
            P.urllib.request.urlopen = orig
        try:
            self.assertEqual(seen["url"], "https://is1-ssl.example/image/thumb/abc/1290x2796bb.png")
            self.assertNotIn("Authorization", seen["headers"])
            out = tmp / "en-US" / "APP_IPHONE_67" / "01-01_home_screen.png"
            self.assertEqual(out.read_bytes(), b"\x89PNG fake")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FakeResponse(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    """Stands in for the urllib opener: returns a canned body or raises."""

    def __init__(self, outcome):
        self.outcome, self.calls = outcome, 0

    def open(self, req, timeout=None):
        self.calls += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return FakeResponse(self.outcome)


class HttpFailures(unittest.TestCase):
    def setUp(self):
        self.sleep = P.time.sleep
        P.time.sleep = lambda s: None

    def tearDown(self):
        P.time.sleep = self.sleep

    def client(self, outcome):
        c = P.Client(key_id="X", issuer="Y", key_path="/nonexistent")
        c.token = lambda: "test-token"
        c._opener = FakeOpener(outcome)
        return c

    def test_non_json_200_is_a_setup_error(self):
        with self.assertRaises(P.SetupError):
            self.client(b"<html>captive portal</html>")._http_get("/v1/apps")

    def test_connection_refused_is_retried_then_a_setup_error(self):
        c = self.client(P.urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")))
        with self.assertRaises(P.SetupError) as cm:
            c._http_get("/v1/apps")
        self.assertIn("cannot reach", str(cm.exception))
        self.assertEqual(c._opener.calls, 3)

    def test_retry_after_as_http_date_does_not_crash(self):
        e = P.urllib.error.HTTPError(P.API + "/v1/apps", 429, "Too Many Requests",
                                     {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, io.BytesIO(b'{"errors": []}'))
        c = self.client(e)
        status, _ = c._http_get("/v1/apps")
        self.assertEqual(status, 429)
        self.assertEqual(c._opener.calls, 3)
        self.assertEqual(P.retry_delay("Wed, 21 Oct 2026 07:28:00 GMT", 0), 5)
        self.assertEqual(P.retry_delay("120", 0), 60)


@unittest.skipUnless(shutil.which("openssl"), "openssl not on PATH")
class Es256Jwt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="asc-jwt-test-"))
        ec = cls.tmp / "ec.pem"
        cls.key = cls.tmp / "AuthKey_TESTKEY123.p8"   # same PKCS#8 PEM shape as Apple's .p8
        cls.pub = cls.tmp / "pub.pem"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ec)], check=True, capture_output=True)
        subprocess.run(["openssl", "pkcs8", "-topk8", "-nocrypt", "-in", str(ec), "-out", str(cls.key)], check=True, capture_output=True)
        subprocess.run(["openssl", "ec", "-in", str(ec), "-pubout", "-out", str(cls.pub)], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def verify(self, token):
        head, payload, sig = token.split(".")
        raw = b64d(sig)
        self.assertEqual(len(raw), 64)
        (self.tmp / "msg").write_bytes(f"{head}.{payload}".encode())
        (self.tmp / "sig.der").write_bytes(raw_to_der(raw))
        out = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(self.pub), "-signature", str(self.tmp / "sig.der"), str(self.tmp / "msg")],
                             capture_output=True, text=True)
        self.assertIn("Verified OK", out.stdout, out.stderr)
        return json.loads(b64d(head)), json.loads(b64d(payload))

    def test_openssl_signer(self):
        h, p = self.verify(P.make_token("TESTKEY123", "REPLACE_WITH_ISSUER_ID", self.key, signer="openssl", now=1_800_000_000))
        self.assertEqual(h, {"alg": "ES256", "kid": "TESTKEY123", "typ": "JWT"})
        self.assertEqual(p["aud"], "appstoreconnect-v1")
        self.assertEqual(p["iss"], "REPLACE_WITH_ISSUER_ID")
        self.assertLessEqual(p["exp"] - p["iat"], 1200)

    def test_individual_key_uses_sub(self):
        _, p = self.verify(P.make_token("TESTKEY123", None, self.key, signer="openssl"))
        self.assertEqual(p["sub"], "user")
        self.assertNotIn("iss", p)

    def test_cryptography_signer_if_installed(self):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest("cryptography not installed")
        self.verify(P.make_token("TESTKEY123", "ISSUER", self.key, signer="cryptography"))

    def test_der_to_raw_pads_short_integers(self):
        der = raw_to_der(b"\x00" * 31 + b"\x05" + b"\x7f" * 32)
        self.assertEqual(P.der_to_raw(der), b"\x00" * 31 + b"\x05" + b"\x7f" * 32)

    def test_key_lookup_uses_asc_key_path(self):
        import os
        old = os.environ.get("ASC_KEY_PATH")
        os.environ["ASC_KEY_PATH"] = str(self.key)
        try:
            self.assertEqual(P.find_key("TESTKEY123"), self.key)
        finally:
            if old is None:
                del os.environ["ASC_KEY_PATH"]
            else:
                os.environ["ASC_KEY_PATH"] = old


@unittest.skipUnless(shutil.which("openssl"), "openssl not on PATH")
class SetupErrorsExitTwo(unittest.TestCase):
    """Exit 1 means 'the listing has FAIL rows'. Setup problems must exit 2."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="asc-exit-test-"))
        ec = cls.tmp / "ec.pem"
        cls.key = cls.tmp / "AuthKey_TESTKEY123.p8"
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ec)], check=True, capture_output=True)
        subprocess.run(["openssl", "pkcs8", "-topk8", "-nocrypt", "-in", str(ec), "-out", str(cls.key)], check=True, capture_output=True)
        cls.garbage = cls.tmp / "AuthKey_GARBAGE.p8"
        cls.garbage.write_text("-----BEGIN PRIVATE KEY-----\nnot a key\n-----END PRIVATE KEY-----\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def main(self, key, *args):
        saved = {k: os.environ.get(k) for k in ("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_KEY_PATH")}
        os.environ.update(ASC_KEY_ID="TESTKEY123", ASC_ISSUER_ID="REPLACE_WITH_ISSUER_ID", ASC_KEY_PATH=str(key))
        sleep, P.time.sleep = P.time.sleep, (lambda s: None)
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = P.main([APP, "--no-urls", *args])
        finally:
            P.time.sleep = sleep
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return rc, err.getvalue()

    def test_unreachable_api_exits_2(self):
        api = P.API
        P.API = "https://127.0.0.1:9"   # nothing listens on the discard port
        try:
            rc, err = self.main(self.key, "--signer", "openssl")
        finally:
            P.API = api
        self.assertEqual(rc, 2, err)
        self.assertIn("cannot reach", err)

    def test_garbage_key_exits_2_with_openssl(self):
        rc, err = self.main(self.garbage, "--signer", "openssl")
        self.assertEqual(rc, 2, err)
        self.assertIn("setup error", err)

    def test_garbage_key_exits_2_with_cryptography(self):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest("cryptography not installed")
        rc, err = self.main(self.garbage, "--signer", "cryptography")
        self.assertEqual(rc, 2, err)
        self.assertIn("cannot read the .p8 key", err)


if __name__ == "__main__":
    unittest.main()
