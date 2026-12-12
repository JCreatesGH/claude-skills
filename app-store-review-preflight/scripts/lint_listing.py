#!/usr/bin/env python3
"""Offline linter for App Store listing copy. Stdlib only, Python 3.9+.

Checks a listing file (see examples/listing.example.json) for:
  - App Store Connect field limits (keywords counted in UTF-8 BYTES)
  - price words where Apple reads them as price references (guideline 2.3.7):
    name, subtitle, keywords, promotional text, What's New, screenshot
    captions, custom product page promo text, in-app purchase names
  - a Terms of Use (EULA) link in the description, unless a custom EULA is
    set in App Store Connect (`"app": {"customEula": true}`; guideline 3.1.2,
    apps with subscriptions), plus recommended terms wording for English
    locales (WARN only)
  - keyword hygiene: duplicates, spaces after commas, words already in the
    name or subtitle
  - custom product page keywords that are not in the keyword field (the
    latest approved version's when a locale carries `liveKeywords`, as the
    listing asc_preflight.py --dump-listing writes does)
  - placeholders, other-platform mentions, unprovable superlatives
  - optional: typography bans, forbidden terms (private names, competitor
    names), caption word caps, overlap with sibling apps (4.3(a) review aid)

Prints a PASS/WARN/FAIL table. Exit code 0 no FAIL, 1 at least one FAIL,
2 bad input (missing or invalid JSON file, bad --allow regex).

  python3 lint_listing.py listing.json
  python3 lint_listing.py listing.json --typography --max-caption-words 6 \\
      --forbid "Example Person" --sibling ../other-app/listing.json

asc_preflight.py imports this module and runs the same rules on what is
actually stored in App Store Connect.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

# field -> (limit, unit). Keywords are measured in UTF-8 bytes: a keyword
# field that fits in characters can still be refused once accents or CJK
# text push it past 100 bytes.
LIMITS = {
    "name": (30, "chars"),
    "subtitle": (30, "chars"),
    "keywords": (100, "bytes"),
    "promotionalText": (170, "chars"),
    "description": (4000, "chars"),
    "whatsNew": (4000, "chars"),
    "reviewNotes": (4000, "chars"),
}
IAP_LIMITS = {"name": 30, "description": 45}
PAGE_PROMO_LIMIT = 170

# Fields where a price reference draws a 2.3.7 rejection. The description is
# the one field where price information belongs (Apple's own rejection text
# says so), so it only gets an INFO row.
PRICE_FIELDS = ("name", "subtitle", "keywords", "promotionalText", "whatsNew")
SUBMITTED_FIELDS = ("name", "subtitle", "keywords", "promotionalText", "description", "whatsNew")

PRICE_FAIL = [
    # "free" on its own. Not inside hyphenated compounds ("distraction-free",
    # "free-form") or the phrasal verb "free up": those are WARN rows below.
    (r"(?<![\w-])free(?![\w-])(?!\s+up\b)", "free"),
    (r"\b(?:cost|charge|fee|payment|subscription)-free\b", "free"),
    (r"\bfree-(?:to-(?:play|use|download)|of-charge|trial)\b", "free"),
    (r"\bfreemium\b", "freemium"),
    (r"\bno[\s-]cost\b", "no cost"),
    (r"\bdiscount(?:s|ed)?\b", "discount"),
    (r"\bcheap(?:er|est)?\b", "cheap"),
    (r"\bbargain\b", "bargain"),
    (r"[$\u20ac\u00a3\u00a5]\s?\d+(?:[.,]\d+)?", "currency amount"),
    (r"\b\d+\s?%\s?off\b", "% off"),
    (r"\bno\s(?:subscriptions?|iaps?|in-app\spurchases?)\b", "no subscription / no IAP"),
    (r"\b(?:gratis|gratuit|gratuite|gratuits|gratuites|gratuito|gratuita|kostenlos|gr\u00e1tis)\b", "free (localized)"),
]
# Ambiguous: a function word in some apps ("price a job", "deal the cards",
# "garage sale log"). A function word passed review; a claim about the app's
# own price did not. Needs a human call, so WARN, and --allow once decided.
PRICE_AMBIGUOUS = [
    (r"\b(?!(?:cost|charge|fee|payment|subscription)-free\b)\w+-free\b"
     r"|\bfree-(?!(?:to-(?:play|use|download)|of-charge|trial)\b)\w+"
     r"|\bfree\s+up\b", "-free compound"),
    (r"\bpric(?:e|es|ed|ing)\b", "price"),
    (r"\bsales?\b", "sale"),
    (r"\bdeals?\b", "deal"),
]
# Price-adjacent wording that passed review once and was later called out.
PRICE_RISKY = [
    (r"\bunlimited\b", "unlimited"),
    (r"\bforever\b", "forever"),
    (r"\bnothing(?:\s+is)?\s+locked\b", "nothing locked"),
    (r"\bnever\s+capped\b", "never capped"),
    (r"\btrials?\b", "trial"),
]
PLACEHOLDER = re.compile(r"REPLACE_WITH|lorem ipsum|\bTODO\b|\bTBD\b|\bFIXME\b|\[insert|\bXXX\b", re.I)
OTHER_PLATFORMS = re.compile(r"\b(android|google play|play store|windows phone)\b", re.I)
SUPERLATIVES = re.compile(r"(\bbest\b|#1\b|\bnumber one\b|\btop[- ]rated\b|\bworld'?s first\b|\bthe only app\b)", re.I)
TYPOGRAPHY = {"\u2014": "em dash", "\u2013": "en dash", "\u2026": "ellipsis character",
              "\u201c": "curly quote", "\u201d": "curly quote"}
EULA_URL = "apple.com/legal/internet-services/itunes/dev/stdeula"
URL_RE = re.compile(r"https?://[^\s)\]>\"']+", re.I)
# A link counts as the Terms of Use when its URL, or the text just before it,
# names the terms. Covers the common App Store languages; anything else in a
# non-English locale gets a WARN rather than a false FAIL.
EULA_URL_HINT = re.compile(r"eula|terms|\btos\b|legal|agb|nutzungsbedingungen|conditions|condiciones|terminos"
                           r"|termini|termos|voorwaarden|villkor|vilkar|kiyaku", re.I)
EULA_PHRASE = re.compile(r"terms of (?:use|service)|\beula\b|license agreement|licence agreement|nutzungsbedingungen"
                         r"|\bagb\b|lizenzvereinbarung|conditions (?:d.utilisation|g\u00e9n\u00e9rales)|contrat de licence"
                         r"|t\u00e9rminos (?:de uso|y condiciones)|condiciones de uso|termini (?:di utilizzo|d.uso)"
                         r"|termos (?:de uso|e condi\u00e7\u00f5es)|gebruiksvoorwaarden|anv\u00e4ndarvillkor"
                         r"|\u5229\u7528\u898f\u7d04|\u4f7f\u7528\u6761\u6b3e|\u670d\u52a1\u6761\u6b3e|\uc774\uc6a9\uc57d\uad00", re.I)
STOPWORDS = {"the", "and", "for", "with", "your", "you", "app", "a", "an", "of", "to", "in", "on", "by", "my"}


class Options:
    """Defaults for lint(). argparse fills the same attribute names."""

    def __init__(self, **kw):
        self.typography = False
        self.max_caption_words = 0
        self.forbid = []
        self.allow = []
        self.siblings = []          # list of (label, listing dict)
        self.max_shared_keywords = 3
        self.max_shared_phrases = 0.10
        for k, v in kw.items():
            setattr(self, k, v)


def row(rows, status, where, check, detail=""):
    rows.append({"status": status, "where": where, "check": check, "detail": detail})


def strip_allowed(text, allow):
    for pattern in allow:
        text = re.sub(pattern, " ", text, flags=re.I)
    return text


def scan(text, rules, allow):
    text = strip_allowed(text or "", allow)
    hits = []
    for pattern, label in rules:
        for m in re.finditer(pattern, text, re.I):
            hits.append((label, m.group(0)))
    return hits


def measure(field, value):
    limit, unit = LIMITS[field]
    n = len(value.encode("utf-8")) if unit == "bytes" else len(value)
    return n, limit, unit


def words(text):
    return [w for w in re.split(r"[^\w']+", (text or "").lower()) if w]


def keyword_list(s):
    return [k.strip() for k in (s or "").split(",")]


def price_rows(rows, where, text, opts):
    for label, found in scan(text, PRICE_FAIL, opts.allow):
        row(rows, "FAIL", where, "price word (2.3.7)", f'"{found}" reads as a price reference here; move price talk to the description')
    for label, found in scan(text, PRICE_AMBIGUOUS, opts.allow):
        row(rows, "WARN", where, "price word? (2.3.7)", f'"{found}": fine as a function word of your app, a rejection if it is about the app\'s price. Decide, then --allow it')
    for label, found in scan(text, PRICE_RISKY, opts.allow):
        row(rows, "WARN", where, "price-adjacent wording", f'"{found}" passed review once elsewhere and was later flagged; reword if it describes what the app costs or unlocks')


def common_rows(rows, where, text, opts, submitted=True):
    if not text:
        return
    if PLACEHOLDER.search(text):
        row(rows, "FAIL", where, "placeholder text", f'"{PLACEHOLDER.search(text).group(0)}"')
    for term in opts.forbid:
        if re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I):
            row(rows, "FAIL", where, "forbidden term", f'"{term}"')
    if opts.typography:
        for ch, label in TYPOGRAPHY.items():
            if ch in text:
                row(rows, "FAIL", where, "typography", f"contains {label} (house style ban, --typography)")
    if submitted:
        m = OTHER_PLATFORMS.search(text)
        if m:
            row(rows, "WARN", where, "other platform (2.3.10)", f'"{m.group(0)}": metadata should not mention other mobile platforms')


def superlative_rows(rows, where, text, opts):
    m = SUPERLATIVES.search(strip_allowed(text or "", opts.allow))
    if m:
        row(rows, "WARN", where, "unprovable claim", f'"{m.group(0)}": keep only if you can prove it, or reword')


EULA_CHECK = "Terms of Use (EULA) link (3.1.2)"
TERMS_CHECK = "subscription terms (recommended)"


def is_english(loc):
    return (loc or "").lower().startswith("en")


def has_eula_link(desc):
    d = desc or ""
    if EULA_URL in d.lower():
        return True
    for m in URL_RE.finditer(d):
        if EULA_URL_HINT.search(m.group(0)):
            return True
        # The label is the text before the link on its line, or the line above
        # when the link stands alone ("Terms of Use:\nhttps://...").
        line_start = d.rfind("\n", 0, m.start()) + 1
        label = d[line_start:m.start()]
        if not label.strip() and line_start > 0:
            label = d[d.rfind("\n", 0, line_start - 1) + 1:line_start]
        if EULA_PHRASE.search(label[-100:]):
            return True
    return False


def terms_rows(rows, loc, desc, app):
    """3.1.2 asks the metadata for a functional Terms of Use (EULA) link: in the
    description, or a custom EULA set in App Store Connect. The privacy policy
    URL belongs in the Privacy Policy field (asc_preflight.py checks it), and
    title, length and price belong in the paywall, so those are not FAILs here."""
    where = f"{loc}.description"
    d = desc or ""
    if app.get("customEula"):
        row(rows, "PASS", where, EULA_CHECK, "custom EULA set in App Store Connect")
    elif has_eula_link(d):
        row(rows, "PASS", where, EULA_CHECK, "link found in the description")
    elif is_english(loc) or not URL_RE.search(d):
        row(rows, "FAIL", where, EULA_CHECK,
            "no Terms of Use link in the description and no custom EULA in App Store Connect: link Apple's "
            "standard EULA (https://www.apple.com/legal/internet-services/itunes/dev/stdeula/) or your own terms")
    else:
        row(rows, "WARN", where, EULA_CHECK,
            "could not recognize a Terms of Use link in this language: confirm one of the links is the EULA")
    if not is_english(loc):
        return  # the wording checks below are English-only
    low = d.lower()
    parts = {
        "auto-renew statement": bool(re.search(r"auto-?renew|renews automatically|automatically renews", low)),
        "cancel 24 hours before renewal": "24 hours" in low or "24-hour" in low,
        "manage or cancel in Settings": "settings" in low,
        "price": bool(re.search(r"[$\u20ac\u00a3\u00a5]\s?\d|\d+[.,]\d\d", d)),
        "period (week/month/year)": bool(re.search(r"\b(week|month|year|annual|weekly|monthly|yearly)", low)),
    }
    missing = [k for k, ok in parts.items() if not ok]
    if missing:
        row(rows, "WARN", where, TERMS_CHECK,
            "missing: " + ", ".join(missing) + ". Not required in the description (the paywall must show title, "
            "length and price), but it answers buyers' questions")
    else:
        row(rows, "PASS", where, TERMS_CHECK, "all parts present")


def lint_locale(rows, loc, c, app, opts):
    is_update = bool(app.get("isUpdate"))
    # Limits and required fields.
    for field in LIMITS:
        value = c.get(field)
        where = f"{loc}.{field}"
        if field == "reviewNotes" and field not in c:
            continue  # notes are per version; only the primary locale carries them
        if value is None or value == "":
            if field in ("name", "description", "keywords"):
                row(rows, "FAIL", where, "required", "empty")
            elif field == "whatsNew" and is_update:
                row(rows, "FAIL", where, "required", "What's New is required for an update")
            elif field == "reviewNotes":
                row(rows, "WARN", where, "review notes", "empty: say what the app is, that there is no login, and the tap path to every feature and purchase")
            continue
        n, limit, unit = measure(field, value)
        row(rows, "PASS" if n <= limit else "FAIL", where, "length", f"{n}/{limit} {unit}")
        if field == "whatsNew" and app.get("isUpdate") is False:
            row(rows, "INFO", where, "What's New", "not shown for a first release")

    for field in SUBMITTED_FIELDS:
        common_rows(rows, f"{loc}.{field}", c.get(field), opts)
    common_rows(rows, f"{loc}.reviewNotes", c.get("reviewNotes"), opts, submitted=False)
    for field in PRICE_FIELDS:
        price_rows(rows, f"{loc}.{field}", c.get(field), opts)
    for field in ("name", "subtitle", "promotionalText", "description"):
        superlative_rows(rows, f"{loc}.{field}", c.get(field), opts)

    desc = c.get("description") or ""
    found = sorted({f for _, f in scan(desc, PRICE_FAIL + PRICE_AMBIGUOUS, opts.allow)})
    if found:
        row(rows, "INFO", f"{loc}.description", "price words", "allowed in the description only: " + ", ".join(found))
    if app.get("hasSubscriptions"):
        terms_rows(rows, loc, desc, app)

    # Keyword hygiene.
    kw_raw = c.get("keywords") or ""
    kws = keyword_list(kw_raw)
    if kw_raw:
        if ", " in kw_raw or " ," in kw_raw:
            row(rows, "WARN", f"{loc}.keywords", "spaces after commas", "wasted bytes; use word,word")
        if any(k == "" for k in kws):
            row(rows, "WARN", f"{loc}.keywords", "empty keyword", "double or trailing comma")
        seen, dups = set(), []
        for k in kws:
            if k and k.lower() in seen:
                dups.append(k)
            seen.add(k.lower())
        if dups:
            row(rows, "WARN", f"{loc}.keywords", "duplicate keywords", ", ".join(dups))
        visible = set(words(c.get("name")) + words(c.get("subtitle")))
        repeats = []
        for k in kws:
            for w in words(k):
                if w in visible or (w.endswith("s") and w[:-1] in visible) or (w + "s") in visible:
                    repeats.append(w)
        if repeats:
            row(rows, "WARN", f"{loc}.keywords", "repeats name/subtitle", "already indexed, spend the bytes elsewhere: " + ", ".join(sorted(set(repeats))))

    # Captions are metadata: reviewers read the text inside screenshots.
    for i, cap in enumerate(c.get("captions") or [], 1):
        where = f"{loc}.captions[{i}]"
        common_rows(rows, where, cap, opts)
        price_rows(rows, where, cap, opts)
        superlative_rows(rows, where, cap, opts)
        if opts.max_caption_words and len(words(cap)) > opts.max_caption_words:
            row(rows, "WARN", where, "caption length", f"{len(words(cap))} words > {opts.max_caption_words}")

    # Custom product pages. Apple offers page keywords from the latest approved
    # version's keyword field, so compare against that when it is known.
    if c.get("liveKeywords") is not None:
        kwset = {k.lower() for k in keyword_list(c.get("liveKeywords")) if k}
        kw_source = "the latest approved version's keyword field"
    else:
        kwset = {k.lower() for k in kws if k}
        kw_source = "the main keyword field"
    for page in c.get("customPages") or []:
        where = f"{loc}.page[{page.get('name', '?')}]"
        promo = page.get("promotionalText") or ""
        row(rows, "PASS" if len(promo) <= PAGE_PROMO_LIMIT else "FAIL", where, "promo length", f"{len(promo)}/{PAGE_PROMO_LIMIT} chars")
        common_rows(rows, where, promo, opts)
        price_rows(rows, where, promo, opts)
        extra = [k for k in page.get("keywords") or [] if k.lower() not in kwset]
        if extra:
            row(rows, "FAIL", where, "page keywords", f"not in {kw_source}: " + ", ".join(extra))

    iap_rows(rows, loc, c.get("iaps") or [], opts)

    # Review notes.
    notes = c.get("reviewNotes") or ""
    if notes:
        if re.search(r"\b(sample|demo)\b", notes, re.I):
            row(rows, "MANUAL", f"{loc}.reviewNotes", "sample-data path", "the notes mention sample/demo data: walk that exact path on a fresh install of the release build")
        if app.get("kidsCategory"):
            need = {"analytics": r"analytic", "advertising": r"advertis|\bads\b", "data shared with third parties": r"third[- ]part", "other data collected": r"collect"}
            missing = [k for k, p in need.items() if not re.search(p, notes, re.I)]
            if missing:
                row(rows, "WARN", f"{loc}.reviewNotes", "Kids Category (1.3)", "answer up front: " + ", ".join(missing))


def iap_rows(rows, loc, iaps, opts):
    """In-app purchase display names and descriptions (shown on the product page)."""
    for iap in iaps:
        where = f"{loc}.iap[{iap.get('name', '?')}]"
        for f, limit in IAP_LIMITS.items():
            v = iap.get(f) or ""
            if len(v) > limit:
                row(rows, "FAIL", where, f"{f} length", f"{len(v)}/{limit} chars")
            common_rows(rows, where, v, opts)
            price_rows(rows, where, v, opts)


def shingles(text, n=4):
    w = words(text)
    return {" ".join(w[i:i + n]) for i in range(len(w) - n + 1)}


def first_locale(listing):
    locs = listing.get("locales") or {}
    if "en-US" in locs:
        return "en-US", locs["en-US"]
    for k, v in locs.items():
        return k, v
    return None, {}


def sibling_rows(rows, listing, label, other, opts):
    _, a = first_locale(listing)
    _, b = first_locale(other)
    where = f"vs {label}"
    ka = [k.lower() for k in keyword_list(a.get("keywords")) if k]
    kb = [k.lower() for k in keyword_list(b.get("keywords")) if k]
    shared = sorted(set(ka) & set(kb))
    status = "WARN" if len(shared) >= opts.max_shared_keywords else "PASS"
    row(rows, status, where, "shared keywords", f"{len(shared)}: " + ", ".join(shared) if shared else "0")
    if ka and kb and ka[0] == kb[0]:
        row(rows, "WARN", where, "same first keyword", ka[0])
    na = {w for w in words(a.get("name")) if w not in STOPWORDS and len(w) > 2}
    nb = {w for w in words(b.get("name")) if w not in STOPWORDS and len(w) > 2}
    if na & nb:
        row(rows, "WARN", where, "shared word in app names", ", ".join(sorted(na & nb)))
    if a.get("subtitle") and a.get("subtitle", "").lower() == (b.get("subtitle") or "").lower():
        row(rows, "WARN", where, "identical subtitle", a["subtitle"])
    sa, sb = shingles(a.get("description")), shingles(b.get("description"))
    if sa and sb:
        common = sa & sb
        ratio = len(common) / min(len(sa), len(sb))
        status = "WARN" if ratio >= opts.max_shared_phrases else "PASS"
        sample = sorted(common)[:3]
        row(rows, status, where, "shared 4-word phrases in description",
            f"{len(common)} ({ratio:.1%} of the shorter text)" + (f", e.g. {sample}" if sample else ""))
    oa, ob = words(a.get("reviewNotes"))[:8], words(b.get("reviewNotes"))[:8]
    if len(oa) == 8 and oa == ob:
        row(rows, "WARN", where, "same review-notes opening", " ".join(oa))
    ia = {(i.get("name") or "").lower() for i in a.get("iaps") or []} - {""}
    ib = {(i.get("name") or "").lower() for i in b.get("iaps") or []} - {""}
    if ia & ib:
        row(rows, "WARN", where, "shared IAP names", ", ".join(sorted(ia & ib)))


def lint(listing, opts=None):
    """Return a list of row dicts: status, where, check, detail."""
    opts = opts or Options()
    rows = []
    app = listing.get("app") or {}
    locales = listing.get("locales") or {}
    if not locales:
        row(rows, "FAIL", "listing", "locales", "no locales found")
    for loc, c in locales.items():
        lint_locale(rows, loc, c or {}, app, opts)
    for label, other in opts.siblings:
        sibling_rows(rows, listing, label, other, opts)
    return rows


def print_table(rows, out=sys.stdout, title="Listing lint"):
    order = {"FAIL": 0, "WARN": 1, "MANUAL": 2, "INFO": 3, "PASS": 4}
    rows = sorted(rows, key=lambda r: order.get(r["status"], 9))
    w1 = max([len(r["where"]) for r in rows] + [5])
    w2 = max([len(r["check"]) for r in rows] + [5])
    print(f"== {title}", file=out)
    print(f"{'STATUS':6}  {'WHERE':{w1}}  {'CHECK':{w2}}  DETAIL", file=out)
    for r in rows:
        print(f"{r['status']:6}  {r['where']:{w1}}  {r['check']:{w2}}  {r['detail']}", file=out)
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in order}
    print("   " + ", ".join(f"{n} {s}" for s, n in counts.items() if n), file=out)


def load_listing(path):
    """Read a listing JSON file. Raises OSError or ValueError on bad input."""
    with open(path, encoding="utf-8") as f:
        listing = json.load(f)
    if not isinstance(listing, dict):
        raise ValueError(f"{path}: the listing must be a JSON object with \"app\" and \"locales\"")
    if not isinstance(listing.get("app") or {}, dict) or not isinstance(listing.get("locales") or {}, dict):
        raise ValueError(f"{path}: \"app\" and \"locales\" must be JSON objects")
    for loc, c in (listing.get("locales") or {}).items():
        if c is not None and not isinstance(c, dict):
            raise ValueError(f"{path}: locale {loc} must be a JSON object")
    return listing


def main(argv=None):
    p = argparse.ArgumentParser(description="Offline App Store listing-copy linter (read-only).")
    p.add_argument("listing", help="listing JSON (see examples/listing.example.json)")
    p.add_argument("--typography", action="store_true", help="FAIL on em/en dashes, ellipsis characters and curly double quotes")
    p.add_argument("--max-caption-words", type=int, default=0, help="WARN when a caption has more words than this")
    p.add_argument("--forbid", action="append", default=[], help="term that must not appear anywhere (private names, competitor app names); repeatable")
    p.add_argument("--forbid-file", help="file with one forbidden term per line")
    p.add_argument("--allow", action="append", default=[], help="regex exempted from price-word checks after a human decision, e.g. 'price (a|the) job'; repeatable")
    p.add_argument("--sibling", action="append", default=[], help="another app's listing JSON from the same account, for 4.3(a) overlap checks; repeatable")
    p.add_argument("--max-shared-keywords", type=int, default=3)
    p.add_argument("--max-shared-phrases", type=float, default=0.10, help="WARN at this share of shared 4-word description phrases (default 0.10)")
    p.add_argument("--json", help="also write rows as JSON to this path")
    a = p.parse_args(argv)

    try:
        listing = load_listing(a.listing)
        forbid = list(a.forbid)
        if a.forbid_file:
            with open(a.forbid_file, encoding="utf-8") as f:
                forbid += [line.strip() for line in f if line.strip() and not line.startswith("#")]
        siblings = [(path, load_listing(path)) for path in a.sibling]
        for pattern in a.allow:
            re.compile(pattern)
    except (OSError, ValueError, re.error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    opts = Options(typography=a.typography, max_caption_words=a.max_caption_words, forbid=forbid,
                   allow=a.allow, siblings=siblings, max_shared_keywords=a.max_shared_keywords,
                   max_shared_phrases=a.max_shared_phrases)
    rows = lint(listing, opts)
    print_table(rows)
    if a.json:
        try:
            with open(a.json, "w", encoding="utf-8") as f:
                json.dump(rows, f, indent=2, ensure_ascii=False)
        except OSError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    return 1 if any(r["status"] == "FAIL" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
