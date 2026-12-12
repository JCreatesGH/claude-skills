#!/usr/bin/env python3
"""Inspect and fix the StoreKit configuration references in an Xcode scheme (.xcscheme), typically right
after `xcodegen generate`. Standard library only, Python 3.9+. Edits the file in place, idempotently.

Usage:
  patch_xcodegen_scheme.py SCHEME --check [--storekit PATH] [--workspace W.xcworkspace]
  patch_xcodegen_scheme.py SCHEME --storekit PATH --fix-paths [--workspace W.xcworkspace]
  patch_xcodegen_scheme.py SCHEME --storekit PATH --add-to-test-action      # UI-test strategy
  patch_xcodegen_scheme.py SCHEME --remove-from-test-action                 # unit SKTestSession strategy

SCHEME is the .xcscheme file, e.g. App.xcodeproj/xcshareddata/xcschemes/App.xcscheme.
PATH is the .storekit file (relative to the current directory or absolute).

How Xcode reads the identifier: relative to the workspace you open, not to the scheme file. Opening
App.xcodeproj directly means the implicit App.xcodeproj/project.xcworkspace, so a file next to the
.xcodeproj is "../../App.storekit" (XcodeGen's default schemePathPrefix). Opening a W.xcworkspace means
"../App.storekit" relative to it (XcodeGen: set options.schemePathPrefix to "../"). Pass --workspace when you
open the project through a workspace. A wrong identifier fails silently: the Run action uses the real App
Store. Confirm in Xcode: Edit Scheme > Run > Options > StoreKit Configuration names your file.

--check            lists every StoreKitConfigurationFileReference, the action it sits in, and whether it resolves
                   to an existing file under the rule above. Exit 1 if one does not.
--fix-paths        rewrites every reference to the --storekit file under the rule above.
--add-to-test-action      XcodeGen writes the configuration only into the Run action. UI tests need it in the
                   Test action too (the UI-test runner can never use SKTestSession itself).
--remove-from-test-action unit tests that create their own SKTestSession must not ALSO get a scheme-level
                   configuration: the two compete and product loading stalls. Pick one strategy per scheme.
Use it as an XcodeGen postGenCommand, e.g. in project.yml:
  options:
    postGenCommand: python3 Tools/patch_xcodegen_scheme.py App.xcodeproj/xcshareddata/xcschemes/App.xcscheme --storekit App/Resources/App.storekit --remove-from-test-action
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from typing import List, Optional, Tuple

REF_RE = re.compile(
    r'(?P<indent>[ \t]*)<StoreKitConfigurationFileReference\s+identifier\s*=\s*"(?P<id>[^"]*)"\s*>\s*'
    r'</StoreKitConfigurationFileReference>[ \t]*\n?', re.S)
ACTION_RE = re.compile(r"<(?P<name>TestAction|LaunchAction|ProfileAction|AnalyzeAction|ArchiveAction)\b.*?</(?P=name)>", re.S)


def references(text: str) -> List[Tuple[str, str]]:
    """(action name, identifier) for every StoreKit reference."""
    spans = [(m.group("name"), m.start(), m.end()) for m in ACTION_RE.finditer(text)]
    found = []
    for ref in REF_RE.finditer(text):
        action = next((name for name, start, end in spans if start <= ref.start() < end), "?")
        found.append((action, ref.group("id")))
    return found


def resolution_base(scheme: str, workspace: Optional[str]) -> str:
    """The path Xcode resolves identifiers against: the opened workspace, or the project's implicit one."""
    if workspace:
        return os.path.abspath(workspace)
    path = os.path.abspath(scheme)
    while True:
        parent = os.path.dirname(path)
        if parent == path:
            raise SystemExit(f"{scheme} is not inside a .xcodeproj or .xcworkspace; pass --workspace")
        path = parent
        if path.endswith(".xcodeproj"):
            return os.path.join(path, "project.xcworkspace")
        if path.endswith(".xcworkspace"):
            return path


def resolve(base: str, identifier: str) -> str:
    # Lexical, with the workspace bundle itself as the starting point: "../../X" from
    # App.xcodeproj/project.xcworkspace is the folder that contains App.xcodeproj.
    return os.path.normpath(os.path.join(base, identifier))


