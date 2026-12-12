from __future__ import annotations

import io
import os
import plistlib
import shutil
import subprocess
import unittest
from unittest import mock

from helpers import TEMPLATES, TempDirTestCase, run_main

import storekit_gate as gate


class ScannerTests(unittest.TestCase):
    def test_comments_are_blanked_and_lines_kept(self) -> None:
        src = 'let a = 1 // "$1.99"\n/* outer /* "inner" */ still comment */ let b = "x"\n'
        code, literals = gate.scan(src)
        self.assertEqual(len(code), len(src))
        self.assertEqual(code.count("\n"), src.count("\n"))
        self.assertEqual(literals, [(2, "x")])
        self.assertNotIn("1.99", code)

    def test_interpolation_with_nested_quotes_is_one_literal(self) -> None:
        src = 'let s = "\\(names.joined(separator: " and ")) is unlocked"\nlet t = "next"\n'
        _, literals = gate.scan(src)
        self.assertEqual([n for n, _ in literals], [1, 2])
        self.assertIn("is unlocked", literals[0][1])

    def test_raw_and_multiline_strings(self) -> None:
        src = 'let r = #"a "quoted" b"#\nlet m = """\n  line $2.99\n  """\nlet z = "after"\n'
        _, literals = gate.scan(src)
        self.assertEqual(literals[0], (1, 'a "quoted" b'))
        self.assertIn("$2.99", literals[1][1])
        self.assertEqual(literals[2], (5, "after"))

    def test_debug_lines(self) -> None:
        src = "\n".join([
            "#if DEBUG",            # 1
            "let a = 1",            # 2 debug
            "#if os(iOS)",          # 3
            "let b = 2",            # 4 debug (nested)
            "#endif",               # 5
            "#else",                # 6
            "let c = 3",            # 7 release
            "#endif",               # 8
            "#if DEBUG || targetEnvironment(simulator)",  # 9
            "let d = 4",            # 10 not debug-only
            "#endif",               # 11
            "#if !DEBUG",           # 12
            "let e = 5",            # 13 release
            "#endif",               # 14
        ])
        self.assertEqual(gate.debug_lines(src), {2, 4})

    def test_entitlement_like_names(self) -> None:
        flagged = ["isPro", "isProUser", "purchasedItems", "entitlements", "ownsPro", "ownedPacks",
                   "unlockedLevels", "premiumTier", "owns"]
        clean = ["townsfolk", "score", "lastLocationID", "professional", "isProcessing", "process"]
        for name in flagged:
            self.assertTrue(gate.ENTITLEMENT_NAME.search(name), name)
        for name in clean:
            self.assertFalse(gate.ENTITLEMENT_NAME.search(name), name)


