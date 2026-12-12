from __future__ import annotations

import copy
import json
import os
import unittest

from helpers import TEMPLATES, TempDirTestCase, run_main

import check_storekit_config as sk

TEMPLATE = os.path.join(TEMPLATES, "Example.storekit")


def template() -> dict:
    with open(TEMPLATE, encoding="utf-8") as handle:
        return json.load(handle)


class LintTests(unittest.TestCase):
    def test_template_is_clean(self) -> None:
        errors, warnings = sk.lint(template(), allow_placeholders=True)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_template_placeholders_warn_without_failing(self) -> None:
        errors, warnings = sk.lint(template())
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 5)

    def test_products_are_flattened_with_kinds(self) -> None:
        kinds = {p["id"]: p["kind"] for p in sk.products(template())}
        self.assertEqual(kinds["com.example.app.pro"], "nonConsumable")
        self.assertEqual(kinds["com.example.app.plus.monthly"], "autoRenewable")
        self.assertEqual(kinds["com.example.app.tip.small"], "consumable")

    def test_duplicate_ids_fail(self) -> None:
        doc = template()
        doc["products"].append(copy.deepcopy(doc["products"][0]))
        errors, _ = sk.lint(doc, allow_placeholders=True)
        self.assertTrue(any("duplicate" in e for e in errors), errors)

    def test_invalid_subscription_period_fails(self) -> None:
        doc = template()
        doc["subscriptionGroups"][0]["subscriptions"][0]["recurringSubscriptionPeriod"] = "P5M"
        errors, _ = sk.lint(doc, allow_placeholders=True)
        self.assertTrue(any("P5M" in e for e in errors), errors)

    def test_family_shareable_consumable_fails(self) -> None:
        doc = template()
        tip = next(p for p in doc["products"] if p["type"] == "Consumable")
        tip["familyShareable"] = True
        errors, _ = sk.lint(doc, allow_placeholders=True)
        self.assertTrue(any("Family Sharing" in e for e in errors), errors)

    def test_missing_localization_and_short_name_fail(self) -> None:
        doc = template()
        doc["products"][0]["localizations"] = []
        doc["products"][1]["localizations"][0]["displayName"] = "X"
        errors, _ = sk.lint(doc, allow_placeholders=True)
        self.assertTrue(any("no localization" in e for e in errors), errors)
        self.assertTrue(any("at least 2" in e for e in errors), errors)

    def test_bad_price_and_bad_id_fail(self) -> None:
        doc = template()
        doc["products"][0]["displayPrice"] = "four ninety-nine"
        doc["products"][1]["productID"] = "com.example.app.tip small"
        errors, _ = sk.lint(doc, allow_placeholders=True)
        self.assertTrue(any("not a number" in e for e in errors), errors)
        self.assertTrue(any("may only contain" in e for e in errors), errors)

    def test_hyphens_are_allowed_in_product_ids(self) -> None:
        doc = template()
        doc["products"][0]["productID"] = "com.acme-notes.pro"
        errors, _ = sk.lint(doc, allow_placeholders=True)
        self.assertEqual(errors, [])

    def test_long_description_and_missing_storefront_warn(self) -> None:
        doc = template()
        doc["products"][0]["localizations"][0]["description"] = "x" * 46
        doc["settings"]["_storefront"] = ""
        errors, warnings = sk.lint(doc, allow_placeholders=True)
        self.assertEqual(errors, [])
        self.assertTrue(any("allows 45" in w for w in warnings), warnings)
        self.assertTrue(any("_storefront" in w for w in warnings), warnings)

    def test_expected_table_differences(self) -> None:
        expected = [
            {"id": "com.example.app.pro", "kind": "nonConsumable", "familyShareable": False},
            {"id": "com.example.app.plus.monthly", "kind": "autoRenewable", "period": "P1M"},
            {"id": "com.example.app.missing", "kind": "consumable"},
        ]
        problems = sk.compare_expected(template(), expected)
        self.assertTrue(any("pro: familyShareable" in p for p in problems), problems)
        self.assertTrue(any("missing: expected but missing" in p for p in problems), problems)
        self.assertTrue(any("tip.small: in the configuration but not" in p for p in problems), problems)
        self.assertFalse(any("monthly" in p for p in problems), problems)


