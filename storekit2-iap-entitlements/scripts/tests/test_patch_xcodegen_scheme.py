from __future__ import annotations

import os
import shutil
import unittest
import xml.etree.ElementTree as ET

from helpers import TEMPLATES, TempDirTestCase, run_main

import patch_xcodegen_scheme as patch

SCHEME_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<Scheme
   LastUpgradeVersion = "1430"
   version = "1.7">
   <BuildAction
      parallelizeBuildables = "YES">
   </BuildAction>
   <TestAction
      buildConfiguration = "Debug"
      shouldUseLaunchSchemeArgsEnv = "YES">
      <Testables>
      </Testables>
   </TestAction>
   <LaunchAction
      buildConfiguration = "Debug"
      launchStyle = "0">
      <StoreKitConfigurationFileReference
         identifier = "{identifier}">
      </StoreKitConfigurationFileReference>
   </LaunchAction>
   <ProfileAction
      buildConfiguration = "Release">
   </ProfileAction>
</Scheme>
"""
SCHEME = "App.xcodeproj/xcshareddata/xcschemes/App.xcscheme"
STOREKIT = "App/Resources/App.storekit"


class SchemePatchTests(TempDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        os.makedirs(self.path("App/Resources"))
        shutil.copy(os.path.join(TEMPLATES, "Example.storekit"), self.path(STOREKIT))
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, self.cwd)

    def scheme(self, identifier: str) -> None:
        self.write(SCHEME, SCHEME_TEMPLATE.format(identifier=identifier))

    def refs(self):
        return patch.references(self.read(SCHEME))

    def assertWellFormed(self) -> None:
        ET.fromstring(self.read(SCHEME).encode("utf-8"))

    def test_xcodegen_default_resolves_for_a_directly_opened_project(self) -> None:
        self.scheme("../../" + STOREKIT)
        code, out = run_main(patch.main, [SCHEME, "--check", "--storekit", STOREKIT])
        self.assertEqual(code, 0, out)
        self.assertIn("resolving against App.xcodeproj/project.xcworkspace", out)

    def test_extra_parent_is_reported_and_fixed(self) -> None:
        self.scheme("../../../" + STOREKIT)
        code, out = run_main(patch.main, [SCHEME, "--check", "--storekit", STOREKIT])
        self.assertEqual(code, 1, out)
        self.assertIn("expected ../../" + STOREKIT, out)
        code, out = run_main(patch.main, [SCHEME, "--storekit", STOREKIT, "--fix-paths"])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.refs(), [("LaunchAction", "../../" + STOREKIT)])
        self.assertWellFormed()

    def test_workspace_rule(self) -> None:
        os.makedirs(self.path("App.xcworkspace"))
        self.scheme("../../" + STOREKIT)
        code, _ = run_main(patch.main, [SCHEME, "--check", "--workspace", "App.xcworkspace"])
        self.assertEqual(code, 1)
        run_main(patch.main, [SCHEME, "--storekit", STOREKIT, "--fix-paths", "--workspace", "App.xcworkspace"])
        self.assertEqual(self.refs(), [("LaunchAction", "../" + STOREKIT)])

    def test_add_and_remove_test_action_reference_idempotently(self) -> None:
        self.scheme("../../" + STOREKIT)
        run_main(patch.main, [SCHEME, "--storekit", STOREKIT, "--add-to-test-action"])
        first = self.read(SCHEME)
        code, out = run_main(patch.main, [SCHEME, "--storekit", STOREKIT, "--add-to-test-action"])
        self.assertEqual(code, 0)
        self.assertIn("nothing changed", out)
        self.assertEqual(self.read(SCHEME), first)
        self.assertEqual(self.refs(), [("TestAction", "../../" + STOREKIT), ("LaunchAction", "../../" + STOREKIT)])
        self.assertWellFormed()
        run_main(patch.main, [SCHEME, "--remove-from-test-action"])
        self.assertEqual(self.refs(), [("LaunchAction", "../../" + STOREKIT)])
        self.assertWellFormed()
        self.assertEqual(run_main(patch.main, [SCHEME, "--remove-from-test-action"])[0], 0)

    def test_contradictory_flags_and_missing_files(self) -> None:
        self.scheme("../../" + STOREKIT)
        code, _ = run_main(patch.main, [SCHEME, "--storekit", STOREKIT, "--add-to-test-action", "--remove-from-test-action"])
        self.assertNotEqual(code, 0)
        self.assertEqual(run_main(patch.main, ["missing.xcscheme", "--check"])[0], 1)
        self.assertEqual(run_main(patch.main, [SCHEME, "--storekit", "nope.storekit", "--fix-paths"])[0], 1)

    def test_dry_run_leaves_file_alone(self) -> None:
        self.scheme("../../../" + STOREKIT)
        before = self.read(SCHEME)
        code, out = run_main(patch.main, [SCHEME, "--storekit", STOREKIT, "--fix-paths", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn('identifier = "../../' + STOREKIT + '"', out)
        self.assertEqual(self.read(SCHEME), before)


if __name__ == "__main__":
    unittest.main()
