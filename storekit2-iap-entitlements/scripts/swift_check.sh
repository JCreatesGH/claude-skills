#!/usr/bin/env bash
# Type-checks StoreKit Swift sources against the iOS Simulator SDK without building an app, and runs the pure
# entitlement tests (EntitlementCoreTests) on macOS through the Swift interpreter. No Xcode project, no
# simulator, no build products.
#
# Usage:
#   scripts/swift_check.sh                          # checks this skill's templates
#   scripts/swift_check.sh --app MyApp/Store --tests MyAppTests/Store
#   scripts/swift_check.sh --skip-core-run          # type-check only
#
# Passes:
#   1. app sources: Swift 5 and 6, with and without -D DEBUG (both sides of every #if DEBUG), Swift 6 with
#      default MainActor isolation (Xcode 26 app template setting), and at the SDK's own iOS version
#      (catches deprecations)
#   2. app + test sources together, Swift 5 and 6, with XCTest and StoreKitTest
#      ("@testable import" lines are dropped because everything is one module here)
#   3. EntitlementCoreTests run on macOS (needs EntitlementCore.swift in --app and EntitlementCoreTests.swift in --tests)
# Any error or warning fails the run. What this cannot do: run SKTestSession tests. Those need Xcode and a
# simulator (xcodebuild test).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HERE/../templates/App"
TESTS_DIR="$HERE/../templates/Tests"
RUN_CORE=1
MIN_IOS="17.0"
while [ $# -gt 0 ]; do
  case "$1" in
    --app) shift; APP_DIR="$1" ;;
    --tests) shift; TESTS_DIR="$1" ;;
    --skip-core-run) RUN_CORE=0 ;;
    --min-ios) shift; MIN_IOS="$1" ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

command -v xcrun >/dev/null 2>&1 || { echo "xcrun not found: install Xcode" >&2; exit 2; }
SDK="$(xcrun --sdk iphonesimulator --show-sdk-path 2>/dev/null)" || { echo "no iPhoneSimulator SDK" >&2; exit 2; }
PLAT="$(xcrun --sdk iphonesimulator --show-sdk-platform-path)"
SDK_VERSION="$(xcrun --sdk iphonesimulator --show-sdk-version)"
ARCH="$(uname -m)"; [ "$ARCH" = "arm64" ] || ARCH="x86_64"
MACDEV="$(xcrun --sdk macosx --show-sdk-platform-path)/Developer"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/swift_check.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
FAIL=0