class GateEndToEndTests(TempDirTestCase):
    """Runs the gate on a copy of the templates, before and after replacing the placeholders."""

    def setUp(self) -> None:
        super().setUp()
        shutil.copytree(os.path.join(TEMPLATES, "App"), self.path("App"))
        shutil.copy(os.path.join(TEMPLATES, "Example.storekit"), self.path("App.storekit"))

    def personalize_ids_and_url(self) -> None:
        for name in os.listdir(self.path("App")):
            self.replace(os.path.join("App", name), "com.example.app", "com.acme.notes")
        self.replace("App/StoreCatalog.swift", "https://example.com/privacy", "https://notes.acme.test/privacy")
        self.replace("App.storekit", "com.example.app", "com.acme.notes")

    def personalize(self) -> None:
        """What a finished integration looks like: IDs, URL, paywall copy, and every marker deleted."""
        self.personalize_ids_and_url()
        self.replace("App/PaywallView.swift", '"REPLACE_WITH plan name"', '"Notes Plus"')
        for name in os.listdir(self.path("App")):
            self.replace(os.path.join("App", name), "REPLACE_WITH ", "")

    def replace(self, relative: str, old: str, new: str) -> None:
        text = self.read(relative)
        self.write(relative, text.replace(old, new))

    def gate(self, *extra: str):
        argv = ["--sources", self.path("App"), "--storekit", self.path("App.storekit"),
                "--catalog", self.path("App/StoreCatalog.swift"), "--allow-host", "notes.acme.test", *extra]
        return run_main(gate.main, argv)

    def assertCheck(self, out: str, status: str, name: str) -> None:
        self.assertIn(f"{status} {name}", out, out)

    def test_untouched_templates_fail_only_on_placeholders(self) -> None:
        code, out = self.gate()
        self.assertEqual(code, 1, out)
        self.assertCheck(out, "FAIL", "placeholders")
        self.assertEqual(out.count("  FAIL "), 1, out)

    def test_personalized_templates_pass(self) -> None:
        self.personalize()
        code, out = self.gate()
        self.assertEqual(code, 0, out)
        for name in ("config", "catalog", "placeholders", "prices", "restore", "3.1.2", "hosts", "debug"):
            self.assertCheck(out, "PASS", name)

    def test_markers_left_in_comments_and_paywall_copy_fail(self) -> None:
        # Product IDs and the privacy URL replaced, but the paywall still says "REPLACE_WITH plan name" and the
        # comment markers are still there: not finished, so the gate must not pass.
        self.personalize_ids_and_url()
        code, out = self.gate()
        self.assertEqual(code, 1, out)
        self.assertCheck(out, "FAIL", "placeholders")
        self.assertEqual(out.count("  FAIL "), 1, out)
        def line_of(relative: str, needle: str) -> int:
            return next(n for n, line in enumerate(self.read(relative).splitlines(), 1) if needle in line)

        comment = line_of("App/PaywallView.swift", "// REPLACE_WITH your own copy")
        title = line_of("App/PaywallView.swift", 'var title = "REPLACE_WITH plan name"')
        catalog = line_of("App/StoreCatalog.swift", "// REPLACE_WITH your product IDs")
        self.assertIn(f"PaywallView.swift:{comment}: REPLACE_WITH marker", out)
        self.assertIn(f"PaywallView.swift:{title}: REPLACE_WITH marker", out)
        self.assertIn(f"StoreCatalog.swift:{catalog}: REPLACE_WITH marker", out)

    def test_allow_marker_exempts_a_replace_with_line(self) -> None:
        self.personalize()
        self.write("App/Docs.swift", "// REPLACE_WITH is the marker our templates use  storekit-gate: allow\n")
        self.assertEqual(self.gate()[0], 0)

    def test_hard_coded_price_fails(self) -> None:
        self.personalize()
        self.write("App/Promo.swift", 'import SwiftUI\nstruct Promo: View { var body: some View { Text("Only $4.99 forever") } }\n')
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertCheck(out, "FAIL", "prices")
        self.assertIn("Promo.swift:2", out)

    def test_allow_marker_exempts_a_line(self) -> None:
        self.personalize()
        self.write("App/Promo.swift", 'let sample = "$4.99" // storekit-gate: allow (preview data)\n')
        self.assertEqual(self.gate()[0], 0)

    def test_debug_flag_outside_debug_fails(self) -> None:
        self.personalize()
        self.write("App/Leak.swift", 'import Foundation\nlet unlocked = CommandLine.arguments.contains("-debugUnlockAll")\n')
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertCheck(out, "FAIL", "debug")

    def test_missing_restore_fails(self) -> None:
        self.personalize()
        self.replace("App/EntitlementService.swift", "try await AppStore.sync()", "try await Task.sleep(nanoseconds: 1)")
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertCheck(out, "FAIL", "restore")

    def test_missing_terms_link_fails_when_subscriptions_exist(self) -> None:
        self.personalize()
        self.replace("App/StoreCatalog.swift", "https://www.apple.com/legal/internet-services/itunes/dev/stdeula/",
                     "https://www.apple.com/legal/")
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertCheck(out, "FAIL", "3.1.2")
        self.assertEqual(self.gate("--terms-url", "https://www.apple.com/legal/")[0], 0)

    def test_unknown_host_fails(self) -> None:
        self.personalize()
        self.write("App/Help.swift", 'import Foundation\nlet help = URL(string: "https://help.acme-notes.test/faq")!\n')
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertCheck(out, "FAIL", "hosts")

    def test_catalog_drift_fails(self) -> None:
        self.personalize()
        self.replace("App.storekit", "com.acme.notes.tip.large", "com.acme.notes.tip.huge")
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertCheck(out, "FAIL", "catalog")
        self.assertIn("tip.huge: in the .storekit file, missing from StoreCatalog", out)

    def test_save_model_allow_marker_exempts_a_field(self) -> None:
        self.personalize()
        save = self.write("Model/Prefs.swift", "struct Prefs: Codable {\n"
                          "    var selectedPremiumTheme: String // storekit-gate: allow (a theme choice, not access)\n"
                          "    var lastPurchasePromptShown: Date?\n}\n")
        code, out = self.gate("--save-model", save)
        self.assertEqual(code, 1, out)
        self.assertIn("Prefs.swift:3: lastPurchasePromptShown", out)
        self.assertNotIn("selectedPremiumTheme", out)
        self.replace("Model/Prefs.swift", "Date?", "Date? // storekit-gate: allow")
        self.assertEqual(self.gate("--save-model", save)[0], 0)

    def test_unreadable_inputs_fail_without_a_traceback(self) -> None:
        self.personalize()
        missing = self.path("nope", "Missing.swift")
        argv = ["--sources", self.path("App"), "--storekit", self.path("App.storekit"), "--catalog", missing]
        code, out = run_main(gate.main, argv)
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL catalog: cannot read", out)
        code, out = self.gate("--save-model", missing)
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL save-model: cannot read", out)
        code, out = self.gate("--test-copy", missing)
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL test-copy: cannot compare", out)
        self.write("list.storekit", "[]")
        code, out = run_main(gate.main, ["--sources", self.path("App"), "--storekit", self.path("list.storekit"),
                                         "--catalog", self.path("App/StoreCatalog.swift")])
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL config", out)

    def test_save_model_and_test_copy(self) -> None:
        self.personalize()
        save = self.write("Model/SaveData.swift", "struct SaveData: Codable {\n    var score: Int\n    var isPro: Bool\n}\n")
        clean = self.write("Model/Clean.swift", "struct Clean: Codable {\n    var score: Int\n    var townsfolk: [String]\n}\n")
        code, out = self.gate("--save-model", save)
        self.assertEqual(code, 1)
        self.assertCheck(out, "FAIL", "save-model")
        self.assertIn("SaveData.swift:3: isPro", out)
        self.assertEqual(self.gate("--save-model", clean)[0], 0)
        shutil.copy(self.path("App.storekit"), self.path("TestCopy.storekit"))
        self.assertEqual(self.gate("--test-copy", self.path("TestCopy.storekit"))[0], 0)
        self.replace("TestCopy.storekit", '"4.99"', '"5.99"')
        code, out = self.gate("--test-copy", self.path("TestCopy.storekit"))
        self.assertEqual(code, 1)
        self.assertCheck(out, "FAIL", "test-copy")


