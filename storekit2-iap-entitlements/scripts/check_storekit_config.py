#!/usr/bin/env python3
"""Lint a StoreKit configuration (.storekit) file. Standard library only, Python 3.9+.

Usage:
  check_storekit_config.py lint App.storekit [--expect products.json] [--allow-placeholders]
  check_storekit_config.py ids App.storekit             # prints "productID<TAB>kind" per line
  check_storekit_config.py same A.storekit B.storekit   # exit 0 only if byte-identical

`lint` exits 1 on any error. Warnings are printed but do not fail. `--expect` takes a JSON list of
{"id": ..., "kind": nonConsumable|autoRenewable|consumable|nonRenewing, "familyShareable": bool,
"period": "P1M"} and fails on any difference (missing, extra, or changed product).
Every command exits 2 when an input file cannot be read or is not the JSON it should be.

Why `same`: SKTestSession tests often load a copy of the configuration bundled into the test target. If that
copy drifts from the one the scheme uses, tests pass against products the app no longer sells.
"""
from __future__ import annotations

import argparse
import filecmp
import json
import re
import sys
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Tuple

KINDS = {
    "NonConsumable": "nonConsumable",
    "Consumable": "consumable",
    "RecurringSubscription": "autoRenewable",
    "NonRenewingSubscription": "nonRenewing",
}
# Auto-renewable durations App Store Connect offers.
VALID_PERIODS = {"P1W", "P1M", "P2M", "P3M", "P6M", "P1Y"}
PRODUCT_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# App Store Connect limits for in-app purchase metadata.
LIMITS = {"referenceName": 64, "displayName": 30, "description": 45, "productID": 100}


