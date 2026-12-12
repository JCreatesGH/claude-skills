#!/usr/bin/env python3
"""Check App Store listing text against App Store Connect limits and the subscription disclosure that
Guideline 3.1.2 reviewers look for. Standard library only, Python 3.9+.

Usage:
  validate_store_copy.py LISTING.md [--subscription] [--price "$2.99"] [--period month]
                         [--privacy-url URL] [--terms-url URL] [--no-em-dash] [--check-urls]

LISTING.md uses one "## Field" heading per field (Name, Subtitle, Keywords, Promotional Text, Description,
What's New, Review Notes); everything until the next "## " heading is the value. A .json file with the same
keys (lowercase, underscores: name, subtitle, keywords, promotional_text, description, whats_new, review_notes)
also works. See examples/store-listing.md.

Name, Subtitle and Keywords must not contain a price (Guideline 2.3.7).
With --subscription the Description must state: a price, the billing period, that it renews automatically,
a Terms of Use (EULA) link and a privacy policy link. A missing piece of that block caused a real rejection.
--check-urls fetches every https URL in the listing (GET, 10 s timeout) and fails on DNS errors or HTTP >= 400:
a dead or invented privacy-policy domain is also a 3.1.2 rejection. That is the only option that uses the network.
Exit 1 on any failure, 2 when the listing file cannot be read.
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import urllib.error
import urllib.request
from typing import Dict, List, Optional, Tuple

FIELDS = {
    "name": ("Name", 30, "chars"),
    "subtitle": ("Subtitle", 30, "chars"),
    "keywords": ("Keywords", 100, "bytes"),
    "promotional_text": ("Promotional Text", 170, "chars"),
    "description": ("Description", 4000, "chars"),
    "whats_new": ("What's New", 4000, "chars"),
    "review_notes": ("Review Notes", 4000, "bytes"),
}
HEADING_KEYS = {label.lower(): key for key, (label, _, _) in FIELDS.items()}
HEADING_KEYS.update({"whats new": "whats_new", "what’s new": "whats_new", "promo text": "promotional_text"})
EULA = "apple.com/legal/internet-services/itunes/dev/stdeula"
PLACEHOLDER_HOSTS = {"example.com", "www.example.com", "example.org", "example.net"}
URL_RE = re.compile(r"https?://[^\s)<>\]\"']+")
PRICE_RE = re.compile(r"([$€£¥₹]\s?\d+(?:[.,]\d{2})?|\d+[.,]\d{2}\s?(?:USD|EUR|GBP|CAD|AUD|JPY|INR|CHF))")
PERIOD_RE = re.compile(r"\b(week|weekly|month|monthly|year|yearly|annual|annually|day|days)\b", re.I)
RENEW_RE = re.compile(r"renews? automatically|auto-?renew|automatically renew", re.I)


def parse_listing(path: str) -> Dict[str, str]:
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    if path.endswith(".json"):
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError(f"expected a JSON object with keys such as name and description, got a {type(data).__name__}")
        return {k: str(v).strip() for k, v in data.items() if k in FIELDS}
    fields: Dict[str, str] = {}
    current: Optional[str] = None
    buffer: List[str] = []
    for line in text.splitlines():
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            if current:
                fields[current] = "\n".join(buffer).strip()
            current = HEADING_KEYS.get(heading.group(1).strip().lower())
            buffer = []
        elif current:
            buffer.append(line)
    if current:
        fields[current] = "\n".join(buffer).strip()
    # Allow the value to sit in a ``` fence for copy-paste convenience.
    for key, value in fields.items():
        fence = re.match(r"^```[^\n]*\n(.*?)\n```$", value, re.S)
        if fence:
            fields[key] = fence.group(1).strip()
    return fields


def check_url(url: str, timeout: float = 10.0) -> Tuple[bool, str]:
    request = urllib.request.Request(url, headers={"User-Agent": "store-copy-check/1.0 (link checker)"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status < 400, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, f"unreachable ({reason})"


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("listing")
    parser.add_argument("--subscription", action="store_true", help="the app sells auto-renewable subscriptions")
    parser.add_argument("--price", help="exact price text that must appear, for example '$2.99'")
    parser.add_argument("--period", help="period word that must appear, for example 'month'")
    parser.add_argument("--privacy-url", help="privacy policy URL that must appear in the description")
    parser.add_argument("--terms-url", help="your own Terms of Use URL, if not Apple's standard EULA")
    parser.add_argument("--no-em-dash", action="store_true", help="fail on em dashes in any field")
    parser.add_argument("--check-urls", action="store_true", help="fetch every URL (network)")
    args = parser.parse_args(argv)

    try:
        fields = parse_listing(args.listing)
    except (OSError, ValueError) as exc:
        print(f"FAIL cannot read {args.listing}: {exc}")
        return 2
    failures: List[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f": {detail}" if detail else ""))
        if not ok:
            failures.append(name)

    if not fields:
        print(f"no fields found in {args.listing} (expected '## Name', '## Description', ...)")
        return 1

    for key, (label, limit, unit) in FIELDS.items():
        if key not in fields:
            continue
        value = fields[key]
        size = len(value.encode("utf-8")) if unit == "bytes" else len(value)
        check(f"{label} length", 0 < size <= limit, f"{size}/{limit} {unit}")
        if key in ("name", "subtitle") and size < 2:
            check(f"{label} at least 2 characters", False)

    for key in ("name", "subtitle", "keywords"):
        if key in fields:
            check(f"{FIELDS[key][0]} has no price (Guideline 2.3.7)", not PRICE_RE.search(fields[key]))

    keywords = fields.get("keywords")
    if keywords is not None:
        words = [w for w in keywords.split(",")]
        check("Keywords have no spaces around commas", all(w == w.strip() for w in words),
              "spaces count against the 100-byte limit")
        stripped = [w.strip().lower() for w in words if w.strip()]
        dupes = sorted({w for w in stripped if stripped.count(w) > 1})
        check("Keywords are unique", not dupes, ", ".join(dupes))
        name_words = set(re.findall(r"[a-z0-9]+", fields.get("name", "").lower()))
        repeated = sorted(w for w in stripped if w in name_words)
        if repeated:
            print(f"  NOTE keywords repeat words already indexed from the app name: {', '.join(repeated)}")

    all_text = "\n".join(fields.values())
    for url in URL_RE.findall(all_text):
        host = re.sub(r"^https?://", "", url).split("/")[0].lower()
        if host in PLACEHOLDER_HOSTS:
            check(f"no placeholder URL ({url})", False)

    if args.subscription:
        description = fields.get("description", "")
        check("Description present", bool(description))
        if args.price:
            check(f"Description states the price {args.price}", args.price in description)
        else:
            check("Description states a price", bool(PRICE_RE.search(description)))
        if args.period:
            check(f"Description states the period ({args.period})", args.period.lower() in description.lower())
        else:
            check("Description states a billing period", bool(PERIOD_RE.search(description)))
        check("Description says it renews automatically", bool(RENEW_RE.search(description)))
        terms_ok = EULA in description or (args.terms_url is not None and args.terms_url in description)
        check("Description links the Terms of Use (EULA)", terms_ok,
              "" if terms_ok else "add Apple's standard EULA URL or pass --terms-url with your own")
        if args.privacy_url:
            check("Description links the privacy policy", args.privacy_url in description)
        else:
            check("Description links a privacy policy",
                  any("privacy" in u.lower() for u in URL_RE.findall(description)))

    if args.no_em_dash:
        bad = [FIELDS[k][0] for k, v in fields.items() if "\u2014" in v]
        check("no em dashes", not bad, ", ".join(bad))

    if args.check_urls:
        urls = sorted(set(URL_RE.findall(all_text)) | {u for u in (args.privacy_url, args.terms_url) if u})
        for url in urls:
            ok, detail = check_url(url.rstrip(".,;"))
            check(f"URL reachable {url}", ok, detail)

    print()
    if failures:
        print(f"{len(failures)} failure(s)")
        return 1
    print("all store copy checks pass")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