shopt -s nullglob
APP_FILES=("$APP_DIR"/*.swift)
TEST_FILES=("$TESTS_DIR"/*.swift)
[ ${#APP_FILES[@]} -gt 0 ] || { echo "no .swift files in $APP_DIR" >&2; exit 2; }

typecheck() { # label, target, extra flags..., -- files...
  local label="$1" target="$2"; shift 2
  local out="$WORK/out.txt"
  xcrun --sdk iphonesimulator swiftc -typecheck -target "$target" "$@" >"$out" 2>&1
  local status=$?
  local errors warnings
  errors=$(grep -c " error: " "$out")
  warnings=$(grep -c " warning: " "$out")
  if [ $status -eq 0 ] && [ "$errors" -eq 0 ] && [ "$warnings" -eq 0 ]; then
    printf '  PASS %s\n' "$label"
  else
    printf '  FAIL %s (%s errors, %s warnings)\n' "$label" "$errors" "$warnings"
    grep -E " (error|warning): " "$out" | head -20 | sed 's/^/        /'
    FAIL=1
  fi
}

LOW="$ARCH-apple-ios$MIN_IOS-simulator"
HIGH="$ARCH-apple-ios$SDK_VERSION-simulator"
echo "== App sources (${#APP_FILES[@]} files, SDK iOS $SDK_VERSION) =="
typecheck "Swift 5, iOS $MIN_IOS, Release" "$LOW" -swift-version 5 "${APP_FILES[@]}"
typecheck "Swift 5, iOS $MIN_IOS, DEBUG" "$LOW" -swift-version 5 -D DEBUG "${APP_FILES[@]}"
typecheck "Swift 6, iOS $MIN_IOS, Release" "$LOW" -swift-version 6 "${APP_FILES[@]}"
typecheck "Swift 6, iOS $MIN_IOS, DEBUG" "$LOW" -swift-version 6 -D DEBUG "${APP_FILES[@]}"
typecheck "Swift 6, iOS $SDK_VERSION, DEBUG (deprecations)" "$HIGH" -swift-version 6 -D DEBUG "${APP_FILES[@]}"
echo 'let x = 1' > "$WORK/probe.swift"
if xcrun --sdk iphonesimulator swiftc -typecheck -target "$LOW" -swift-version 6 -default-isolation MainActor "$WORK/probe.swift" >/dev/null 2>&1; then
  typecheck "Swift 6, default isolation MainActor, DEBUG" "$LOW" -swift-version 6 -default-isolation MainActor -D DEBUG "${APP_FILES[@]}"
else
  echo "  SKIP default isolation MainActor (compiler older than Swift 6.2)"
fi

if [ ${#TEST_FILES[@]} -gt 0 ]; then
  echo "== App + test sources (${#TEST_FILES[@]} test files, XCTest + StoreKitTest) =="
  mkdir -p "$WORK/module"
  cp "${APP_FILES[@]}" "$WORK/module/"
  for f in "${TEST_FILES[@]}"; do grep -v '^@testable import' "$f" > "$WORK/module/$(basename "$f")"; done
  FW=(-F "$SDK/Developer/Library/Frameworks" -F "$PLAT/Developer/Library/Frameworks" -I "$PLAT/Developer/usr/lib")
  typecheck "Swift 5, iOS $MIN_IOS, DEBUG" "$LOW" -swift-version 5 -D DEBUG "${FW[@]}" "$WORK"/module/*.swift
  typecheck "Swift 6, iOS $MIN_IOS, DEBUG" "$LOW" -swift-version 6 -D DEBUG "${FW[@]}" "$WORK"/module/*.swift
  typecheck "Swift 6, iOS $MIN_IOS, Release" "$LOW" -swift-version 6 "${FW[@]}" "$WORK"/module/*.swift
fi

if [ $RUN_CORE -eq 1 ]; then
  echo "== EntitlementCoreTests on macOS (Swift interpreter) =="
  CORE="$APP_DIR/EntitlementCore.swift"; TESTS="$TESTS_DIR/EntitlementCoreTests.swift"
  if [ -f "$CORE" ] && [ -f "$TESTS" ]; then
    {
      cat "$CORE"
      grep -v '^@testable import' "$TESTS"
      cat <<'EOF'

let suite = EntitlementCoreTests.defaultTestSuite
suite.run()
let summary = suite.testRun!
print("core tests: \(summary.executionCount) run, \(summary.totalFailureCount) failed")
exit(summary.totalFailureCount == 0 ? 0 : 1)
EOF
    } > "$WORK/core_run.swift"
    if xcrun swift -F "$MACDEV/Library/Frameworks" -I "$MACDEV/usr/lib" -L "$MACDEV/usr/lib" \
        -Xlinker -rpath -Xlinker "$MACDEV/Library/Frameworks" -Xlinker -rpath -Xlinker "$MACDEV/usr/lib" \
        "$WORK/core_run.swift" >"$WORK/core.txt" 2>&1; then
      printf '  PASS %s\n' "$(tail -1 "$WORK/core.txt")"
    else
      printf '  FAIL core tests\n'
      grep -E "error|failed" "$WORK/core.txt" | head -20 | sed 's/^/        /'
      FAIL=1
    fi
  else
    echo "  SKIP (EntitlementCore.swift or EntitlementCoreTests.swift not found)"
  fi
fi

echo
if [ $FAIL -eq 0 ]; then echo "swift_check: all passes clean"; else echo "swift_check: FAILED"; fi
exit $FAIL