def add_to_test_action(text: str, identifier: str) -> Tuple[str, bool]:
    test = next((m for m in ACTION_RE.finditer(text) if m.group("name") == "TestAction"), None)
    if test is None:
        raise SystemExit("no <TestAction>...</TestAction> in the scheme (a self-closing TestAction cannot hold it)")
    if "StoreKitConfigurationFileReference" in test.group(0):
        return text, False
    close = test.end() - len("</TestAction>")
    line_start = text.rfind("\n", 0, close) + 1
    indent = re.match(r"[ \t]*", text[line_start:close]).group(0)
    inner = indent + "   "
    block = (f'{inner}<StoreKitConfigurationFileReference\n'
             f'{inner}   identifier = "{identifier}">\n'
             f'{inner}</StoreKitConfigurationFileReference>\n')
    return text[:line_start] + block + text[line_start:], True


def remove_from_test_action(text: str) -> Tuple[str, int]:
    test = next((m for m in ACTION_RE.finditer(text) if m.group("name") == "TestAction"), None)
    if test is None:
        return text, 0
    cleaned, count = REF_RE.subn("", test.group(0))
    return text[:test.start()] + cleaned + text[test.end():], count


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scheme")
    parser.add_argument("--storekit")
    parser.add_argument("--workspace", help="the .xcworkspace you open, if you do not open the .xcodeproj directly")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--fix-paths", action="store_true")
    parser.add_argument("--add-to-test-action", action="store_true")
    parser.add_argument("--remove-from-test-action", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="print the result instead of writing it")
    args = parser.parse_args(argv)

    if args.add_to_test_action and args.remove_from_test_action:
        parser.error("--add-to-test-action and --remove-from-test-action contradict each other: pick one strategy")
    if (args.fix_paths or args.add_to_test_action) and not args.storekit:
        parser.error("--storekit is required for --fix-paths and --add-to-test-action")
    if not os.path.isfile(args.scheme):
        print(f"scheme not found: {args.scheme} (run xcodegen generate first)")
        return 1
    if args.storekit and not os.path.isfile(args.storekit):
        print(f"StoreKit configuration not found: {args.storekit}")
        return 1

    base = resolution_base(args.scheme, args.workspace)
    with open(args.scheme, encoding="utf-8") as handle:
        original = handle.read()
    text = original
    wanted: Optional[str] = os.path.relpath(os.path.abspath(args.storekit), base) if args.storekit else None
    changes: List[str] = []

    if args.fix_paths and wanted:
        def repl(m: "re.Match[str]") -> str:
            if m.group("id") != wanted:
                changes.append(f"identifier {m.group('id')!r} -> {wanted!r}")
            return m.group(0).replace(f'"{m.group("id")}"', f'"{wanted}"', 1)
        text = REF_RE.sub(repl, text)
    if args.add_to_test_action and wanted:
        text, added = add_to_test_action(text, wanted)
        if added:
            changes.append("added the StoreKit configuration to the Test action")
    if args.remove_from_test_action:
        text, removed = remove_from_test_action(text)
        if removed:
            changes.append(f"removed {removed} StoreKit reference(s) from the Test action")

    status = 0
    if args.check or not changes:
        refs = references(text)
        print(f"  resolving against {os.path.relpath(base)}")
        if not refs:
            print("  no StoreKitConfigurationFileReference in this scheme: the Run action uses the real App Store")
        for action, identifier in refs:
            ok = os.path.isfile(resolve(base, identifier))
            note = "  OK" if ok else "  <- no such file under this rule"
            if wanted and identifier != wanted:
                note += f"  (expected {wanted})"
            print(f"  {action:<12} {identifier}{note}")
            if args.check and not ok:
                status = 1
        if args.check and any(action == "TestAction" for action, _ in refs):
            print("  note: the Test action carries a configuration. Right for UI purchase tests; wrong if unit "
                  "tests create their own SKTestSession (they compete and product loading stalls).")

    if text != original:
        if args.dry_run:
            sys.stdout.write(text)
        else:
            with open(args.scheme, "w", encoding="utf-8") as handle:
                handle.write(text)
        for change in changes:
            print(f"patched: {change}")
    elif not args.check:
        print("scheme already as requested; nothing changed")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
