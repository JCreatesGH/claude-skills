#!/usr/bin/env python3
"""StoreKit release gate: the machine-checkable part of shipping in-app purchases. Stdlib only, Python 3.9+.

Usage:
  storekit_gate.py --sources App/Sources --storekit App/Resources/App.storekit --catalog App/Sources/StoreCatalog.swift
                   [--test-copy AppTests/App.storekit] [--app Payload/App.app]
                   [--save-model App/Sources/SaveModel.swift ...] [--allow-host mysite.com ...]
                   [--debug-flag -myDebugFlag ...] [--terms-url URL]

Checks (each prints PASS, FAIL or SKIP; exit 1 if anything FAILs):
  config        the .storekit file lints clean (check_storekit_config.py)
  catalog       StoreCatalog product IDs and kinds match the .storekit file exactly
  placeholders  no com.example product IDs, no example.com/example.org URLs, no REPLACE_WITH anywhere
                (comments included: delete each marker once replaced)
  prices        no hard-coded prices in Swift string literals; prices come from displayPrice
  restore       a Restore Purchases path exists (AppStore.sync)
  3.1.2         with subscriptions: renewal wording, a Terms of Use (EULA) link and a privacy link in code
  hosts         every https URL in Swift sources is on the allow-list (a dead or invented privacy domain
                linked from a paywall is a 3.1.2 rejection)
  debug         debug unlock flags appear only inside #if DEBUG
  save-model    no entitlement-like stored property in the files given with --save-model
  test-copy     the test bundle's .storekit copy is byte-identical to the canonical one
  release-app   with --app: no .storekit file in the bundle, no debug flag string in any file of the bundle,
                no get-task-allow in the signature. Check the bundle you upload: export the archive for App Store
                Connect, unzip App.ipa and pass --app Payload/App.app. A development-signed bundle (an archive's
                .app, a Debug build) always carries get-task-allow, so its signature check is a SKIP.

A line containing "storekit-gate: allow" is exempt from the prices, hosts, placeholders and save-model checks.
Exit status: 0 all passed, 1 a check failed (a file that cannot be read is a FAIL), 2 no Swift files found.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_storekit_config as skconfig  # noqa: E402

DEVELOPMENT_AUTHORITY = re.compile(r"^Authority=(Apple Development|iPhone Developer)\b", re.M)
DEFAULT_HOSTS = {"www.apple.com", "apple.com", "apps.apple.com", "support.apple.com"}
PLACEHOLDER_HOSTS = {"example.com", "www.example.com", "example.org", "example.net"}
EULA_MARKERS = ("apple.com/legal/internet-services/itunes/dev/stdeula",)
PRICE_PATTERNS = [
    re.compile(r"[$€£¥₹]\s?\d"),                                            # "$3.99", "€ 2"
    re.compile(r"\d+[.,]\d{2}\s?(USD|EUR|GBP|CAD|AUD|JPY|INR|CHF)\b"),       # "3.99 USD"
    re.compile(r"(?<![\d.])\d{1,4}[.,]99(?![\d])"),                        # "Buy for 4.99"
]
SAVE_DECL = re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:public|private|fileprivate|internal)(?:\(set\))?\s+|static\s+)*"
                       r"(?:var|let)\s+(\w+)")
ENTITLEMENT_NAME = re.compile(r"[Ee]ntitle|[Pp]urchas|[Pp]remium|[Uu]nlocked|^(?:is|has)_?[Pp]ro(?:[A-Z_]|$)|^owns?(?:[A-Z_]|$)|^owned(?:[A-Z_]|$)")
ALLOW = "storekit-gate: allow"


def read_text(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class Report:
    def __init__(self) -> None:
        self.failed = False

    def ok(self, name: str, detail: str = "") -> None:
        print(f"  PASS {name}" + (f": {detail}" if detail else ""))

    def fail(self, name: str, detail: str, lines: Iterable[str] = ()) -> None:
        self.failed = True
        print(f"  FAIL {name}: {detail}")
        for line in list(lines)[:25]:
            print(f"        {line}")

    def skip(self, name: str, detail: str) -> None:
        print(f"  SKIP {name}: {detail}")


# MARK: Swift source scanning

def swift_files(roots: Iterable[str]) -> List[str]:
    found: List[str] = []
    for root in roots:
        if os.path.isfile(root) and root.endswith(".swift"):
            found.append(root)
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in {".build", "build", "DerivedData", "Pods", ".git"}]
            found.extend(os.path.join(dirpath, n) for n in sorted(filenames) if n.endswith(".swift"))
    return sorted(set(found))


RAW_OPEN = re.compile(r'#+"')


def skip_interpolation(source: str, j: int) -> int:
    """From just after "\\(", returns the index after the matching ")", skipping nested string literals,
    so `"\\(names.joined(separator: " and ")) left"` stays one literal."""
    depth, n = 1, len(source)
    while j < n and depth and source[j] != "\n":
        c = source[j]
        if c == '"':
            j += 1
            while j < n and source[j] not in '"\n':
                j += 2 if source[j] == "\\" else 1
            j += 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        j += 1
    return j


def scan(source: str) -> Tuple[str, List[Tuple[int, str]]]:
    """Returns (code with comments and string contents blanked, keeping newlines) and the string literals as
    (line number, content). Handles //, nested /* */, "...", multi-line \"\"\" and raw #"..."# strings."""
    code: List[str] = []
    literals: List[Tuple[int, str]] = []
    i, n, line = 0, len(source), 1

    def blank(text: str) -> str:
        return "".join(c if c == "\n" else " " for c in text)

    while i < n:
        if source.startswith("//", i):
            j = source.find("\n", i)
            j = n if j < 0 else j
            code.append(blank(source[i:j]))
            i = j
        elif source.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if source.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif source.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    j += 1
            chunk = source[i:j]
            code.append(blank(chunk))
            line += chunk.count("\n")
            i = j
        elif source[i] == '"' or (source[i] == "#" and RAW_OPEN.match(source, i)):
            hashes = 0
            while i + hashes < n and source[i + hashes] == "#":
                hashes += 1
            start = i + hashes
            if source.startswith('"""', start):
                close = '"""' + "#" * hashes
                j = source.find(close, start + 3)
                j = n if j < 0 else j
                content, end = source[start + 3:j], min(n, j + len(close))
            else:
                close = '"' + "#" * hashes
                j = start + 1
                while j < n and not source.startswith(close, j) and source[j] != "\n":
                    if hashes == 0 and source.startswith("\\(", j):
                        j = skip_interpolation(source, j + 2)
                    else:
                        j += 2 if (source[j] == "\\" and hashes == 0) else 1
                content, end = source[start + 1:j], min(n, j + len(close))
            literals.append((line, content))
            chunk = source[i:end]
            code.append(blank(chunk))
            line += chunk.count("\n")
            i = end
        else:
            if source[i] == "\n":
                line += 1
            code.append(source[i])
            i += 1
    return "".join(code), literals