@unittest.skipUnless(shutil.which("codesign"), "codesign not available")
class ReleaseAppTests(TempDirTestCase):
    """Builds a fake signed .app (a copy of /usr/bin/true) to exercise --app."""

    def setUp(self) -> None:
        super().setUp()
        shutil.copytree(os.path.join(TEMPLATES, "App"), self.path("App"))
        shutil.copy(os.path.join(TEMPLATES, "Example.storekit"), self.path("App.storekit"))

    def make_app(self, get_task_allow: bool, extra_file: str = "", extra_text: bytes = b"") -> str:
        app = self.path("Fake.app")
        shutil.rmtree(app, ignore_errors=True)
        os.makedirs(app)
        shutil.copy("/usr/bin/true", os.path.join(app, "Fake"))
        with open(os.path.join(app, "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleExecutable": "Fake", "CFBundleIdentifier": "com.example.fake",
                           "CFBundlePackageType": "APPL"}, handle)
        if extra_file:
            with open(os.path.join(app, extra_file), "wb") as handle:
                handle.write(extra_text)
        entitlements = self.path("e.plist")
        with open(entitlements, "wb") as handle:
            plistlib.dump({"get-task-allow": True} if get_task_allow else {"com.apple.security.app-sandbox": False}, handle)
        result = subprocess.run(["codesign", "--force", "--sign", "-", "--entitlements", entitlements, app],
                                capture_output=True, text=True)
        if result.returncode != 0:
            self.skipTest("ad-hoc codesign failed here: " + result.stderr.strip())
        return app

    def gate(self, app: str):
        return run_main(gate.main, ["--sources", self.path("App"), "--storekit", self.path("App.storekit"),
                                    "--catalog", self.path("App/StoreCatalog.swift"), "--app", app])

    def release_lines(self, out: str):
        return [line for line in out.splitlines() if "release-app" in line]

    def test_clean_release_bundle(self) -> None:
        _, out = self.gate(self.make_app(get_task_allow=False))
        lines = self.release_lines(out)
        self.assertTrue(lines and all("PASS" in line for line in lines), out)

    def test_get_task_allow_in_release_signature_fails(self) -> None:
        _, out = self.gate(self.make_app(get_task_allow=True))
        self.assertIn("FAIL release-app: signature carries get-task-allow", out)

    def test_entitlements_are_read_with_the_xml_form(self) -> None:
        # The old ":-" form prints a deprecation warning and will stop working; "-" plus --xml is the current one.
        calls = []
        real_run = subprocess.run

        def spy(cmd, **kwargs):
            calls.append(cmd)
            return real_run(cmd, **kwargs)

        with mock.patch.object(gate.subprocess, "run", spy):
            _, out = self.gate(self.make_app(get_task_allow=True))
        self.assertIn("FAIL release-app: signature carries get-task-allow", out)
        self.assertTrue(any(c[:5] == ["codesign", "-d", "--entitlements", "-", "--xml"] for c in calls), calls)
        self.assertFalse(any(":-" in c for c in calls), calls)

    def test_storekit_file_and_debug_flag_in_bundle_fail(self) -> None:
        _, out = self.gate(self.make_app(False, "Example.storekit", b"{}"))
        self.assertIn("FAIL release-app: StoreKit configuration shipped", out)
        _, out = self.gate(self.make_app(False, "strings.bin", b"\x00-debugUnlockAll\x00"))
        self.assertIn("FAIL release-app: debug flag string present", out)


