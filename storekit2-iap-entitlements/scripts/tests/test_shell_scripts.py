from __future__ import annotations

import os
import shutil
import subprocess
import unittest

from helpers import FIXTURES, SCRIPTS, TEMPLATES, TempDirTestCase, run

# A stand-in for xcrun, so the live (non --log-file) path runs without Xcode simulators. It answers
# "simctl list devices booted" with $FAKE_BOOTED booted devices and "simctl spawn ... log show" with $FAKE_LOG.
FAKE_XCRUN = """#!/bin/bash
if [ "$1 $2 $3" = "simctl list devices" ]; then
  echo "== Devices =="
  echo "-- iOS 26.2 --"
  i=0
  while [ $i -lt "${FAKE_BOOTED:-1}" ]; do
    echo "    iPhone 17 (00000000-0000-0000-0000-00000000000$i) (Booted)"
    i=$((i + 1))
  done
  exit 0
fi
if [ "$1 $2" = "simctl spawn" ]; then
  echo "$2 $3" >> "$FAKE_CALLS"
  cat "$FAKE_LOG"
  exit 0
fi
echo "unexpected xcrun call: $*" >&2
exit 3
"""

DIAGNOSE = os.path.join(SCRIPTS, "storekitd_diagnose.sh")
MAKE_DER = os.path.join(SCRIPTS, "make_entitlements_der.sh")
SWIFT_CHECK = os.path.join(SCRIPTS, "swift_check.sh")


class DiagnoseTests(unittest.TestCase):
    def diagnose(self, name: str):
        return run([DIAGNOSE, "--log-file", os.path.join(FIXTURES, name), "--bundle-id", "com.example.app"])

    def test_refused_session_is_a_problem(self) -> None:
        code, out = self.diagnose("storekitd-refused.log")
        self.assertEqual(code, 1, out)
        self.assertIn('[PROBLEM] "is not installed for development"', out)
        self.assertIn("com.example.app itself is named", out)
        self.assertIn("get-task-allow", out)

    def test_healthy_log_passes_with_info(self) -> None:
        code, out = self.diagnose("storekitd-healthy.log")
        self.assertEqual(code, 0, out)
        self.assertIn("[INFO]", out)
        self.assertNotIn("[PROBLEM]", out)

    def test_flaky_environment_warns_without_failing(self) -> None:
        code, out = self.diagnose("storekitd-flaky.log")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("[WARNING]"), 2, out)

    def test_usage_errors(self) -> None:
        self.assertEqual(run([DIAGNOSE, "--bogus"])[0], 2)
        self.assertEqual(run([DIAGNOSE, "--log-file", "/nonexistent/storekitd.log"])[0], 2)
        for option in ("--last", "--device", "--log-file", "--bundle-id"):
            code, out = run([DIAGNOSE, option])
            self.assertEqual(code, 2, f"{option} without a value: {out}")
            self.assertIn("Exit status", out)


class DiagnoseLiveModeTests(TempDirTestCase):
    """The simulator path, with a fake xcrun first on PATH."""

    def live(self, booted: int, *args: str):
        bin_dir = self.path("bin")
        os.makedirs(bin_dir, exist_ok=True)
        fake = os.path.join(bin_dir, "xcrun")
        with open(fake, "w", encoding="utf-8") as handle:
            handle.write(FAKE_XCRUN)
        os.chmod(fake, 0o755)
        env = dict(os.environ, PATH=bin_dir + os.pathsep + os.environ["PATH"], FAKE_BOOTED=str(booted),
                   FAKE_LOG=os.path.join(FIXTURES, "storekitd-refused.log"), FAKE_CALLS=self.path("calls.txt"))
        result = subprocess.run([DIAGNOSE, *args], capture_output=True, text=True, timeout=60, env=env)
        return result.returncode, result.stdout + result.stderr

    def test_two_booted_simulators_need_an_explicit_device(self) -> None:
        code, out = self.live(2)
        self.assertEqual(code, 2, out)
        self.assertIn("more than one simulator is booted", out)
        self.assertFalse(os.path.exists(self.path("calls.txt")), "no log read from an arbitrary simulator")

    def test_explicit_device_with_two_booted_reads_that_log(self) -> None:
        code, out = self.live(2, "--device", "00000000-0000-0000-0000-000000000001", "--bundle-id", "com.example.app")
        self.assertEqual(code, 1, out)
        self.assertIn("simulator 00000000-0000-0000-0000-000000000001", out)
        self.assertIn('[PROBLEM] "is not installed for development"', out)

    def test_single_booted_simulator_is_read(self) -> None:
        code, out = self.live(1)
        self.assertEqual(code, 1, out)
        self.assertIn("simulator booted, last 5m", out)

    def test_no_booted_simulator(self) -> None:
        code, out = self.live(0)
        self.assertEqual(code, 2, out)
        self.assertIn("no booted simulator", out)


@unittest.skipUnless(shutil.which("derq") and shutil.which("plutil"), "derq/plutil not available")
class EntitlementsDerTests(TempDirTestCase):
    def test_template_round_trips(self) -> None:
        source = self.path("Simulator.entitlements")
        shutil.copy(os.path.join(TEMPLATES, "Simulator.entitlements"), source)
        code, out = run([MAKE_DER, source])
        self.assertEqual(code, 0, out)
        with open(source + ".der", "rb") as handle:
            der = handle.read()
        self.assertEqual(der[:1], b"\x70")  # DER application tag Xcode uses for entitlements
        self.assertIn(b"get-task-allow", der)

    def test_invalid_plist_fails(self) -> None:
        bad = self.write("bad.entitlements", "not a plist")
        self.assertEqual(run([MAKE_DER, bad])[0], 1)


@unittest.skipUnless(os.environ.get("RUN_SWIFT_TESTS") == "1", "set RUN_SWIFT_TESTS=1 (needs Xcode, about 15 s)")
class SwiftCheckNegativeTests(TempDirTestCase):
    """swift_check.sh must fail on a type error and on a failing core test, not only pass on good code."""

    def copy_templates(self) -> None:
        shutil.copytree(os.path.join(TEMPLATES, "App"), self.path("App"))
        shutil.copytree(os.path.join(TEMPLATES, "Tests"), self.path("Tests"))

    def test_type_error_fails(self) -> None:
        self.copy_templates()
        self.write("App/Broken.swift", "let broken: Int = \"not an int\"\n")
        code, out = run([SWIFT_CHECK, "--app", self.path("App"), "--tests", self.path("Tests"), "--skip-core-run"])
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL", out)

    def test_broken_rule_fails_core_tests(self) -> None:
        self.copy_templates()
        core = self.read("App/EntitlementCore.swift")
        mutated = core.replace("!fact.isUpgraded", "true", 1)
        self.assertNotEqual(core, mutated, "mutation target moved: update this test")
        self.write("App/EntitlementCore.swift", mutated)
        code, out = run([SWIFT_CHECK, "--app", self.path("App"), "--tests", self.path("Tests")])
        self.assertEqual(code, 1, out)
        self.assertIn("core tests", out)


if __name__ == "__main__":
    unittest.main()
