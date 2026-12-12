#!/bin/bash
# Explain why StoreKitTest (SKTestSession or the scheme's .storekit file) is not working in the simulator,
# from storekitd's own log. Read-only: it never boots, installs or launches anything.
#
#   storekitd_diagnose.sh [--device booted|UDID] [--last 5m] [--bundle-id com.example.app]
#   storekitd_diagnose.sh --log-file saved.log [--bundle-id com.example.app]
#
# Live mode runs:  xcrun simctl spawn <device> log show --last <window> --style compact
#                  --predicate 'process == "storekitd"'
# so run it right after the failing test or launch, on the simulator that ran it. With more than one
# simulator booted, pass --device <UDID> (xcrun simctl list devices booted). --log-file reads a saved log
# instead (anything containing storekitd lines, e.g. the output of the command above).
#
# Exit status: 0 nothing known found, 1 a known problem was found, 2 usage or environment error.
set -u

DEVICE="booted"
WINDOW="5m"
LOG_FILE=""
BUNDLE_ID=""

usage() { sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --device) [ $# -ge 2 ] || usage; DEVICE="$2"; shift 2 ;;
    --last) [ $# -ge 2 ] || usage; WINDOW="$2"; shift 2 ;;
    --log-file) [ $# -ge 2 ] || usage; LOG_FILE="$2"; shift 2 ;;
    --bundle-id) [ $# -ge 2 ] || usage; BUNDLE_ID="$2"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

WORK="$(mktemp -d "${TMPDIR:-/tmp}/storekitd-diagnose.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
LOG="$WORK/storekitd.log"

if [ -n "$LOG_FILE" ]; then
  [ -r "$LOG_FILE" ] || { echo "cannot read $LOG_FILE" >&2; exit 2; }
  cp "$LOG_FILE" "$LOG"
  SOURCE="$LOG_FILE"
else
  if ! xcrun simctl list devices booted 2>/dev/null | grep -q "Booted"; then
    echo "no booted simulator: run the failing test first, then this script (or pass --log-file)" >&2
    exit 2
  fi
  # "booted" picks one of them without saying which, and the wrong log reads as "no known problem".
  if [ "$DEVICE" = booted ] && [ "$(xcrun simctl list devices booted 2>/dev/null | grep -c Booted)" -gt 1 ]; then
    echo "more than one simulator is booted: pass --device <UDID> (see xcrun simctl list devices booted)" >&2
    exit 2
  fi
  if ! xcrun simctl spawn "$DEVICE" log show --last "$WINDOW" --style compact \
       --predicate 'process == "storekitd"' > "$LOG" 2> "$WORK/err"; then
    echo "log show failed:" >&2; cat "$WORK/err" >&2; exit 2
  fi
  SOURCE="simulator $DEVICE, last $WINDOW"
fi

LINES=$(grep -c "storekitd" "$LOG" | tr -d ' ')
echo "storekitd diagnosis ($SOURCE, $LINES storekitd lines)"
if [ "$LINES" = "0" ]; then
  echo "  no storekitd lines at all: StoreKit was never asked anything in this window, or the log window is too short."
  exit 0
fi

FOUND=0
report() { # pattern, severity, explanation
  local hits first
  hits=$(grep -c -i -- "$1" "$LOG" | tr -d ' ')
  [ "$hits" = "0" ] && return 0
  first=$(grep -i -m1 -- "$1" "$LOG" | cut -c1-220)
  echo
  echo "[$2] \"$1\" x$hits"
  echo "  first: $first"
  printf '%s\n' "$3" | sed 's/^/  /'
  [ "$2" = "PROBLEM" ] && FOUND=1
  return 0
}

report "is not installed for development" PROBLEM \
"storekitd refused StoreKitTest for this app: the build lacks the get-task-allow entitlement.
Every SKTestSession call fails quietly (SKInternalErrorDomain Code=3) and StoreKit falls through to the
REAL App Store: sign-in sheets, real prices, notEntitled. Fix: references/storekit-test-wiring.md
(Simulator.entitlements via CODE_SIGN_ENTITLEMENTS[sdk=iphonesimulator*], or LD_ENTITLEMENTS_SECTION
when you sign simulator builds yourself). A UI-test runner (*.xctrunner) can never pass this check:
give the scheme's Test action the .storekit file instead."

if [ -n "$BUNDLE_ID" ] && grep -i "is not installed for development" "$LOG" | grep -q -F -- "$BUNDLE_ID"; then
  echo "  -> $BUNDLE_ID itself is named in those lines."
elif [ -n "$BUNDLE_ID" ] && grep -q -i "is not installed for development" "$LOG"; then
  echo "  -> $BUNDLE_ID is not named in those lines; another process (often a test runner) was refused."
fi

report "SKInternalErrorDomain" PROBLEM \
"Code=3 is the same refusal seen from the caller's side. If no \"not installed for development\" line is
present, check that only ONE StoreKit test setup is active: unit tests that create their own SKTestSession
must not also get a scheme Test-action configuration (scripts/patch_xcodegen_scheme.py --check)."

report "Launchd job spawn failed" PROBLEM \
"The simulator refused to launch the app. Seen when get-task-allow was put into an ad-hoc SIGNATURE of a
simulator build. Embed it in the linker section instead (LD_ENTITLEMENTS_SECTION[_DER], see
scripts/make_entitlements_der.sh)."

report "Device verification failed for transaction" WARNING \
"StoreKitTest failed its own signature check, usually under load. The transaction arrives unverified, and
the app must not unlock on it. Re-run the test; a test should skip (not pass) when its update witness saw
only unverified transactions."

report "missing response data" WARNING \
"storekitd could not complete a sync with its local test server. Product loading or AppStore.sync() can
fail or hang. Seen in some simulator runtimes for purchases from hosted tests (\"Unable to Complete Request\");
check the same flow from Xcode with the scheme attached, or on another runtime."

report "Forcing transaction sync" INFO \
"storekitd re-synced transactions (AppStore.sync() or a session reset). Normal."

echo
if [ "$FOUND" = "1" ]; then
  echo "RESULT: known StoreKitTest problem found (see above)"
  exit 1
fi
echo "RESULT: no known StoreKitTest problem in this log"
exit 0