class SigningAuthorityTests(TempDirTestCase):
    """A development-signed bundle always has get-task-allow, so its signature check is a SKIP, not a FAIL.
    No development or distribution identity is used: codesign's output is simulated."""

    DEV = ("Executable=/tmp/App.app/App\nIdentifier=com.example.app\nAuthority=Apple Development: Example Person "
           "(REPLACE_WITH_TEAM)\nAuthority=Apple Worldwide Developer Relations Certification Authority\n"
           "Authority=Apple Root CA\n")
    DIST = DEV.replace("Apple Development", "Apple Distribution")
    ENTITLED = '<plist version="1.0"><dict><key>get-task-allow</key><true/></dict></plist>'
    CLEAN = '<plist version="1.0"><dict><key>beta-reports-active</key><true/></dict></plist>'

    def test_authority_parsing(self) -> None:
        self.assertTrue(gate.is_development_signed(self.DEV))
        self.assertTrue(gate.is_development_signed(self.DEV.replace("Apple Development", "iPhone Developer")))
        self.assertFalse(gate.is_development_signed(self.DIST))
        self.assertFalse(gate.is_development_signed(self.DIST.replace("Apple Distribution", "iPhone Distribution")))
        self.assertFalse(gate.is_development_signed("Signature=adhoc\n"))

    def check(self, details: str, entitlements: str):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "-dvv" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=details)
            return subprocess.CompletedProcess(cmd, 0, stdout=entitlements, stderr="")

        app = self.path("App.app")
        os.makedirs(app, exist_ok=True)
        report = gate.Report()
        with mock.patch.object(gate.subprocess, "run", fake_run), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            gate.check_release_app(report, app, [])
        return report, out.getvalue(), calls

    def test_development_signed_bundle_is_skipped_not_failed(self) -> None:
        report, out, calls = self.check(self.DEV, self.ENTITLED)
        self.assertFalse(report.failed, out)
        self.assertIn("SKIP release-app: development-signed bundle", out)
        self.assertIn("Payload/App.app", out)
        self.assertEqual(len(calls), 1, "entitlements are not read for a development signature")

    def test_distribution_signed_bundle_is_checked(self) -> None:
        report, out, _ = self.check(self.DIST, self.ENTITLED)
        self.assertTrue(report.failed)
        self.assertIn("FAIL release-app: signature carries get-task-allow", out)
        report, out, _ = self.check(self.DIST, self.CLEAN)
        self.assertFalse(report.failed, out)
        self.assertIn("PASS release-app: signature has no get-task-allow", out)


if __name__ == "__main__":
    unittest.main()