def debug_lines(code: str) -> Set[int]:
    """Line numbers that are compiled only in DEBUG builds (inside #if DEBUG, not in its #else)."""
    inside: Set[int] = set()
    stack: List[bool] = []  # True while the current branch is a DEBUG-only branch
    for number, raw in enumerate(code.splitlines(), 1):
        text = raw.strip()
        if text.startswith("#if"):
            cond = text[3:].strip()
            stack.append(bool(re.match(r"DEBUG\b(?!\s*\|\|)", cond)))
        elif text.startswith("#elseif") or text.startswith("#else"):
            if stack:
                stack[-1] = False
        elif text.startswith("#endif"):
            if stack:
                stack.pop()
        elif any(stack):
            inside.add(number)
    return inside


# MARK: Checks

def parse_catalog(path: str) -> Tuple[Dict[str, str], List[str]]:
    text = read_text(path)
    code, literals = scan(text)
    kinds: Dict[str, str] = {}
    for name, kind in (("nonConsumables", "nonConsumable"), ("autoRenewables", "autoRenewable"), ("consumables", "consumable")):
        for match in re.finditer(name + r"\s*[:=]\s*\[([^\]]*)\]", text):
            for pid in re.findall(r'"([^"\\]+)"', match.group(1)):
                kinds[pid] = kind
    flags = re.findall(r'debugUnlockArgument\s*=\s*"([^"]+)"', text)
    return kinds, flags