class CliTests(TempDirTestCase):
    def test_lint_cli_exit_codes(self) -> None:
        code, out = run_main(sk.main, ["lint", TEMPLATE])
        self.assertEqual(code, 0, out)
        broken = self.write("broken.storekit", "{not json")
        code, out = run_main(sk.main, ["lint", broken])
        self.assertEqual(code, 2, out)
        self.assertIn("FAIL cannot read", out)

    def test_expect_flag(self) -> None:
        table = [{"id": p["id"], "kind": p["kind"]} for p in sk.products(template())]
        good = self.write("good.json", json.dumps(table))
        self.assertEqual(run_main(sk.main, ["lint", TEMPLATE, "--expect", good])[0], 0)
        bad = self.write("bad.json", json.dumps(table[1:]))
        self.assertEqual(run_main(sk.main, ["lint", TEMPLATE, "--expect", bad])[0], 1)

    def test_unreadable_inputs_exit_2_without_a_traceback(self) -> None:
        missing = self.path("missing.storekit")
        code, out = run_main(sk.main, ["same", TEMPLATE, missing])
        self.assertEqual(code, 2, out)
        self.assertIn("FAIL cannot read", out)
        code, out = run_main(sk.main, ["lint", TEMPLATE, "--expect", self.path("missing.json")])
        self.assertEqual(code, 2, out)
        invalid = self.write("invalid.json", "{not json")
        self.assertEqual(run_main(sk.main, ["lint", TEMPLATE, "--expect", invalid])[0], 2)
        not_a_table = self.write("table.json", json.dumps({"id": "com.example.app.pro"}))
        code, out = run_main(sk.main, ["lint", TEMPLATE, "--expect", not_a_table])
        self.assertEqual(code, 2, out)
        self.assertIn("expected a JSON list", out)
        a_list = self.write("list.storekit", "[1, 2]")
        for command in (["lint", a_list], ["ids", a_list]):
            code, out = run_main(sk.main, command)
            self.assertEqual(code, 2, out)
            self.assertIn("not an object", out)

    def test_odd_values_are_lint_errors_not_crashes(self) -> None:
        self.assertEqual(sk.lint([1, 2])[0][0][:13], "the file is a")
        doc = template()
        doc["products"][0]["referenceName"] = None
        doc["products"][1]["type"] = None
        doc["products"].append("not an object")
        doc["subscriptionGroups"][0]["subscriptions"][0]["recurringSubscriptionPeriod"] = ["P1M"]
        doc["subscriptionGroups"][0]["subscriptions"][0]["introductoryOffer"] = "free week"
        doc["settings"] = None
        path = self.write("odd.storekit", json.dumps(doc))
        code, out = run_main(sk.main, ["lint", path, "--allow-placeholders"])
        self.assertEqual(code, 1, out)
        self.assertIn("unknown type None", out)
        self.assertIn("products[3] is not an object", out)
        self.assertIn("recurringSubscriptionPeriod ['P1M']", out)

    def test_same_and_ids(self) -> None:
        with open(TEMPLATE, encoding="utf-8") as handle:
            text = handle.read()
        copy_path = self.write("copy.storekit", text)
        drift = self.write("drift.storekit", text.replace('"4.99"', '"5.99"', 1))
        self.assertEqual(run_main(sk.main, ["same", TEMPLATE, copy_path])[0], 0)
        self.assertEqual(run_main(sk.main, ["same", TEMPLATE, drift])[0], 1)
        code, out = run_main(sk.main, ["ids", TEMPLATE])
        self.assertEqual(code, 0)
        self.assertIn("com.example.app.pro\tnonConsumable", out)


if __name__ == "__main__":
    unittest.main()
