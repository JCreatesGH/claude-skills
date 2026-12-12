#!/usr/bin/env python3
"""Read-only App Store Connect preflight for one iOS app. GET requests only.

Reads what is actually stored in App Store Connect (not your repo's plan) and
prints a PASS/WARN/FAIL/MANUAL table: target version and build, version and
app fields that make a submit fail with a vague "cannot be reviewed", the age
rating questionnaire, every localization's copy and every in-app purchase and
subscription display name (through the same rules as lint_listing.py), the
Terms of Use (custom EULA or a link in the description), review contact and
notes, screenshots, custom product pages, price schedule, availability,
in-app purchases and subscriptions (state, review screenshot, territory
parity), open review submissions, and listing URLs.

Auth: an App Store Connect API key (Users and Access > Integrations).
  export ASC_KEY_ID=REPLACE_WITH_KEY_ID
  export ASC_ISSUER_ID=REPLACE_WITH_ISSUER_ID   # leave unset for an individual key
  export ASC_KEY_PATH=/path/to/AuthKey_REPLACE_WITH_KEY_ID.p8   # optional
If ASC_KEY_PATH is unset, AuthKey_<ASC_KEY_ID>.p8 is looked up in ./private_keys,
~/private_keys, ~/.private_keys and ~/.appstoreconnect/private_keys (the same
places Apple's command-line tools look).

ES256 signing: uses the `cryptography` package if it is importable, otherwise
shells out to `openssl dgst -sha256 -sign` (stock macOS LibreSSL works) and
converts the DER signature to the raw r||s form JWT needs. No pip install
required. The key is only ever passed to the signer; it is never printed.

Usage:
  python3 asc_preflight.py APP_ID [--version 1.2.0] [--no-urls] [--skip-iaps]
      [--json rows.json] [--dump-listing listing.json] [--download-shots DIR]

APP_ID is the numeric Apple ID of the app (App Store Connect > App Information).
Exit code: 0 no FAIL rows, 1 at least one FAIL, 2 setup error (no key, a key
that cannot be read, the API unreachable or answering with something that is
not JSON, an app ID the key cannot see).
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lint_listing  # noqa: E402  (shared rules, ships next to this file)

API = "https://api.appstoreconnect.apple.com"
RETRY_CODES = (429, 500, 502, 503, 504)
API_UA = "asc-preflight/1.0 (read-only)"
WEB_UA = "Mozilla/5.0 (compatible; asc-preflight/1.0; listing link check)"
EDITABLE = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED",
            "INVALID_BINARY", "READY_FOR_REVIEW", "WAITING_FOR_REVIEW", "IN_REVIEW"}
LIVE = {"READY_FOR_SALE", "READY_FOR_DISTRIBUTION", "PENDING_DEVELOPER_RELEASE",
        "PROCESSING_FOR_DISTRIBUTION", "REPLACED_WITH_NEW_VERSION", "REMOVED_FROM_SALE"}
APPROVED = {"READY_FOR_SALE", "READY_FOR_DISTRIBUTION", "PENDING_DEVELOPER_RELEASE",
            "PENDING_APPLE_RELEASE", "PROCESSING_FOR_DISTRIBUTION"}
# Age rating declaration attributes that may legitimately stay null.
AGE_OPTIONAL = {"kidsAgeBand", "ageRatingOverride", "ageRatingOverrideV2", "koreaAgeRatingOverride",
                "gracRatingClassificationNumber", "developerAgeRatingInfoUrl", "seventeenPlus",
                "gamblingAndContests", "socialMediaAgeRestricted"}
# Questions every app must answer, including the ones Apple added in 2025
# (answers were due by 2026-01-31; App Store Connect blocks updates without them).
AGE_REQUIRED = {"alcoholTobaccoOrDrugUseOrReferences", "contests", "gambling", "gamblingSimulated",
                "horrorOrFearThemes", "matureOrSuggestiveThemes", "medicalOrTreatmentInformation",
                "profanityOrCrudeHumor", "sexualContentGraphicAndNudity", "sexualContentOrNudity",
                "unrestrictedWebAccess", "violenceCartoonOrFantasy", "violenceRealistic",
                "violenceRealisticProlongedGraphicOrSadistic",
                "advertising", "ageAssurance", "gunsOrOtherWeapons", "healthOrWellnessTopics",
                "messagingAndChat", "parentalControls", "userGeneratedContent"}
MEDICAL_CATEGORIES = {"HEALTH_AND_FITNESS", "MEDICAL"}


class SetupError(Exception):
    pass


# ---------------------------------------------------------------- JWT (ES256)

def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def der_to_raw(der, size=32):
    """ECDSA DER signature (SEQUENCE{INTEGER r, INTEGER s}) -> r||s, each `size` bytes."""
    if len(der) < 8 or der[0] != 0x30:
        raise ValueError("not a DER ECDSA signature")
    i = 2
    if der[1] & 0x80:
        i = 2 + (der[1] & 0x7F)
    out = b""
    for _ in range(2):
        if der[i] != 0x02:
            raise ValueError("expected INTEGER in DER signature")
        n = der[i + 1]
        value = der[i + 2:i + 2 + n].lstrip(b"\x00")
        if len(value) > size:
            raise ValueError("integer too long for curve")
        out += value.rjust(size, b"\x00")
        i += 2 + n
    return out


def sign_es256(message, key_path, signer="auto"):
    if signer in ("auto", "cryptography"):
        try:
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        except ImportError:
            if signer == "cryptography":
                raise SetupError("--signer cryptography: the cryptography package is not installed")
        else:
            data = Path(key_path).read_bytes()
            try:
                key = serialization.load_pem_private_key(data, password=None)
            except (ValueError, TypeError) as e:
                raise SetupError("cannot read the .p8 key: " + str(e).splitlines()[0][:120])
            except Exception as e:  # cryptography.exceptions.UnsupportedAlgorithm and kin
                raise SetupError("cannot read the .p8 key: " + type(e).__name__)
            if not isinstance(key, ec.EllipticCurvePrivateKey):
                raise SetupError("the .p8 key is not an EC (P-256) private key")
            r, s = decode_dss_signature(key.sign(message, ec.ECDSA(hashes.SHA256())))
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")
    openssl = os.environ.get("OPENSSL", "openssl")
    try:
        p = subprocess.run([openssl, "dgst", "-sha256", "-sign", str(key_path)],
                           input=message, capture_output=True, timeout=30)
    except FileNotFoundError:
        raise SetupError("no signer: install the `cryptography` package or put `openssl` on PATH")
    if p.returncode != 0:
        raise SetupError("openssl could not sign with the key: " + p.stderr.decode(errors="replace").strip()[:200])
    return der_to_raw(p.stdout)


def find_key(key_id):
    explicit = os.environ.get("ASC_KEY_PATH")
    if explicit:
        if not Path(explicit).expanduser().is_file():
            raise SetupError("ASC_KEY_PATH does not point at a file")
        return Path(explicit).expanduser()
    name = f"AuthKey_{key_id}.p8"
    for d in (Path.cwd() / "private_keys", Path.home() / "private_keys",
              Path.home() / ".private_keys", Path.home() / ".appstoreconnect" / "private_keys"):
        if (d / name).is_file():
            return d / name
    raise SetupError(f"{name} not found; set ASC_KEY_PATH")


def make_token(key_id, issuer, key_path, signer="auto", lifetime=1140, now=None):
    """App Store Connect JWT. Apple rejects tokens that live longer than 20 minutes."""
    now = int(now if now is not None else time.time())
    header = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
    payload = {"iat": now, "exp": now + lifetime, "aud": "appstoreconnect-v1"}
    if issuer:
        payload["iss"] = issuer      # team key
    else:
        payload["sub"] = "user"      # individual key
    signing_input = (b64url(json.dumps(header, separators=(",", ":")).encode()) + "." +
                     b64url(json.dumps(payload, separators=(",", ":")).encode()))
    sig = sign_es256(signing_input.encode(), key_path, signer)
    return signing_input + "." + b64url(sig)


# ---------------------------------------------------------------- HTTP (GET only)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects with the Authorization header attached."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    """GET-only App Store Connect client. `fetch` can be replaced in tests."""

    def __init__(self, key_id=None, issuer=None, key_path=None, signer="auto", fetch=None):
        self.key_id, self.issuer, self.key_path, self.signer = key_id, issuer, key_path, signer
        self._token, self._minted = None, 0.0
        self.fetch = fetch or self._http_get
        self.calls = 0
        self._opener = urllib.request.build_opener(_NoRedirect)

    def token(self):
        if not self._token or time.time() - self._minted > 600:
            self._token = make_token(self.key_id, self.issuer, self.key_path, self.signer)
            self._minted = time.time()
        return self._token

    def _http_get(self, path):
        url = path if path.startswith("https://") else API + path
        if not url.startswith(API + "/"):
            raise ValueError("refusing to send the API token to another host")
        host = urllib.parse.urlsplit(API).netloc
        for attempt in range(3):
            req = urllib.request.Request(url, method="GET", headers={
                "Authorization": "Bearer " + self.token(), "User-Agent": API_UA, "Accept": "application/json"})
            try:
                with self._opener.open(req, timeout=60) as r:
                    status, raw = r.status, r.read()
            except urllib.error.HTTPError as e:   # before OSError: HTTPError is one
                raw = e.read()
                if e.code in RETRY_CODES and attempt < 2:
                    time.sleep(retry_delay((e.headers or {}).get("Retry-After"), attempt))
                    continue
                try:
                    return e.code, json.loads(raw)
                except ValueError:
                    return e.code, {"errors": [{"detail": raw.decode(errors="replace")[:200]}]}
            except (OSError, http.client.HTTPException) as e:   # DNS, refused, TLS, timeout, reset
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise SetupError(f"cannot reach {host}: {str(getattr(e, 'reason', e))[:120]}")
            if not raw:
                return status, {}
            try:
                return status, json.loads(raw)
            except ValueError:
                raise SetupError(f"{host} answered {status} with something that is not JSON "
                                 "(a captive portal or a proxy?)")
        return 599, {"errors": [{"detail": "retries exhausted"}]}

    def get(self, path, **params):
        if params:
            path += ("&" if "?" in path else "?") + urllib.parse.urlencode(params, safe=",")
        self.calls += 1
        return self.fetch(path)

    def get_all(self, path, **params):
        """Follow links.next. Returns (status, data list, included list)."""
        status, body = self.get(path, **params)
        if status != 200:
            return status, [], []
        data, included = list(body.get("data") or []), list(body.get("included") or [])
        nxt = (body.get("links") or {}).get("next")
        while nxt:
            status, body = self.get(nxt.replace(API, ""))
            if status != 200:
                break
            data += body.get("data") or []
            included += body.get("included") or []
            nxt = (body.get("links") or {}).get("next")
        return 200, data, included


def retry_delay(retry_after, attempt):
    """Seconds to wait. Retry-After may be a number or an HTTP date; cap at 60."""
    try:
        secs = int(retry_after)
    except (TypeError, ValueError):
        secs = 5 * (attempt + 1)
    return max(0, min(secs, 60))


def err(body):
    try:
        e = body["errors"][0]
        return (e.get("code") or "") + " " + (e.get("detail") or e.get("title") or "")
    except Exception:
        return str(body)[:160]


def state_of(attrs):
    return attrs.get("appVersionState") or attrs.get("appStoreState") or attrs.get("state") or ""


# ---------------------------------------------------------------- report

class Report:
    def __init__(self):
        self.rows = []

    def add(self, status, check, detail="", where="app"):
        self.rows.append({"status": status, "where": where, "check": check, "detail": detail})

    def failed(self):
        return any(r["status"] == "FAIL" for r in self.rows)


def url_check(url, must_mention=None, timeout=20):
    """Plain GET with no credentials. Returns (status, note)."""
    try:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": WEB_UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(400_000).decode("utf-8", errors="replace")
            if must_mention and must_mention.lower() not in body.lower():
                return "WARN", f"{r.status}, but the page never names \"{must_mention}\" (final URL {r.geturl()})"
            return "PASS", f"{r.status}"
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            return "WARN", f"{e.code}: the host blocked an automated check; open it in a browser"
        return "FAIL", f"HTTP {e.code}"
    except Exception as e:  # DNS, TLS, timeout
        return "FAIL", str(e)[:80]


# ---------------------------------------------------------------- the audit

def pick_version(versions, wanted):
    versions = sorted(versions, key=lambda v: v["attributes"].get("createdDate") or "", reverse=True)
    if wanted:
        for v in versions:
            if v["attributes"].get("versionString") == wanted:
                return v, False
        return None, False
    for v in versions:
        if state_of(v["attributes"]) in EDITABLE:
            return v, False
    return (versions[0], True) if versions else (None, False)


def latest_approved(versions):
    versions = sorted(versions, key=lambda v: v["attributes"].get("createdDate") or "", reverse=True)
    for v in versions:
        if state_of(v["attributes"]) in APPROVED:
            return v
    return None


def run(client, app_id, opts):
    rep = Report()
    st, app = client.get(f"/v1/apps/{app_id}")
    if st != 200:
        rep.add("FAIL", "app record", f"GET /v1/apps/{app_id} -> {st} {err(app)}")
        return rep, None
    a = app["data"]["attributes"]
    rep.add("INFO", "app", f"{a.get('name')} ({a.get('bundleId')})")
    crd = a.get("contentRightsDeclaration")
    rep.add("PASS" if crd else "FAIL", "content rights declaration",
            crd or "not set (App Information); the submit fails with a vague 'cannot be reviewed'")

    # Version
    st, versions, _ = client.get_all(f"/v1/apps/{app_id}/appStoreVersions", **{"filter[platform]": "IOS", "limit": "20"})
    v, live_only = pick_version(versions, opts.version)
    if not v:
        rep.add("FAIL", "target version", f"no iOS version {'matching ' + opts.version if opts.version else 'found'}")
        return rep, None
    va = v["attributes"]
    vid = v["id"]
    is_update = len(versions) > 1
    if live_only:
        rep.add("WARN", "target version", f"{va.get('versionString')} {state_of(va)}: no draft version, auditing the live one (finds latent issues for the next update)")
    else:
        rep.add("PASS", "target version", f"{va.get('versionString')} {state_of(va)}")

    # Build
    st, b = client.get(f"/v1/appStoreVersions/{vid}/build")
    build = (b or {}).get("data") if st == 200 else None
    if not build:
        rep.add("FAIL", "build attached", "no build attached to this version")
    else:
        ba = build["attributes"]
        ok = ba.get("processingState") == "VALID" and not ba.get("expired")
        detail = f"build {ba.get('version')} {ba.get('processingState')}" + (" EXPIRED" if ba.get("expired") else "")
        st2, pre = client.get(f"/v1/builds/{build['id']}/preReleaseVersion")
        if st2 == 200 and pre.get("data"):
            train = pre["data"]["attributes"].get("version")
            detail += f", train {train}"
            if train != va.get("versionString"):
                ok = False
                detail += f" != version {va.get('versionString')} (MARKETING_VERSION must match)"
        rep.add("PASS" if ok else "FAIL", "build attached + VALID", detail)

    # Version fields
    rep.add("PASS" if va.get("copyright") else "FAIL", "copyright", va.get("copyright") or "empty; submit fails with 'cannot be reviewed'")
    rep.add("PASS" if va.get("releaseType") else "FAIL", "release type", va.get("releaseType") or "not set")
    st, ph = client.get(f"/v1/appStoreVersions/{vid}/appStoreVersionPhasedRelease")
    phd = (ph or {}).get("data") if st == 200 else None
    rep.add("INFO", "phased release", phd["attributes"].get("phasedReleaseState") if phd else "off")

    # App info: categories, age rating, name/subtitle/privacy URL
    st, infos, inc = client.get_all(f"/v1/apps/{app_id}/appInfos", include="primaryCategory")
    info = None
    for i in infos:
        if state_of(i["attributes"]) not in LIVE:
            info = i
            break
    info = info or (infos[0] if infos else None)
    info_locs = {}
    category = None
    if not info:
        rep.add("FAIL", "app info", f"could not read appInfos ({st})")
    else:
        cat = ((info.get("relationships") or {}).get("primaryCategory") or {}).get("data")
        category = cat["id"] if cat else None
        rep.add("PASS" if cat else "FAIL", "primary category", category or "not set")
        age = info["attributes"].get("appStoreAgeRating")
        rep.add("PASS" if age else "FAIL", "age rating", age or "questionnaire not completed")
        check_age_rating(client, info["id"], rep)
        st, locs, _ = client.get_all(f"/v1/appInfos/{info['id']}/appInfoLocalizations")
        info_locs = {x["attributes"]["locale"]: x["attributes"] for x in locs}

    # Version localizations (reach them through the parent; the filtered
    # top-level collection returns 403)
    st, vlocs, _ = client.get_all(f"/v1/appStoreVersions/{vid}/appStoreVersionLocalizations")
    if st != 200 or not vlocs:
        rep.add("FAIL", "version localizations", f"none readable ({st})")

    # Review details
    st, rd = client.get(f"/v1/appStoreVersions/{vid}/appStoreReviewDetail")
    rda = (rd.get("data") or {}).get("attributes") if st == 200 and rd.get("data") else None
    notes = ""
    if not rda:
        rep.add("FAIL", "review contact", "App Review information never saved for this version")
    else:
        missing = [k for k in ("contactFirstName", "contactLastName", "contactPhone", "contactEmail") if not rda.get(k)]
        rep.add("FAIL" if missing else "PASS", "review contact", ("missing " + ", ".join(missing)) if missing else "name, phone and email set")
        if rda.get("demoAccountRequired"):
            ok = bool(rda.get("demoAccountName")) and bool(rda.get("demoAccountPassword"))
            rep.add("PASS" if ok else "FAIL", "demo account", "required and filled in" if ok else "required but user name or password is empty")
        notes = rda.get("notes") or ""

    # Subscriptions decide whether the description needs a Terms of Use link;
    # a custom EULA in App Store Connect satisfies 3.1.2 instead.
    st, groups, sub_inc = client.get_all(f"/v1/apps/{app_id}/subscriptionGroups", include="subscriptions", limit="50", **{"limit[subscriptions]": "50"})
    subs = [x for x in sub_inc if x.get("type") == "subscriptions"]
    custom_eula = False
    if subs:
        st, eula = client.get(f"/v1/apps/{app_id}/endUserLicenseAgreement")
        custom_eula = st == 200 and bool((eula or {}).get("data"))

    # Custom product pages
    pages_by_locale = {}
    st, cpps, cpp_inc = client.get_all(f"/v1/apps/{app_id}/appCustomProductPages", include="appCustomProductPageVersions", limit="50")
    cpp_versions = {x["id"]: x for x in cpp_inc if x.get("type") == "appCustomProductPageVersions"}
    for p in cpps:
        pname = p["attributes"].get("name")
        refs = ((p.get("relationships") or {}).get("appCustomProductPageVersions") or {}).get("data") or []
        states = [state_of(cpp_versions.get(r["id"], {}).get("attributes", {})) for r in refs]
        rep.add("INFO", "custom product page", f"{pname}: {states}", where=f"page[{pname}]")
        for r in refs:
            if state_of(cpp_versions.get(r["id"], {}).get("attributes", {})) != "PREPARE_FOR_SUBMISSION":
                continue
            st, plocs, _ = client.get_all(f"/v1/appCustomProductPageVersions/{r['id']}/appCustomProductPageLocalizations")
            for pl in plocs:
                pla = pl["attributes"]
                stk, kw = client.get(f"/v1/appCustomProductPageLocalizations/{pl['id']}/searchKeywords", limit="50")
                kws = [k.get("id") for k in (kw.get("data") or [])] if stk == 200 else []
                if stk != 200:
                    rep.add("WARN", "page keywords", f"could not read ({stk}); keywords can only be added after the first release", where=f"page[{pname}]")
                pages_by_locale.setdefault(pla.get("locale"), []).append(
                    {"name": pname, "promotionalText": pla.get("promotionalText") or "", "keywords": kws})

    # Page keywords are picked from the latest approved version's keywords,
    # which can differ from the draft's.
    live_keywords = None
    if any(pg["keywords"] for pages in pages_by_locale.values() for pg in pages):
        live = latest_approved(versions)
        if live and live["id"] == vid:
            live_keywords = {x["attributes"]["locale"]: x["attributes"].get("keywords") or "" for x in vlocs}
        elif live:
            stl, llocs, _ = client.get_all(f"/v1/appStoreVersions/{live['id']}/appStoreVersionLocalizations")
            if stl == 200:
                live_keywords = {x["attributes"]["locale"]: x["attributes"].get("keywords") or "" for x in llocs}

    # Build the listing in lint_listing's format.
    listing = {"app": {"isUpdate": is_update, "hasSubscriptions": bool(subs), "customEula": custom_eula}, "locales": {}}
    primary = a.get("primaryLocale") or (vlocs[0]["attributes"]["locale"] if vlocs else None)
    for vl in vlocs:
        la = vl["attributes"]
        loc = la["locale"]
        il = info_locs.get(loc, {})
        listing["locales"][loc] = {
            "name": il.get("name") or "", "subtitle": il.get("subtitle") or "",
            "keywords": la.get("keywords") or "", "promotionalText": la.get("promotionalText") or "",
            "description": la.get("description") or "", "whatsNew": la.get("whatsNew") or "",
            "reviewNotes": notes if loc == primary else None, "customPages": pages_by_locale.get(loc, []),
            "iaps": [],
            "_urls": {"privacy": il.get("privacyPolicyUrl"), "privacyChoices": il.get("privacyChoicesUrl"),
                      "support": la.get("supportUrl"), "marketing": la.get("marketingUrl")},
            "_id": vl["id"],
        }
        if live_keywords is not None:
            listing["locales"][loc]["liveKeywords"] = live_keywords.get(loc, "")
        if not is_update:
            listing["locales"][loc].pop("whatsNew")
        if loc != primary:
            listing["locales"][loc].pop("reviewNotes")

    # Price schedule and availability
    st, mp = client.get(f"/v1/appPriceSchedules/{app_id}/manualPrices", limit="1")
    has_price = st == 200 and bool(mp.get("data"))
    rep.add("PASS" if has_price else "FAIL", "price schedule",
            "set" if has_price else f"no manual price ({st}); submit fails with APP_PRICING_REQUIRED")
    app_terr = None
    st, av = client.get(f"/v1/apps/{app_id}/appAvailabilityV2")
    if st == 200 and av.get("data"):
        st, ta, tinc = client.get_all(f"/v2/appAvailabilities/{av['data']['id']}/territoryAvailabilities", include="territory", limit="200")
        app_terr = {((t.get("relationships") or {}).get("territory") or {}).get("data", {}).get("id")
                    for t in ta if t["attributes"].get("available")}
        app_terr.discard(None)
        rep.add("PASS" if app_terr else "FAIL", "availability", f"{len(app_terr)} territories")
    else:
        rep.add("FAIL", "availability", f"not set ({st})")

    # In-app purchases and subscriptions. Their stored display names and
    # descriptions show on the product page, so they go through the lint too.
    iap_locs = {}
    if not opts.skip_iaps:
        check_iaps(client, app_id, rep, app_terr, iap_locs)
        check_subscriptions(client, subs, rep, app_terr, iap_locs)
    extra_iap_locs = {}
    for loc, items in iap_locs.items():
        if loc in listing["locales"]:
            listing["locales"][loc]["iaps"] = items
        else:
            extra_iap_locs[loc] = items

    # The shared lint rules, on what is stored.
    lint_opts = lint_listing.Options(forbid=opts.forbid, allow=opts.allow, typography=opts.typography)
    lint_rows = lint_listing.lint(listing, lint_opts)
    for loc, items in extra_iap_locs.items():
        lint_listing.iap_rows(lint_rows, loc, items, lint_opts)
    for r in lint_rows:
        if r["status"] != "PASS" or r["check"] in ("length", lint_listing.EULA_CHECK, lint_listing.TERMS_CHECK):
            rep.rows.append(r)
    for loc in listing["locales"]:
        if loc not in info_locs:
            rep.add("FAIL", "app info localization", "version has this locale but App Information does not (no name)", where=loc)

    # Screenshots, per localization
    for loc, c in listing["locales"].items():
        check_screenshots(client, rep, loc, c["_id"], opts)

    # Review submissions
    st, subms, _ = client.get_all("/v1/reviewSubmissions", **{"filter[app]": app_id, "limit": "20"})
    open_states = [state_of(s["attributes"]) for s in subms if state_of(s["attributes"]) not in ("COMPLETE", "CANCELING", "COMPLETING")]
    if "UNRESOLVED_ISSUES" in open_states:
        rep.add("WARN", "review submissions", "a rejected submission is still open: fix, then Update Review and Resubmit on it. Do not create a new version or submission (references/resubmission.md)")
    elif any(s in ("WAITING_FOR_REVIEW", "IN_REVIEW") for s in open_states):
        rep.add("WARN", "review submissions", f"already in review: {open_states}")
    elif "READY_FOR_REVIEW" in open_states:
        rep.add("INFO", "review submissions", "a draft submission exists; add items to it instead of creating another")
    else:
        rep.add("PASS", "review submissions", "none open")

    # URLs (plain GETs, no credentials). Privacy and support pages must name
    # the app; marketing and description links only have to load.
    if not opts.no_urls:
        seen = set()
        for loc, c in listing["locales"].items():
            name = c.get("name")
            urls = [(k, u) for k, u in c["_urls"].items() if u]
            for i, u in enumerate(re.findall(r"https?://[^\s)\]>\"']+", c.get("description") or "")):
                urls.append((f"description link {i + 1}", u.rstrip(".,;")))
            for kind, u in urls:
                if u in seen:
                    continue
                seen.add(u)
                must = name.split(":")[0].strip() if kind in ("privacy", "support") and name else None
                status, note = url_check(u, must)
                rep.add(status, f"{kind} URL", f"{u} -> {note}", where=loc)
        if not any(c["_urls"].get("privacy") for c in listing["locales"].values()):
            rep.add("FAIL", "privacy URL", "no privacy policy URL in App Information")

    # Things the API cannot see
    if category in MEDICAL_CATEGORIES:
        declarations = ("regulated medical device declaration",
                        "App Information > App Store Regulations & Permits > Declare Regulated Medical Device must be "
                        f"answered for a {category} app (EEA, UK, US); web only, and unanswered it blocks Add for Review")
    else:
        declarations = ("web-only declarations",
                        "answer any declaration App Store Connect shows on App Information; unanswered ones block Add for Review")
    for check, detail in [
        ("App Privacy published", "App Privacy page must read Published, with answers that match the binary and privacy manifest (no API)"),
        declarations,
        ("agreements", "Business > Agreements: no pending agreement; Paid Apps active if the app sells anything"),
        ("iPad walkthrough", "walk onboarding, core flow, paywall and Settings links on an iPad simulator; reviewers often use iPads"),
    ]:
        rep.add("MANUAL", check, detail)
    return rep, listing


def check_age_rating(client, info_id, rep):
    st, body = client.get(f"/v1/appInfos/{info_id}/ageRatingDeclaration")
    data = (body or {}).get("data") if st == 200 else None
    if not data:
        rep.add("WARN", "age rating questionnaire", f"could not read the age rating declaration ({st}); check App Information > Age Rating")
        return
    attrs = data.get("attributes") or {}
    if not AGE_REQUIRED & set(attrs):
        rep.add("WARN", "age rating questionnaire", "unexpected response shape; check App Information > Age Rating by hand")
        return
    # A key that is present and null was never answered. A key that is absent
    # is not judged: it may have been renamed or retired.
    unanswered = sorted(k for k in AGE_REQUIRED if k in attrs and attrs[k] is None)
    newer = sorted(k for k, v in attrs.items() if v is None and k not in AGE_REQUIRED and k not in AGE_OPTIONAL)
    if unanswered:
        rep.add("FAIL", "age rating questionnaire",
                "incomplete, unanswered: " + ", ".join(unanswered) + ". Apple's 2025 questions were due by "
                "2026-01-31, and App Store Connect blocks updates until they are answered")
    elif newer:
        rep.add("WARN", "age rating questionnaire",
                "unanswered: " + ", ".join(newer) + " (newer or conditional questions; check App Information > Age Rating)")
    else:
        rep.add("PASS", "age rating questionnaire", "every question answered")


def check_screenshots(client, rep, loc, loc_id, opts):
    st, sets, shot_inc = client.get_all(f"/v1/appStoreVersionLocalizations/{loc_id}/appScreenshotSets",
                                        include="appScreenshots", limit="50", **{"limit[appScreenshots]": "50"})
    shots = {x["id"]: x for x in shot_inc if x.get("type") == "appScreenshots"}
    summary, bad, types = [], [], set()
    for s in sets:
        typ = s["attributes"]["screenshotDisplayType"]
        refs = ((s.get("relationships") or {}).get("appScreenshots") or {}).get("data") or []
        frames = [shots.get(r["id"], {}).get("attributes", {}) for r in refs]
        if not frames:
            continue
        types.add(typ)
        summary.append(f"{typ} x{len(frames)}")
        for pos, f in enumerate(frames, 1):
            state = ((f.get("assetDeliveryState") or {}).get("state"))
            if state != "COMPLETE":
                bad.append(f"{typ}#{pos} {state}")
            if opts.download_shots:
                download_shot(f, Path(opts.download_shots) / loc / typ, pos)
    if not types:
        # appScreenshotSets is deprecated in favor of App Asset Library
        # placements. Media managed there may not show up in the old sets.
        stp, places, _ = client.get_all(f"/v1/appStoreVersionLocalizations/{loc_id}/placements",
                                        **{"filter[placementType]": "APP_SCREENSHOT", "limit": "200"})
        if stp == 200 and places:
            counts = {}
            for pl in places:
                k = (pl.get("attributes") or {}).get("state") or "unknown"
                counts[k] = counts.get(k, 0) + 1
            states = ", ".join(f"{k} x{n}" for k, n in sorted(counts.items()))
            rep.add("FAIL" if counts.get("FAILED") else "WARN", "screenshots",
                    f"{len(places)} App Asset Library placement(s) ({states}): screenshots are managed as placements, "
                    "which this script cannot size-check or download; verify in App Store Connect", where=loc)
        else:
            rep.add("FAIL", "screenshots", "no screenshots uploaded", where=loc)
        return
    rep.add("FAIL" if bad else "PASS", "screenshots", ", ".join(summary) + (("; not COMPLETE: " + ", ".join(bad)) if bad else ""), where=loc)
    if not any(t.startswith("APP_IPHONE") for t in types):
        rep.add("FAIL", "iPhone screenshots", "no iPhone set", where=loc)
    if not any(t.startswith("APP_IPAD") for t in types):
        rep.add("WARN", "iPad screenshots", "no iPad set: required if the build supports iPad (check UIDeviceFamily with inspect_app.sh)", where=loc)


def collect_localizations(client, path, label, rep, iap_locs):
    """Add each stored display name and description to iap_locs[locale]."""
    st, locs, _ = client.get_all(path, limit="50")
    if st != 200:
        rep.add("WARN", "purchase localizations", f"could not read ({st}); display names not linted", where=label)
        return
    for x in locs:
        xa = x.get("attributes") or {}
        if xa.get("locale"):
            iap_locs.setdefault(xa["locale"], []).append(
                {"name": xa.get("name") or "", "description": xa.get("description") or ""})


def check_iaps(client, app_id, rep, app_terr, iap_locs=None):
    st, iaps, _ = client.get_all(f"/v1/apps/{app_id}/inAppPurchasesV2", limit="200")
    if st != 200:
        rep.add("WARN", "in-app purchases", f"could not list ({st})")
        return
    for p in iaps:
        pa = p["attributes"]
        label = pa.get("productId") or pa.get("name")
        state = pa.get("state")
        if state in ("DEVELOPER_REMOVED_FROM_SALE", "REMOVED_FROM_SALE"):
            continue
        if iap_locs is not None:
            collect_localizations(client, f"/v2/inAppPurchases/{p['id']}/inAppPurchaseLocalizations",
                                  f"iap[{label}]", rep, iap_locs)
        status = "PASS"
        notes = [state]
        if state == "MISSING_METADATA":
            status, notes = "FAIL", [state + " (usually the review screenshot, a localization or a price is missing)"]
        elif state in ("REJECTED", "DEVELOPER_ACTION_NEEDED"):
            status = "FAIL"
        if state not in ("APPROVED",):
            stv, shot = client.get(f"/v2/inAppPurchases/{p['id']}/appStoreReviewScreenshot")
            if not (stv == 200 and shot.get("data")):
                status = "FAIL"
                notes.append("no review screenshot")
        if app_terr:
            sta, av = client.get(f"/v2/inAppPurchases/{p['id']}/inAppPurchaseAvailability")
            if sta == 200 and av.get("data"):
                _, terr, _ = client.get_all(f"/v1/inAppPurchaseAvailabilities/{av['data']['id']}/availableTerritories", limit="200")
                missing = app_terr - {t["id"] for t in terr}
                if missing:
                    status = "FAIL"
                    notes.append(f"not sold in {len(missing)} of the app's territories (2.1(b) 'purchase did not go through')")
                else:
                    notes.append("territories match the app")
            else:
                status = "FAIL"
                notes.append("availability not set")
        rep.add(status, "in-app purchase", ", ".join(notes), where=f"iap[{label}]")


def check_subscriptions(client, subs, rep, app_terr, iap_locs=None):
    for s in subs:
        sa = s["attributes"]
        label = sa.get("productId") or sa.get("name")
        state = sa.get("state")
        if iap_locs is not None and state not in ("DEVELOPER_REMOVED_FROM_SALE", "REMOVED_FROM_SALE"):
            collect_localizations(client, f"/v1/subscriptions/{s['id']}/subscriptionLocalizations",
                                  f"sub[{label}]", rep, iap_locs)
        status, notes = "PASS", [f"{state}, {sa.get('subscriptionPeriod')}"]
        if state == "MISSING_METADATA":
            status = "FAIL"
            notes.append("usually the review screenshot, a localization or a price is missing")
        elif state in ("REJECTED", "DEVELOPER_ACTION_NEEDED"):
            status = "FAIL"
        if state != "APPROVED":
            stv, shot = client.get(f"/v1/subscriptions/{s['id']}/appStoreReviewScreenshot")
            if not (stv == 200 and shot.get("data")):
                status = "FAIL"
                notes.append("no review screenshot")
        sub_terr = None
        sta, av = client.get(f"/v1/subscriptions/{s['id']}/subscriptionAvailability")
        if sta == 200 and av.get("data"):
            _, terr, _ = client.get_all(f"/v1/subscriptionAvailabilities/{av['data']['id']}/availableTerritories", limit="200")
            sub_terr = {t["id"] for t in terr}
            if app_terr and app_terr - sub_terr:
                status = "FAIL"
                notes.append(f"not sold in {len(app_terr - sub_terr)} of the app's territories (2.1(b))")
        else:
            status = "FAIL"
            notes.append("availability not set (it defaults to zero countries)")
        sto, offers, _ = client.get_all(f"/v1/subscriptions/{s['id']}/introductoryOffers", include="territory", limit="200")
        trial_terr = {((o.get("relationships") or {}).get("territory") or {}).get("data", {}).get("id")
                      for o in offers if o["attributes"].get("offerMode") == "FREE_TRIAL"}
        trial_terr.discard(None)
        if trial_terr and sub_terr and sub_terr - trial_terr:
            notes.append(f"free trial in {len(trial_terr)} of {len(sub_terr)} territories")
            rep.add("WARN", "trial coverage", "the trial is not offered everywhere the subscription is sold; do not promise it unconditionally in the listing or notes", where=f"sub[{label}]")
        rep.add(status, "subscription", ", ".join(notes), where=f"sub[{label}]")


def download_shot(attrs, folder, pos):
    """Full-size PNG through imageAsset.templateUrl. Plain GET, no credentials."""
    ia = attrs.get("imageAsset") or {}
    if not (ia.get("templateUrl") and ia.get("width")):
        return
    url = ia["templateUrl"].replace("{w}", str(ia["width"])).replace("{h}", str(ia["height"])).replace("{f}", "png")
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", Path(attrs.get("fileName") or "frame").stem)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": WEB_UA})
        with urllib.request.urlopen(req, timeout=60) as r, open(folder / f"{pos:02d}-{stem}.png", "wb") as out:
            out.write(r.read())
    except Exception as e:
        print(f"  download failed for {folder.name}#{pos}: {str(e)[:80]}", file=sys.stderr)


def main(argv=None):
    p = argparse.ArgumentParser(description="Read-only App Store Connect preflight (GET requests only).")
    p.add_argument("app_id", help="numeric Apple ID of the app")
    p.add_argument("--version", help="version string to audit (default: the editable version, else the live one)")
    p.add_argument("--no-urls", action="store_true", help="skip HTTP checks of privacy/support/marketing/description links")
    p.add_argument("--skip-iaps", action="store_true", help="skip in-app purchase and subscription checks")
    p.add_argument("--typography", action="store_true", help="also FAIL on em/en dashes, ellipses, curly quotes in copy")
    p.add_argument("--forbid", action="append", default=[], help="term that must not appear in any field; repeatable")
    p.add_argument("--allow", action="append", default=[], help="regex exempted from price-word checks; repeatable")
    p.add_argument("--signer", choices=["auto", "cryptography", "openssl"], default="auto")
    p.add_argument("--json", help="write rows as JSON")
    p.add_argument("--dump-listing", help="write the stored copy in lint_listing.py's format")
    p.add_argument("--download-shots", help="download every uploaded screenshot (full-size PNG) into this folder for OCR")
    a = p.parse_args(argv)

    key_id = os.environ.get("ASC_KEY_ID")
    issuer = os.environ.get("ASC_ISSUER_ID")
    try:
        if not key_id:
            raise SetupError("set ASC_KEY_ID (and ASC_ISSUER_ID for a team key)")
        client = Client(key_id, issuer, find_key(key_id), a.signer)
        client.token()
        rep, listing = run(client, a.app_id, a)
    except (SetupError, OSError) as e:
        print("setup error: " + str(e), file=sys.stderr)
        return 2
    lint_listing.print_table(rep.rows, title=f"App Store Connect preflight for {a.app_id} ({client.calls} GET requests)")
    try:
        if a.json:
            Path(a.json).write_text(json.dumps(rep.rows, indent=2, ensure_ascii=False), encoding="utf-8")
        if a.dump_listing and listing:
            clean = {"app": listing["app"], "locales": {k: {f: v for f, v in c.items() if not f.startswith("_")}
                                                        for k, c in listing["locales"].items()}}
            Path(a.dump_listing).write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        print("error: " + str(e), file=sys.stderr)
        return 2
    if any(r["status"] == "FAIL" and r["check"] == "app record" for r in rep.rows):
        return 2
    return 1 if rep.failed() else 0


if __name__ == "__main__":
    sys.exit(main())