def check_catalog(report: Report, catalog: Dict[str, str], config_items: List[dict]) -> None:
    configured = {item["id"]: item["kind"] for item in config_items if isinstance(item["id"], str)}
    problems = []
    for pid in sorted(set(catalog) - set(configured)):
        problems.append(f"{pid}: in StoreCatalog, missing from the .storekit file")
    for pid in sorted(set(configured) - set(catalog)):
        problems.append(f"{pid}: in the .storekit file, missing from StoreCatalog")
    for pid in sorted(set(catalog) & set(configured)):
        if catalog[pid] != configured[pid]:
            problems.append(f"{pid}: StoreCatalog says {catalog[pid]}, .storekit says {configured[pid]}")
    if not catalog:
        report.fail("catalog", "no product IDs found in the catalog file (expected nonConsumables/autoRenewables/consumables arrays)")
    elif problems:
        report.fail("catalog", "StoreCatalog and the .storekit file disagree", problems)
    else:
        report.ok("catalog", f"{len(catalog)} product IDs match")


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sources", nargs="+", required=True, help="Swift source folders or files of the app target")
    parser.add_argument("--storekit", required=True, help="canonical .storekit configuration")
    parser.add_argument("--catalog", required=True, help="Swift file that lists the product IDs (StoreCatalog.swift)")
    parser.add_argument("--test-copy", help=".storekit copy bundled into the test target, if separate")
    parser.add_argument("--app", help="the bundle you upload: Payload/App.app from the .ipa exported for App Store Connect")
    parser.add_argument("--save-model", nargs="*", default=[], help="Swift files that define persisted state")
    parser.add_argument("--allow-host", nargs="*", default=[], help="extra hosts allowed in URLs")
    parser.add_argument("--debug-flag", nargs="*", default=[], help="extra DEBUG-only launch arguments")
    parser.add_argument("--terms-url", help="your own Terms of Use URL, if not Apple's standard EULA")
    args = parser.parse_args(argv)

    report = Report()
    files = swift_files(args.sources)
    if not files:
        print(f"no Swift files under {args.sources}")
        return 2
    scanned = {path: scan(read_text(path)) for path in files}
    raw_lines = {path: read_text(path).splitlines() for path in files}

    def rel(path: str) -> str:
        return os.path.relpath(path)

    def allowed(path: str, number: int) -> bool:
        lines = raw_lines[path]
        return 0 < number <= len(lines) and ALLOW in lines[number - 1]

    print(f"== StoreKit release gate ({len(files)} Swift files) ==")

    # config
    try:
        doc = skconfig.load(args.storekit)
        errors, warnings = skconfig.lint(doc, allow_placeholders=True)
        if errors:
            report.fail("config", f"{args.storekit} has {len(errors)} error(s)", errors)
        else:
            report.ok("config", f"{len(skconfig.products(doc))} products, {len(warnings)} warning(s)")
        items = skconfig.products(doc)
    except (OSError, ValueError) as exc:
        report.fail("config", f"cannot read {args.storekit}: {exc}")
        items = []

    # catalog
    try:
        catalog, catalog_flags = parse_catalog(args.catalog)
    except (OSError, UnicodeDecodeError) as exc:
        report.fail("catalog", f"cannot read {args.catalog}: {exc}")
        catalog, catalog_flags = {}, []
    else:
        if items:
            check_catalog(report, catalog, items)

    # placeholders
    hits = [f"{pid}: template product ID" for pid in sorted(catalog) if pid.startswith("com.example.")]
    for path, (_, literals) in scanned.items():
        for number, content in literals:
            for host in re.findall(r"https?://([A-Za-z0-9.-]+)", content):
                if host.lower() in PLACEHOLDER_HOSTS and not allowed(path, number):
                    hits.append(f"{rel(path)}:{number}: placeholder URL host {host}")
        # Raw lines, so markers in comments count too: every REPLACE_WITH in the templates is a decision to make.
        for number, line in enumerate(raw_lines[path], 1):
            if "REPLACE_WITH" in line and not allowed(path, number):
                hits.append(f"{rel(path)}:{number}: REPLACE_WITH marker")
    if hits:
        report.fail("placeholders", f"{len(hits)} template value(s) not replaced", hits)
    else:
        report.ok("placeholders")

    # prices
    hits = []
    for path, (_, literals) in scanned.items():
        for number, content in literals:
            if allowed(path, number):
                continue
            if any(p.search(content) for p in PRICE_PATTERNS):
                hits.append(f"{rel(path)}:{number}: \"{content.strip()[:70]}\"")
    all_code = "\n".join(code for code, _ in scanned.values())
    if hits:
        report.fail("prices", "hard-coded price text (show Product.displayPrice instead)", hits)
    elif "displayPrice" not in all_code:
        report.fail("prices", "no use of displayPrice anywhere: where do prices come from?")
    else:
        report.ok("prices", "no hard-coded prices, displayPrice used")

    # restore
    if "AppStore.sync" in all_code:
        report.ok("restore", "AppStore.sync is called")
    else:
        report.fail("restore", "no AppStore.sync(): Guideline 3.1.1 needs a Restore Purchases path")

    # 3.1.2
    has_subscriptions = any(item["kind"] == "autoRenewable" for item in items)
    if has_subscriptions:
        all_literals = "\n".join(c for _, lits in scanned.values() for _, c in lits)
        problems = []
        terms_markers = EULA_MARKERS + ((args.terms_url,) if args.terms_url else ())
        if not any(marker in all_literals for marker in terms_markers):
            problems.append("no Terms of Use link (Apple's standard EULA URL, or pass --terms-url)")
        if not re.search(r"https://[^\s\"]*privacy", all_literals, re.I):
            problems.append("no privacy policy URL containing 'privacy'")
        if not re.search(r"renew", all_literals, re.I):
            problems.append("no renewal wording ('renews automatically ...') in any string")
        if problems:
            report.fail("3.1.2", "subscription disclosure incomplete", problems)
        else:
            report.ok("3.1.2", "renewal wording, Terms of Use and privacy links present")
    else:
        report.skip("3.1.2", "no auto-renewable subscriptions in the configuration")

    # hosts
    allowed_hosts = DEFAULT_HOSTS | {h.lower() for h in args.allow_host}
    hits = []
    for path, (_, literals) in scanned.items():
        for number, content in literals:
            for host in re.findall(r"https?://([A-Za-z0-9.-]+)", content):
                h = host.lower()
                if h in PLACEHOLDER_HOSTS or allowed(path, number):
                    continue  # reported under placeholders
                if h not in allowed_hosts:
                    hits.append(f"{rel(path)}:{number}: {host} (add it with --allow-host only if it really resolves)")
    if hits:
        report.fail("hosts", "URL hosts not on the allow-list", hits)
    else:
        report.ok("hosts", "all URL hosts allowed: " + ", ".join(sorted(allowed_hosts)))

    # debug
    flags = sorted(set(catalog_flags) | set(args.debug_flag))
    if flags:
        hits = []
        for path, (code, literals) in scanned.items():
            debug_only = debug_lines(code)
            for number, content in literals:
                if any(flag == content or flag in content.split() for flag in flags) and number not in debug_only:
                    hits.append(f"{rel(path)}:{number}: \"{content}\" outside #if DEBUG")
        if hits:
            report.fail("debug", "debug unlock flag reachable in Release builds", hits)
        else:
            report.ok("debug", "only inside #if DEBUG: " + ", ".join(flags))
    else:
        report.skip("debug", "no debug flags found (catalog debugUnlockArgument or --debug-flag)")

    # save-model
    if args.save_model:
        hits, unreadable = [], []
        for path in args.save_model:
            try:
                text = read_text(path)
            except (OSError, UnicodeDecodeError) as exc:
                unreadable.append(f"{path}: {exc}")
                continue
            code, _ = scan(text)
            lines = text.splitlines()
            for number, line in enumerate(code.splitlines(), 1):
                if number <= len(lines) and ALLOW in lines[number - 1]:
                    continue
                match = SAVE_DECL.match(line)
                if match and ENTITLEMENT_NAME.search(match.group(1)):
                    hits.append(f"{rel(path)}:{number}: {match.group(1)}")
        if unreadable:
            report.fail("save-model", "cannot read a --save-model file", unreadable)
        if hits:
            report.fail("save-model", "entitlement-like field in persisted state (StoreKit is the only source of truth; "
                        "mark a false positive with // storekit-gate: allow)", hits)
        elif not unreadable:
            report.ok("save-model", "no entitlement fields in " + ", ".join(rel(p) for p in args.save_model))
    else:
        report.skip("save-model", "pass --save-model with the files that define persisted state")

    # test-copy
    if args.test_copy:
        import filecmp
        try:
            same = filecmp.cmp(args.storekit, args.test_copy, shallow=False)
        except OSError as exc:
            report.fail("test-copy", f"cannot compare {args.test_copy} with {args.storekit}: {exc}")
        else:
            if same:
                report.ok("test-copy", "byte-identical to the canonical configuration")
            else:
                report.fail("test-copy", f"{args.test_copy} differs from {args.storekit}: copy the canonical file over it")
    else:
        report.skip("test-copy", "no separate test copy given")

    # release-app
    if args.app:
        check_release_app(report, args.app, flags)
    else:
        report.skip("release-app", "pass --app Payload/App.app from the exported .ipa to inspect the shipped bundle")

    print()
    print("STOREKIT GATE: " + ("FAILED" if report.failed else "PASSED"))
    return 1 if report.failed else 0