def load(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _objects(value: Any) -> List[Dict[str, Any]]:
    """The JSON objects in a list. Anything else (null, a string, a list of numbers) counts as no entries."""
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def products(doc: Any) -> List[Dict[str, Any]]:
    """Every product in the file, flattened, with its kind and (for subscriptions) its group."""
    if not isinstance(doc, dict):
        return []
    found: List[Dict[str, Any]] = []
    for raw in _objects(doc.get("products")):
        found.append(_flatten(raw, group=None))
    for raw in _objects(doc.get("nonRenewingSubscriptions")):
        found.append(_flatten(raw, group=None))
    for group in _objects(doc.get("subscriptionGroups")):
        for raw in _objects(group.get("subscriptions")):
            found.append(_flatten(raw, group=group))
    return found


def _flatten(raw: Dict[str, Any], group: Any) -> Dict[str, Any]:
    kind_name = raw.get("type")
    return {
        "id": raw.get("productID"),
        "type": kind_name,
        "kind": KINDS.get(kind_name) if isinstance(kind_name, str) else None,
        "familyShareable": raw.get("familyShareable"),
        "displayPrice": raw.get("displayPrice"),
        "period": raw.get("recurringSubscriptionPeriod"),
        "referenceName": str(raw.get("referenceName") or ""),
        "localizations": _objects(raw.get("localizations")),
        "introductoryOffer": raw.get("introductoryOffer"),
        "subscriptionGroupID": raw.get("subscriptionGroupID"),
        "group": group,
    }


def lint(doc: Any, allow_placeholders: bool = False) -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    if not isinstance(doc, dict):
        return [f"the file is a JSON {type(doc).__name__}, not an object: not a StoreKit configuration file"], []
    if not isinstance(doc.get("version"), dict):
        errors.append("missing 'version': not a StoreKit configuration file, or a very old one")
    lists = [("products", doc.get("products")), ("nonRenewingSubscriptions", doc.get("nonRenewingSubscriptions"))]
    lists += [(f"subscriptionGroups[{i}].subscriptions", g.get("subscriptions"))
              for i, g in enumerate(_objects(doc.get("subscriptionGroups")))]
    for name, value in lists:
        if isinstance(value, list):
            errors += [f"{name}[{i}] is not an object" for i, e in enumerate(value) if not isinstance(e, dict)]
    items = products(doc)
    if not items:
        errors.append("no products: SKTestSession tests and the scheme's Run action would load nothing")
    seen = set()
    for item in items:
        pid = item["id"]
        label = pid or "(product without productID)"
        if not pid:
            errors.append("a product has no productID")
            continue
        if not isinstance(pid, str):
            errors.append(f"productID {pid!r} is not a string")
            continue
        if pid in seen:
            errors.append(f"{pid}: duplicate productID")
        seen.add(pid)
        if not PRODUCT_ID_RE.match(pid):
            errors.append(f"{pid}: productID may only contain letters, digits, hyphens, periods and underscores")
        if len(pid) > LIMITS["productID"]:
            warnings.append(f"{pid}: productID longer than {LIMITS['productID']} characters")
        if pid.startswith("com.example.") and not allow_placeholders:
            warnings.append(f"{pid}: still the template placeholder ID")
        if item["kind"] is None:
            errors.append(f"{label}: unknown type {item['type']!r}")
        try:
            price = Decimal(str(item["displayPrice"]))
            if price < 0:
                errors.append(f"{label}: negative displayPrice")
        except (InvalidOperation, ValueError):
            errors.append(f"{label}: displayPrice {item['displayPrice']!r} is not a number")
        if item["kind"] in ("consumable", "nonRenewing") and item["familyShareable"]:
            errors.append(f"{label}: Family Sharing is only available for non-consumables and auto-renewable subscriptions")
        if len(item["referenceName"]) > LIMITS["referenceName"]:
            warnings.append(f"{label}: referenceName longer than {LIMITS['referenceName']} characters")
        locs = item["localizations"]
        if not locs:
            errors.append(f"{label}: no localization (StoreKit returns an empty displayName)")
        for loc in locs:
            name = str(loc.get("displayName") or "").strip()
            desc = str(loc.get("description") or "").strip()
            where = f"{label} [{loc.get('locale', '?')}]"
            if len(name) < 2:
                errors.append(f"{where}: displayName must be at least 2 characters")
            if len(name) > LIMITS["displayName"]:
                warnings.append(f"{where}: displayName is {len(name)} characters; App Store Connect allows {LIMITS['displayName']}")
            if len(desc) > LIMITS["description"]:
                warnings.append(f"{where}: description is {len(desc)} characters; App Store Connect allows {LIMITS['description']}")
        if item["kind"] == "autoRenewable":
            if not isinstance(item["period"], str) or item["period"] not in VALID_PERIODS:
                errors.append(f"{label}: recurringSubscriptionPeriod {item['period']!r} is not one of {sorted(VALID_PERIODS)}")
            group = item["group"] or {}
            if item["subscriptionGroupID"] and group.get("id") and item["subscriptionGroupID"] != group.get("id"):
                warnings.append(f"{label}: subscriptionGroupID does not match its group's id")
            offer = item["introductoryOffer"]
            if isinstance(offer, dict) and str(offer.get("subscriptionPeriod")) not in VALID_PERIODS | {"P3D", "P2W"}:
                warnings.append(f"{label}: unusual introductory offer period {offer.get('subscriptionPeriod')!r}")
    for group in _objects(doc.get("subscriptionGroups")):
        if not group.get("subscriptions"):
            warnings.append(f"subscription group {group.get('name')!r} has no subscriptions")
    settings = doc.get("settings")
    settings = settings if isinstance(settings, dict) else {}
    if not settings.get("_storefront"):
        warnings.append("settings._storefront is empty: set a storefront (for example USA) so an attached "
                        "SKTestSession reports a non-empty storefront")
    return errors, warnings


def compare_expected(doc: Any, expected: List[Dict[str, Any]]) -> List[str]:
    problems: List[str] = []
    actual = {item["id"]: item for item in products(doc) if isinstance(item["id"], str)}
    wanted = {entry["id"]: entry for entry in expected}
    for pid in sorted(set(wanted) - set(actual)):
        problems.append(f"{pid}: expected but missing from the configuration")
    for pid in sorted(set(actual) - set(wanted)):
        problems.append(f"{pid}: in the configuration but not in the expected table")
    for pid in sorted(set(actual) & set(wanted)):
        have, want = actual[pid], wanted[pid]
        for key in ("kind", "familyShareable", "period"):
            if key in want and have.get(key) != want[key]:
                problems.append(f"{pid}: {key} is {have.get(key)!r}, expected {want[key]!r}")
    return problems


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_lint = sub.add_parser("lint")
    p_lint.add_argument("config")
    p_lint.add_argument("--expect", help="JSON product table to compare against")
    p_lint.add_argument("--allow-placeholders", action="store_true", help="do not warn about com.example IDs")
    p_ids = sub.add_parser("ids")
    p_ids.add_argument("config")
    p_same = sub.add_parser("same")
    p_same.add_argument("a")
    p_same.add_argument("b")
    args = parser.parse_args(argv)

    if args.command == "same":
        try:
            same = filecmp.cmp(args.a, args.b, shallow=False)
        except OSError as exc:
            print(f"FAIL cannot read {exc.filename or args.a}: {exc}")
            return 2
        if same:
            print(f"identical: {args.a} == {args.b}")
            return 0
        print(f"DIFFERENT: {args.a} != {args.b} (copy the canonical file over the other)")
        return 1

    try:
        doc = load(args.config)
    except (OSError, ValueError) as exc:
        print(f"FAIL cannot read {args.config}: {exc}")
        return 2
    if not isinstance(doc, dict):
        print(f"FAIL {args.config} is a JSON {type(doc).__name__}, not an object: not a StoreKit configuration file")
        return 2

    if args.command == "ids":
        for item in products(doc):
            print(f"{item['id']}\t{item['kind']}")
        return 0

    expected = None
    if args.expect:
        try:
            with open(args.expect, encoding="utf-8") as handle:
                expected = json.load(handle)
        except (OSError, ValueError) as exc:
            print(f"FAIL cannot read {args.expect}: {exc}")
            return 2
        if not isinstance(expected, list) or not all(isinstance(e, dict) and isinstance(e.get("id"), str) for e in expected):
            print(f"FAIL {args.expect}: expected a JSON list of objects, each with a string \"id\"")
            return 2

    errors, warnings = lint(doc, allow_placeholders=args.allow_placeholders)
    if expected is not None:
        errors += compare_expected(doc, expected)
    for message in errors:
        print(f"  ERROR {message}")
    for message in warnings:
        print(f"  WARN  {message}")
    count = len(products(doc))
    if errors:
        print(f"{args.config}: {len(errors)} error(s), {len(warnings)} warning(s), {count} products")
        return 1
    print(f"{args.config}: OK, {count} products, {len(warnings)} warning(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
