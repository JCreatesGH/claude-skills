#!/bin/bash
# Build the DER twin of an entitlements plist for LD_ENTITLEMENTS_SECTION_DER, and check the round trip.
#
#   make_entitlements_der.sh Config/Simulator.entitlements [output.der]
#
# Only needed when your project signs simulator builds itself (a custom ad-hoc codesign step, for example
# because Xcode's CodeSign step fails on extended attributes). In that setup Xcode never links its usual
# simulated entitlements into the binary, and putting get-task-allow into the ad-hoc signature makes the
# simulator refuse to launch the app ("Launchd job spawn failed"). Linking it into the __entitlements
# section instead is what Xcode itself does for simulator builds:
#
#   "LD_ENTITLEMENTS_SECTION[sdk=iphonesimulator*]": $(SRCROOT)/Config/Simulator.entitlements
#   "LD_ENTITLEMENTS_SECTION_DER[sdk=iphonesimulator*]": $(SRCROOT)/Config/Simulator.entitlements.der
#
# Regenerate the .der whenever the plist changes. Uses /usr/bin/derq (ships with macOS) and plutil.
set -eu

IN="${1:?usage: make_entitlements_der.sh INPUT.entitlements [OUTPUT.der]}"
OUT="${2:-$IN.der}"

command -v derq >/dev/null || { echo "derq not found (it ships with macOS at /usr/bin/derq)" >&2; exit 2; }
plutil -lint "$IN" >/dev/null || { echo "$IN is not a valid plist" >&2; exit 1; }

derq query -f xml -i "$IN" -o "$OUT" --raw

WORK="$(mktemp -d "${TMPDIR:-/tmp}/entitlements-der.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
derq query -i "$OUT" -x -o "$WORK/roundtrip.plist"
plutil -convert json -o "$WORK/a.json" "$IN"
plutil -convert json -o "$WORK/b.json" "$WORK/roundtrip.plist"
if ! cmp -s "$WORK/a.json" "$WORK/b.json"; then
  echo "round trip differs: $OUT does not decode to the same entitlements as $IN" >&2
  exit 1
fi
echo "wrote $OUT ($(wc -c < "$OUT" | tr -d ' ') bytes); decodes to the same entitlements as $IN"