def check_release_app(report: Report, app: str, flags: List[str]) -> None:
    if not os.path.isdir(app):
        report.fail("release-app", f"{app} is not a directory")
        return
    storekit_files, flag_hits = [], []
    needles = [f.encode() for f in flags]
    for dirpath, _, filenames in os.walk(app):
        for name in filenames:
            path = os.path.join(dirpath, name)
            if name.endswith(".storekit"):
                storekit_files.append(os.path.relpath(path, app))
            if needles and os.path.getsize(path) < 512 * 1024 * 1024:
                with open(path, "rb") as handle:
                    data = handle.read()
                for needle in needles:
                    if needle in data:
                        flag_hits.append(f"{os.path.relpath(path, app)} contains {needle.decode()}")
    if storekit_files:
        report.fail("release-app", "StoreKit configuration shipped inside the app", storekit_files)
    else:
        report.ok("release-app", "no .storekit file in the bundle")
    if flag_hits:
        report.fail("release-app", "debug flag string present in the Release bundle", flag_hits)
    elif needles:
        report.ok("release-app", "no debug flag strings in the bundle")
    try:
        info = subprocess.run(["codesign", "-dvv", app], capture_output=True, text=True, timeout=60)
        if info.returncode != 0:
            report.skip("release-app", "bundle is not signed; signature not checked")
            return
        if is_development_signed(info.stderr):
            report.skip("release-app", "development-signed bundle, get-task-allow is expected; export for App Store "
                                       "Connect and pass Payload/App.app from the .ipa")
            return
        result = subprocess.run(["codesign", "-d", "--entitlements", "-", "--xml", app],
                                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        report.skip("release-app", f"codesign not usable here: {exc}")
        return
    if result.returncode != 0:
        report.skip("release-app", f"codesign could not print the entitlements: {result.stderr.strip()[:200]}")
    elif re.search(r"<key>get-task-allow</key>\s*<true\s*/>", result.stdout):
        report.fail("release-app", "signature carries get-task-allow = true (a simulator/debug entitlement)")
    else:
        report.ok("release-app", "signature has no get-task-allow")


def is_development_signed(codesign_details: str) -> bool:
    """True for the leaf certificate of a development signature, from `codesign -dvv` (which prints to stderr).
    Xcode adds get-task-allow to every development-signed build and strips it only at distribution or export."""
    first_authority = next((line for line in codesign_details.splitlines() if line.startswith("Authority=")), "")
    return bool(DEVELOPMENT_AUTHORITY.match(first_authority))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
