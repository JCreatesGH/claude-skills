#!/bin/bash
# Runs every test this skill can run without a simulator:
#   1. the Python script tests (stdlib unittest, Python 3.9+)
#   2. scripts/swift_check.sh on the Swift templates (type-check + EntitlementCoreTests), needs Xcode
#   3. with --all: also the URL-fetching tests and the swift_check negative tests
# The SKTestSession tests in templates/Tests need Xcode and a simulator: run them in your app with xcodebuild test.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
STATUS=0

if [ "${1:-}" = "--all" ]; then
  export RUN_NETWORK_TESTS=1 RUN_SWIFT_TESTS=1
fi

echo "== Python script tests =="
(cd "$HERE/tests" && python3 -m unittest) || STATUS=1

if command -v xcrun >/dev/null 2>&1 && xcrun --sdk iphonesimulator --show-sdk-path >/dev/null 2>&1; then
  echo
  "$HERE/swift_check.sh" || STATUS=1
else
  echo "SKIP swift_check.sh: no Xcode iPhoneSimulator SDK"
fi

echo
[ "$STATUS" = "0" ] && echo "ALL TESTS PASSED" || echo "SOME TESTS FAILED"
exit $STATUS
