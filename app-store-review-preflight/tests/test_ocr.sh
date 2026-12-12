#!/bin/bash
# Tests for scripts/ocr_price_words.swift. Renders synthetic screenshots from
# SVG with the built-in `sips`, then OCRs them with Apple Vision. macOS only.
#   bash tests/test_ocr.sh
set -o pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OCR="$HERE/../scripts/ocr_price_words.swift"
T=$(mktemp -d "${TMPDIR:-/tmp}/ocr-test.XXXXXX") || exit 2
cleanup() { [ -n "$T" ] && [ -d "$T" ] && rm -rf -- "$T"; }
trap cleanup EXIT
FAILS=0; PASSES=0
expect() { if grep -qE "$2" "$1"; then PASSES=$((PASSES + 1)); else echo "  not found: $3  /$2/"; sed 's/^/    | /' "$1"; FAILS=$((FAILS + 1)); fi; }
reject() { if grep -qE "$2" "$1"; then echo "  unexpected: $3  /$2/"; sed 's/^/    | /' "$1"; FAILS=$((FAILS + 1)); else PASSES=$((PASSES + 1)); fi; }
expect_exit() { if [ "$1" -eq "$2" ]; then PASSES=$((PASSES + 1)); else echo "  exit $1, expected $2: $3"; FAILS=$((FAILS + 1)); fi; }

shot() { # name caption ui-line-1 ui-line-2
cat > "$T/$1.svg" <<SVG
<svg xmlns="http://www.w3.org/2000/svg" width="645" height="1398" viewBox="0 0 645 1398">
  <rect width="645" height="1398" fill="#0b4f6c"/>
  <text x="322" y="120" font-family="Helvetica" font-weight="bold" font-size="44" fill="#ffffff" text-anchor="middle">$2</text>
  <rect x="60" y="260" width="525" height="1000" rx="40" fill="#ffffff"/>
  <text x="100" y="420" font-family="Helvetica" font-size="34" fill="#111111">$3</text>
  <text x="100" y="520" font-family="Helvetica" font-size="34" fill="#111111">$4</text>
</svg>
SVG
sips -s format png "$T/$1.svg" --out "$T/shots/$1.png" > /dev/null 2>&1 || { echo "sips could not render $1.svg"; exit 2; }
}
mkdir -p "$T/shots"
shot 01-price "Free forever. Nothing locked." "Tide Plus" "\$4.99 per month"
shot 02-clean "Next safe window at a glance" "Low tide 14:32" "Turns in 52 minutes"
shot 03-function-word "Price a job before you go" "Driveway 120 sq ft" "Total 85"
shot 04-dash "Plan the walk &#8212; then go" "Example Person" "Tide tables&#8230; and more"

echo "1. price caption and visible price"
swift "$OCR" "$T/shots/01-price.png" > "$T/o1.txt" 2>&1; expect_exit $? 1 "price shot fails"
expect "$T/o1.txt" 'FAIL  top band .*"Free": price word' "free in the caption band"
expect "$T/o1.txt" 'FAIL  in frame .*price shown' "price inside the frame"
expect "$T/o1.txt" 'WARN  top band .*"forever"' "forever"
expect "$T/o1.txt" 'WARN  top band .*"Nothing locked"' "nothing locked"

echo "2. clean shot"
swift "$OCR" "$T/shots/02-clean.png" > "$T/o2.txt" 2>&1; expect_exit $? 0 "clean shot passes"
expect "$T/o2.txt" '^  clean$' "clean"

echo "3. function word warns, --allow clears it"
swift "$OCR" "$T/shots/03-function-word.png" > "$T/o3.txt" 2>&1; expect_exit $? 0 "function word is not a FAIL"
expect "$T/o3.txt" 'WARN  top band .*"Price"' "ambiguous price word warns"
swift "$OCR" --allow "price a job" "$T/shots/03-function-word.png" > "$T/o4.txt" 2>&1
expect "$T/o4.txt" '^  clean$' "allowed phrase is clean"

echo "4. dashes and forbidden names are opt-in"
swift "$OCR" "$T/shots/04-dash.png" > "$T/o5.txt" 2>&1; expect_exit $? 0 "no opt-ins: clean"
swift "$OCR" --dashes --forbid "Example Person" "$T/shots/04-dash.png" > "$T/o6.txt" 2>&1; expect_exit $? 1 "opt-ins fail"
expect "$T/o6.txt" 'top band .*-> " - ": dash or ellipsis' "spaced em dash flagged (Vision returns it as a hyphen)"
expect "$T/o6.txt" 'in frame .*-> "\.\.\.": dash or ellipsis' "ellipsis character flagged (Vision returns three dots)"
expect "$T/o6.txt" 'forbidden term' "private name flagged"

echo "5. folder input"
swift "$OCR" "$T/shots" > "$T/o7.txt" 2>&1; expect_exit $? 1 "folder with a bad shot fails"
expect "$T/o7.txt" '^4 image\(s\)' "all four images read"

echo "6. -free compounds warn, they do not fail"
mkdir -p "$T/compound"
shot 05-compound "Distraction-free writing" "Hands-free notes" "Free up an evening"
mv "$T/shots/05-compound.png" "$T/compound/"
swift "$OCR" "$T/compound/05-compound.png" > "$T/o8.txt" 2>&1; expect_exit $? 0 "compounds are not a FAIL"
expect "$T/o8.txt" 'WARN  top band .*"Distraction-free"' "distraction-free warns"
reject "$T/o8.txt" '^  FAIL' "no FAIL rows for compounds"

echo "7. nothing to read is an error, not a clean pass"
mkdir -p "$T/empty"
swift "$OCR" "$T/empty" > "$T/o9.txt" 2>&1; expect_exit $? 2 "empty folder exits 2"
expect "$T/o9.txt" 'no \.png/\.jpg/\.jpeg images found' "empty folder message"
swift "$OCR" --forbid-file "$T/no-such-file.txt" "$T/shots" > "$T/o10.txt" 2>&1; expect_exit $? 2 "unreadable forbid file exits 2"
expect "$T/o10.txt" 'cannot read forbid file' "forbid file message"
swift "$OCR" --band abc "$T/shots" > "$T/o11.txt" 2>&1; expect_exit $? 2 "bad --band exits 2"
swift "$OCR" --band 0.7 "$T/shots" > "$T/o12.txt" 2>&1; expect_exit $? 2 "--band outside (0, 0.5) exits 2"

echo
echo "ocr tests: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
