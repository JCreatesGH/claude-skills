#!/bin/bash
# inspect_app.sh: read-only inspection of a BUILT iOS app before App Review.
#
# Checks what actually ships, not the project settings: Info.plist keys,
# NS*UsageDescription strings (cross-checked against the privacy-sensitive
# APIs the binaries import and, with --src, the APIs your source calls),
# PrivacyInfo.xcprivacy versus required-reason API symbols (per binary: an
# embedded framework is judged against its own manifest, the app's code against
# the app's manifest plus top-level resource-bundle manifests), AdSupport/ATT/IDFA
# symbols, debug launch-argument strings left in Release, non-system linked
# libraries, test bundles, entitlements (get-task-allow), codesign and the
# embedded provisioning profile.
#
# usage:
#   inspect_app.sh <App.app | App.xcarchive | App.ipa> [options]
# options:
#   --src DIR              source root: grep for usage APIs and auto-collect
#                          debug launch arguments (a "-x" literal passed alone
#                          to a call, or an enum raw value case x = "-x")
#   --debug-args LIST      comma-separated launch arguments that must not
#                          survive into Release, e.g. "-resetSave,-skipIntro"
#   --debug-args-file F    one launch argument per line
#   --canary               run against an OPTIMIZED build with the #if DEBUG gate
#                          removed: PASS only if EVERY debug argument is found
#                          (proves the scan works before you trust a 0 on Release)
#
# Optimized Swift stores string literals of 15 UTF-8 bytes or fewer as
# instruction immediates, not in the string table, so `strings` cannot see a
# short flag like -resetSave. In a Swift app those come back WARN: verify the
# #if DEBUG gate in source.
#
# Exit code: 0 no FAIL, 1 at least one FAIL, 2 usage error.
# Needs only tools that ship with macOS and the Xcode command-line tools:
# plutil, PlistBuddy, codesign, security, otool, nm, strings, file, unzip.

set -o pipefail
export LC_ALL=C

usage() { sed -n '2,34p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
need() { [ $# -ge 2 ] && [ -n "$2" ] || { echo "$1 needs a value" >&2; exit 2; }; }

IN=""; SRC=""; DEBUG_ARGS=""; DEBUG_ARGS_FILE=""; CANARY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --src) need "$@"; SRC="$2"; shift 2 ;;
    --debug-args) need "$@"; DEBUG_ARGS="$2"; shift 2 ;;
    --debug-args-file) need "$@"; DEBUG_ARGS_FILE="$2"; shift 2 ;;
    --canary) CANARY=1; shift ;;
    -h|--help) usage ;;
    -*) echo "unknown option $1" >&2; usage ;;
    *) IN="$1"; shift ;;
  esac
done
[ -n "$IN" ] || usage
[ -e "$IN" ] || { echo "not found: $IN" >&2; exit 2; }
[ -z "$SRC" ] || [ -d "$SRC" ] || { echo "--src is not a directory: $SRC" >&2; exit 2; }
[ -z "$DEBUG_ARGS_FILE" ] || { [ -f "$DEBUG_ARGS_FILE" ] && [ -r "$DEBUG_ARGS_FILE" ]; } || { echo "cannot read $DEBUG_ARGS_FILE" >&2; exit 2; }

WORK=$(mktemp -d "${TMPDIR:-/tmp}/inspect_app.XXXXXX") || exit 2
cleanup() { [ -n "$WORK" ] && [ -d "$WORK" ] && rm -rf -- "$WORK"; }
trap cleanup EXIT
ROWS="$WORK/rows.tsv"; : > "$ROWS"

row() { # status check detail
  printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$ROWS"
  printf '  %-6s %s: %s\n' "$1" "$2" "$3"
}
section() { printf '\n== %s\n' "$1"; }

# ------------------------------------------------------------ locate the .app
KIND=app; APP="$IN"
case "$IN" in
  *.ipa)
    KIND=ipa
    unzip -q "$IN" -d "$WORK/ipa" || { echo "cannot unzip $IN" >&2; exit 2; }
    APP=$(find "$WORK/ipa/Payload" -maxdepth 1 -name '*.app' -type d | head -1) ;;
  *.xcarchive|*.xcarchive/)
    KIND=archive
    APP=$(find "${IN%/}/Products/Applications" -maxdepth 1 -name '*.app' -type d | head -1) ;;
esac
APP="${APP%/}"
[ -n "$APP" ] && [ -f "$APP/Info.plist" ] || { echo "no .app with an Info.plist found in $IN" >&2; exit 2; }
P="$APP/Info.plist"

pl() { plutil -extract "$1" raw -o - "$P" 2>/dev/null; }          # scalar value or empty
pl_json() { plutil -extract "$1" json -o - "$P" 2>/dev/null; }     # any value as JSON
has_key() { plutil -extract "$1" raw -o - "$P" >/dev/null 2>&1 || plutil -extract "$1" json -o - "$P" >/dev/null 2>&1; }

echo "Inspecting $KIND: $(basename "$APP")"

# ------------------------------------------------------------ Info.plist
section "Info.plist"
EXE=$(pl CFBundleExecutable)
for k in CFBundleIdentifier CFBundleShortVersionString CFBundleVersion MinimumOSVersion LSApplicationCategoryType UIRequiresFullScreen; do
  printf '  %-28s %s\n' "$k" "$(pl "$k")"
done
printf '  %-28s %s\n' UIDeviceFamily "$(pl_json UIDeviceFamily | tr -d ' \n')"
FAMILY=$(pl_json UIDeviceFamily | tr -d ' \n')
case "$FAMILY" in *2*) row INFO "device family" "includes iPad: upload an iPad screenshot set and walk the app on an iPad simulator" ;;
  *) row INFO "device family" "iPhone only: App Review still runs it on iPad in compatibility mode" ;; esac
ENC=$(pl ITSAppUsesNonExemptEncryption)
if [ -z "$ENC" ]; then row WARN "ITSAppUsesNonExemptEncryption" "missing: every build will stop on the export-compliance question"
else row PASS "ITSAppUsesNonExemptEncryption" "$ENC"; fi
ARB=$(plutil -extract NSAppTransportSecurity.NSAllowsArbitraryLoads raw -o - "$P" 2>/dev/null)
[ "$ARB" = "true" ] && row WARN "App Transport Security" "NSAllowsArbitraryLoads is true: be ready to justify it"
SKAD=$(pl_json SKAdNetworkItems | grep -c 'SKAdNetworkIdentifier')
[ "$(pl_json UIBackgroundModes)" != "" ] && printf '  %-28s %s\n' UIBackgroundModes "$(pl_json UIBackgroundModes | tr -d ' \n')"
has_key CFBundleIcons || has_key CFBundleIconFiles || row WARN "app icon" "no CFBundleIcons in Info.plist"

# Usage descriptions present in the BUILT product.
plutil -convert xml1 -o "$WORK/info.xml" "$P" 2>/dev/null
grep -oE '<key>(NS[A-Za-z]+UsageDescription|NFCReaderUsageDescription)</key>' "$WORK/info.xml" | sed -E 's#</?key>##g' | sort -u > "$WORK/usage_keys.txt"
echo "  usage-description keys in the built Info.plist: $(tr '\n' ' ' < "$WORK/usage_keys.txt")"
while IFS= read -r k; do
  [ -n "$k" ] || continue
  v=$(pl "$k")
  if [ "${#v}" -lt 15 ] || printf '%s' "$v" | grep -qiE 'todo|tbd|lorem|placeholder|REPLACE_WITH'; then
    row WARN "$k" "\"$v\": say what the app does with it, in a full sentence"
  fi
done < "$WORK/usage_keys.txt"
has_usage() { # any of the comma-separated keys present?
  local k; for k in $(echo "$1" | tr ',' ' '); do grep -qx "$k" "$WORK/usage_keys.txt" && return 0; done; return 1
}

# ------------------------------------------------------------ Mach-O files
# Each Mach-O gets an owner: an embedded framework, an extension or nested app
# bundle, or the app itself. Required-reason APIs are judged per owner.
TAB=$(printf '\t')
find "$APP" -type f \( -perm -u+x -o -name '*.dylib' \) > "$WORK/candidates.txt"
: > "$WORK/machos.txt"
while IFS= read -r f; do
  file -b "$f" 2>/dev/null | grep -q 'Mach-O' && echo "$f" >> "$WORK/machos.txt"
done < "$WORK/candidates.txt"
mkdir -p "$WORK/bin"; : > "$WORK/bins.tsv"; : > "$WORK/links.txt"
i=0
while IFS= read -r m; do
  i=$((i + 1))
  rel="${m#"$APP"/}"
  owner=app
  case "$rel" in
    *Frameworks/*.framework/*) owner=$(printf '%s\n' "$rel" | sed -E 's#^(.*Frameworks/[^/]+\.framework)/.*#\1#') ;;
    PlugIns/*.appex/*|Extensions/*.appex/*|Watch/*.app/*|AppClips/*.app/*)
      owner=$(printf '%s\n' "$rel" | sed -E 's#^([^/]+/[^/]+\.(appex|app))/.*#\1#') ;;
  esac
  nm -u "$m" 2>/dev/null | sed 's/^ *//' | sort -u > "$WORK/bin/$i.imports"
  strings -a "$m" 2>/dev/null > "$WORK/bin/$i.strings"
  otool -L "$m" 2>/dev/null | tail -n +2 >> "$WORK/links.txt"
  printf '%s\t%s\t%s\n' "$i" "$owner" "$rel" >> "$WORK/bins.tsv"
done < "$WORK/machos.txt"
cat "$WORK"/bin/*.imports 2>/dev/null | sort -u > "$WORK/imports.txt"
cat "$WORK"/bin/*.strings 2>/dev/null > "$WORK/strings.txt"
SWIFT=0; grep -q 'libswiftCore' "$WORK/links.txt" && SWIFT=1
section "Mach-O files ($(wc -l < "$WORK/machos.txt" | tr -d ' '))"
cut -f3 "$WORK/bins.tsv" | sed 's/^/  /'

# ------------------------------------------------------------ usage APIs vs keys
# binary pattern (nm -u imports or selector strings; "-" = source only) ~ source pattern ~ keys (any of) ~ severity ~ note
section "Privacy-sensitive APIs vs usage descriptions"
cat > "$WORK/usage_map.txt" <<'MAP'
OBJC_CLASS_\$_AVCaptureDevice$~AVCaptureDevice~NSCameraUsageDescription,NSMicrophoneUsageDescription~FAIL~camera or microphone capture
OBJC_CLASS_\$_UIImagePickerController$~UIImagePickerController~NSCameraUsageDescription~WARN~required if any path uses the .camera source; simulators have no camera, so the fallback path hides this crash
_UIImageWriteToSavedPhotosAlbum$~UIImageWriteToSavedPhotosAlbum~NSPhotoLibraryAddUsageDescription~FAIL~saving to Photos
OBJC_CLASS_\$_PHPhotoLibrary$~PHPhotoLibrary~NSPhotoLibraryUsageDescription,NSPhotoLibraryAddUsageDescription~FAIL~Photos library access (PhotosPicker and PHPickerViewController need no key)
OBJC_CLASS_\$_CLLocationManager$~CLLocationManager~NSLocationWhenInUseUsageDescription,NSLocationAlwaysAndWhenInUseUsageDescription~FAIL~location
OBJC_CLASS_\$_AVAudioRecorder$~AVAudioRecorder~NSMicrophoneUsageDescription~FAIL~audio recording
^requestRecordPermission~requestRecordPermission~NSMicrophoneUsageDescription~FAIL~microphone permission request
OBJC_CLASS_\$_SFSpeechRecognizer$~SFSpeechRecognizer~NSSpeechRecognitionUsageDescription~FAIL~speech recognition
OBJC_CLASS_\$_CNContactStore$~CNContactStore~NSContactsUsageDescription~FAIL~contacts
OBJC_CLASS_\$_EKEventStore$~EKEventStore~NSCalendarsUsageDescription,NSCalendarsFullAccessUsageDescription,NSCalendarsWriteOnlyAccessUsageDescription,NSRemindersUsageDescription,NSRemindersFullAccessUsageDescription~FAIL~calendars or reminders
OBJC_CLASS_\$_HKHealthStore$~HKHealthStore~NSHealthShareUsageDescription,NSHealthUpdateUsageDescription~FAIL~HealthKit
OBJC_CLASS_\$_CBCentralManager$~CBCentralManager~NSBluetoothAlwaysUsageDescription~FAIL~Bluetooth
OBJC_CLASS_\$_CBPeripheralManager$~CBPeripheralManager~NSBluetoothAlwaysUsageDescription~FAIL~Bluetooth peripheral
OBJC_CLASS_\$_CMMotionActivityManager$~CMMotionActivityManager~NSMotionUsageDescription~FAIL~motion activity
OBJC_CLASS_\$_CMPedometer$~CMPedometer~NSMotionUsageDescription~FAIL~pedometer
OBJC_CLASS_\$_LAContext$~LAContext~NSFaceIDUsageDescription~WARN~Face ID (without the key Face ID fails at runtime)
OBJC_CLASS_\$_ATTrackingManager$~ATTrackingManager~NSUserTrackingUsageDescription~FAIL~App Tracking Transparency prompt
OBJC_CLASS_\$_MPMediaLibrary$~MPMediaLibrary~NSAppleMusicUsageDescription~FAIL~media library
OBJC_CLASS_\$_MPMediaQuery$~MPMediaQuery~NSAppleMusicUsageDescription~FAIL~media library
OBJC_CLASS_\$_HMHomeManager$~HMHomeManager~NSHomeKitUsageDescription~FAIL~HomeKit
OBJC_CLASS_\$_NFCNDEFReaderSession$~NFCNDEFReaderSession~NFCReaderUsageDescription~FAIL~NFC
OBJC_CLASS_\$_NFCTagReaderSession$~NFCTagReaderSession~NFCReaderUsageDescription~FAIL~NFC
OBJC_CLASS_\$_INPreferences$~INPreferences~NSSiriUsageDescription~FAIL~Siri authorization
OBJC_CLASS_\$_NSNetServiceBrowser$~NSNetServiceBrowser~NSLocalNetworkUsageDescription~WARN~local network browsing (Bonjour)
-~NWBrowser~NSLocalNetworkUsageDescription~WARN~local network browsing (Network framework; source only)
MAP
SRC_FILES="$WORK/src_files.txt"; : > "$SRC_FILES"
if [ -n "$SRC" ]; then
  find "$SRC" -type f \( -name '*.swift' -o -name '*.m' -o -name '*.mm' -o -name '*.h' \) \
    -not -path '*/Tests/*' -not -path '*Tests/*' -not -path '*/.build/*' -not -path '*/DerivedData/*' > "$SRC_FILES"
fi
API_HITS=0
while IFS='~' read -r binpat srcpat keys sev note; do
  [ -n "$binpat" ] || continue
  where=""
  if [ "$binpat" != "-" ] && { grep -qE "$binpat" "$WORK/imports.txt" || grep -qE "$binpat" "$WORK/strings.txt"; }; then where="binary"; fi
  if [ -s "$SRC_FILES" ]; then
    hit=$(tr '\n' '\0' < "$SRC_FILES" | xargs -0 grep -HnE "\\b$srcpat\\b" 2>/dev/null | head -1)
    [ -n "$hit" ] && where="${where:+$where, }source ${hit%%:*}"
  fi
  [ -n "$where" ] || continue
  API_HITS=$((API_HITS + 1))
  if has_usage "$keys"; then row PASS "$srcpat" "$note; key present ($where)"
  else row "$sev" "$srcpat" "$note; none of [$keys] in the BUILT Info.plist (found in $where)"; fi
done < "$WORK/usage_map.txt"
[ "$API_HITS" -eq 0 ] && row PASS "privacy-sensitive APIs" "none imported${SRC:+ or called in source}"

# ------------------------------------------------------------ ATT / IDFA
section "Tracking and advertising"
ATT=0
grep -qE 'AdSupport\.framework|AppTrackingTransparency\.framework' "$WORK/links.txt" && ATT=1
grep -qE 'OBJC_CLASS_\$_(ASIdentifierManager|ATTrackingManager)$' "$WORK/imports.txt" && ATT=1
grep -qx 'advertisingIdentifier' "$WORK/strings.txt" && ATT=1
if [ "$ATT" -eq 1 ]; then
  row INFO "AdSupport/ATT/IDFA" "present: App Privacy must declare tracking, and the ATT prompt needs NSUserTrackingUsageDescription"
else
  row PASS "AdSupport/ATT/IDFA" "no AdSupport, ATT or advertisingIdentifier references"
  grep -qx NSUserTrackingUsageDescription "$WORK/usage_keys.txt" && row WARN "NSUserTrackingUsageDescription" "present but nothing requests tracking: remove it or explain it"
  [ "$SKAD" -gt 0 ] && row WARN "SKAdNetworkItems" "$SKAD ad-network IDs with no ad code found: this contradicts a no-ads privacy answer"
fi

# ------------------------------------------------------------ privacy manifest
section "Privacy manifest and required-reason APIs"
# category ~ label ~ pattern ~ pattern ... (patterns are grep -E over imports and strings)
cat > "$WORK/reason_map.txt" <<'MAP'
NSPrivacyAccessedAPICategoryUserDefaults~UserDefaults~^_OBJC_CLASS_\$_NSUserDefaults$~AppStorage
NSPrivacyAccessedAPICategorySystemBootTime~systemUptime or mach_absolute_time~^_mach_absolute_time$~^systemUptime$
NSPrivacyAccessedAPICategoryFileTimestamp~file timestamps or stat~^_(NSFileCreationDate|NSFileModificationDate|NSURLCreationDateKey|NSURLContentModificationDateKey|NSURLContentAccessDateKey|NSURLAttributeModificationDateKey)$~^_(f|l)?stat(at)?$~^_f?getattrlist(bulk|at)?$~URLResourceValues.*(creationDate|contentModificationDate|contentAccessDate)
NSPrivacyAccessedAPICategoryDiskSpace~disk space~^_(NSURLVolumeAvailableCapacity[A-Za-z]*Key|NSURLVolumeTotalCapacityKey|NSFileSystemFreeSize|NSFileSystemSize)$~^_f?stat(v)?fs$~URLResourceValues.*volume[A-Za-z]*Capacity
NSPrivacyAccessedAPICategoryActiveKeyboards~active keyboards~^activeInputModes$
MAP
manifest_cats() { # manifest paths on stdin -> declared categories, one per line
  local f
  while IFS= read -r f; do
    [ -f "$f" ] && plutil -convert xml1 -o - "$f" 2>/dev/null | grep -oE 'NSPrivacyAccessedAPICategory[A-Za-z]+'
  done | sort -u
}
app_manifests() { # the app's own manifest and top-level resource bundles' (statically linked SDKs)
  [ -f "$APP/PrivacyInfo.xcprivacy" ] && printf '%s\n' "$APP/PrivacyInfo.xcprivacy"
  find "$APP" -mindepth 2 -maxdepth 2 -name PrivacyInfo.xcprivacy -path '*.bundle/PrivacyInfo.xcprivacy' 2>/dev/null
}
bundle_manifests() { find "$1" -maxdepth 2 -name PrivacyInfo.xcprivacy 2>/dev/null; }
PM="$APP/PrivacyInfo.xcprivacy"
if [ -f "$PM" ]; then
  DECLARED=$(printf '%s\n' "$PM" | manifest_cats | tr '\n' ' ')
  TRACK=$(plutil -extract NSPrivacyTracking raw -o - "$PM" 2>/dev/null)
  NDATA=$(plutil -convert xml1 -o - "$PM" 2>/dev/null | grep -c 'NSPrivacyCollectedDataType<')
  row PASS "PrivacyInfo.xcprivacy" "present; tracking=${TRACK:-unset}; collected data types=$NDATA; API categories: ${DECLARED:-none}"
fi
NBUNDLE=$(app_manifests | grep -c '\.bundle/PrivacyInfo.xcprivacy$')
[ "$NBUNDLE" -gt 0 ] && row INFO "resource-bundle manifests" "$NBUNDLE (their categories count for the app's own binaries)"
app_manifests | manifest_cats > "$WORK/declared_app.txt"
# Which binary uses which category.
: > "$WORK/reason_hits.tsv"
set -f   # patterns contain ? and *: no pathname expansion while splitting them
while IFS="$TAB" read -r idx owner rel; do
  while IFS='~' read -r cat label pats; do
    [ -n "$cat" ] || continue
    found=""
    OLDIFS="$IFS"; IFS='~'
    for pat in $pats; do
      if grep -qE "$pat" "$WORK/bin/$idx.imports" || grep -qE "$pat" "$WORK/bin/$idx.strings"; then found="$pat"; break; fi
    done
    IFS="$OLDIFS"
    [ -n "$found" ] && printf '%s\t%s\t%s\t%s\t%s\n' "$owner" "$cat" "$label" "$rel" "$found" >> "$WORK/reason_hits.tsv"
  done < "$WORK/reason_map.txt"
done < "$WORK/bins.tsv"
set +f
# Judge each owner against its own manifests.
cut -f1,2 "$WORK/reason_hits.tsv" | sort -u > "$WORK/reason_pairs.tsv"
NEED_APP=0
while IFS="$TAB" read -r owner cat; do
  [ -n "$cat" ] || continue
  label=$(awk -F'\t' -v o="$owner" -v c="$cat" '$1==o && $2==c {print $3; exit}' "$WORK/reason_hits.tsv")
  used=$(awk -F'\t' -v o="$owner" -v c="$cat" '$1==o && $2==c {print $4 " (" $5 ")"}' "$WORK/reason_hits.tsv" | head -3 | tr '\n' ';' | sed 's/;$//; s/;/; /g')
  case "$owner" in
    app) check="$cat"; app_manifests > "$WORK/mf.txt"; mname="the app's PrivacyInfo.xcprivacy or a top-level resource bundle's" ;;
    *.framework) check="$cat [$(basename "$owner")]"; bundle_manifests "$APP/$owner" > "$WORK/mf.txt"; mname="$owner/PrivacyInfo.xcprivacy" ;;
    *) check="$cat [$(basename "$owner")]"; { app_manifests; bundle_manifests "$APP/$owner"; } > "$WORK/mf.txt"; mname="the app's or $owner's manifest" ;;
  esac
  manifest_cats < "$WORK/mf.txt" > "$WORK/declared_cur.txt"
  if grep -qx "$cat" "$WORK/declared_cur.txt"; then
    row PASS "$check" "$label used in $used; declared"
  elif [ "$owner" != app ] && [ ! -s "$WORK/mf.txt" ] && grep -qx "$cat" "$WORK/declared_app.txt"; then
    row WARN "$check" "$label used in $used; $owner ships no privacy manifest and only the app declares it: prefer an SDK version that ships its own"
  else
    [ "$owner" = app ] && NEED_APP=1
    case "$owner" in
      *.framework) fix="update the SDK to a version that declares it, or add it to the framework's own manifest if it is yours" ;;
      *) fix="add it with an approved reason code" ;;
    esac
    row FAIL "$check" "$label used in $used but not declared in $mname: expect an ITMS-91053 email; $fix"
  fi
done < "$WORK/reason_pairs.tsv"
if [ ! -f "$PM" ]; then
  if [ "$NEED_APP" -eq 1 ]; then row FAIL "PrivacyInfo.xcprivacy" "missing, and the app's own binaries use required-reason APIs (rows above)"
  else row WARN "PrivacyInfo.xcprivacy" "missing: add one, even if it only declares no tracking and no collected data"; fi
fi
for fw in "$APP"/Frameworks/*.framework; do
  [ -d "$fw" ] || continue
  [ -n "$(bundle_manifests "$fw")" ] || row WARN "$(basename "$fw")" "embedded framework without its own PrivacyInfo.xcprivacy (third-party SDKs on Apple's list must ship one)"
done

# ------------------------------------------------------------ debug launch arguments
section "Debug launch arguments in Release binaries"
ARGS_TXT="$WORK/debug_args.txt"; : > "$ARGS_TXT"
[ -n "$DEBUG_ARGS" ] && printf '%s\n' "$DEBUG_ARGS" | tr ',' '\n' >> "$ARGS_TXT"
[ -n "$DEBUG_ARGS_FILE" ] && grep -v '^#' "$DEBUG_ARGS_FILE" >> "$ARGS_TXT"   # readability checked at startup
if [ -s "$SRC_FILES" ]; then
  # A dash-prefixed literal passed alone to a call (arguments.contains("-x"),
  # LaunchFlags.has("--x")) or used as an enum raw value (case x = "-x").
  tr '\n' '\0' < "$SRC_FILES" | xargs -0 grep -hoE '\("-{1,2}[A-Za-z][A-Za-z0-9_.-]*"\)|case [A-Za-z0-9_]+ *= *"-{1,2}[A-Za-z][A-Za-z0-9_.-]*"' 2>/dev/null \
    | grep -oE '"-{1,2}[A-Za-z][A-Za-z0-9_.-]*"' | tr -d '"' >> "$ARGS_TXT"
fi
sed -i '' -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^$/d' "$ARGS_TXT"
sort -u "$ARGS_TXT" -o "$ARGS_TXT"
if [ ! -s "$ARGS_TXT" ]; then
  row INFO "debug launch arguments" "none given: pass --debug-args, --debug-args-file or --src"
else
  # Optimized Swift keeps string literals of 15 UTF-8 bytes or fewer out of
  # the string table (they become instruction immediates), so 0 hits for a
  # short flag in a Swift app proves nothing.
  TOTAL=0; MISSED_SHORT=""; MISSED_LONG=""
  while IFS= read -r arg; do
    n=$(grep -cxF -- "$arg" "$WORK/strings.txt"); m=$(grep -cF -- "$arg" "$WORK/strings.txt")
    bytes=$(printf '%s' "$arg" | wc -c | tr -d ' ')
    TOTAL=$((TOTAL + m))
    if [ "$CANARY" -eq 1 ]; then
      printf '  %-30s %s hits\n' "$arg" "$m"
      if [ "$m" -eq 0 ]; then
        if [ "$SWIFT" -eq 1 ] && [ "$bytes" -le 15 ]; then MISSED_SHORT="$MISSED_SHORT $arg"; else MISSED_LONG="$MISSED_LONG $arg"; fi
      fi
    elif [ "$m" -gt 0 ]; then row FAIL "debug argument $arg" "$m string hits ($n exact): gate it behind #if DEBUG so Release cannot honor it"
    elif [ "$SWIFT" -eq 1 ] && [ "$bytes" -le 15 ]; then
      row WARN "debug argument $arg" "0 hits, but optimized Swift inlines string literals of 15 bytes or fewer as instruction immediates, so strings cannot see them: confirm in source that every read sits inside #if DEBUG"
    else row PASS "debug argument $arg" "not in any Mach-O"; fi
  done < "$ARGS_TXT"
  if [ "$CANARY" -eq 1 ]; then
    if [ -z "$MISSED_SHORT$MISSED_LONG" ]; then
      row PASS "canary" "every debug argument found ($TOTAL hits). This only vouches for Release if this build was optimized (-O): a -Onone build keeps short Swift literals that -O hides"
    else
      detail="not found:$MISSED_SHORT$MISSED_LONG."
      [ -n "$MISSED_LONG" ] && detail="$detail Wrong list or broken scan for$MISSED_LONG: a clean Release result for these proves nothing."
      [ -n "$MISSED_SHORT" ] && detail="$detail Swift literals of 15 bytes or fewer ($(echo $MISSED_SHORT)) are compiled into instructions when optimized: verify their #if DEBUG gate in source."
      row FAIL "canary" "$detail"
    fi
  fi
fi

# ------------------------------------------------------------ bundle contents
section "Bundle contents"
LINKED=$(grep -vE '^[[:space:]]*/(System|usr/lib)/|@rpath/libswift' "$WORK/links.txt" | awk '{print $1}' | sort -u | tr '\n' ' ')
row INFO "non-system linked libraries" "${LINKED:-none}"
SK=$(find "$APP" -iname '*.storekit' | wc -l | tr -d ' ')
[ "$SK" -gt 0 ] && row WARN ".storekit files" "$SK StoreKit configuration file(s) copied into the bundle: remove them from the app target"
XT=$(find "$APP" \( -name '*.xctest' -o -name 'XCTest.framework' -o -name 'libXCTestSwiftSupport.dylib' \) | wc -l | tr -d ' ')
[ "$XT" -gt 0 ] && row WARN "test code" "$XT XCTest bundle(s) or frameworks inside the app"
[ -f "$APP/Assets.car" ] || row WARN "Assets.car" "missing: no compiled asset catalog (icon?)"

# ------------------------------------------------------------ signing
section "Entitlements and signature"
codesign -d --entitlements - --xml "$APP" > "$WORK/ent.plist" 2>/dev/null || codesign -d --entitlements :- "$APP" > "$WORK/ent.plist" 2>/dev/null
if [ -s "$WORK/ent.plist" ]; then
  ENTKEYS=$(plutil -convert xml1 -o - "$WORK/ent.plist" 2>/dev/null | grep -oE '<key>[^<]+</key>' | sed -E 's#</?key>##g' | tr '\n' ' ' | sed 's/ *$//')
  row INFO "entitlements" "${ENTKEYS:-none}: every capability the listing or notes promise must be here"
  GTA=$(plutil -extract get-task-allow raw -o - "$WORK/ent.plist" 2>/dev/null)
  if [ "$GTA" = "true" ]; then
    if [ "$KIND" = "ipa" ]; then row FAIL "get-task-allow" "true in an .ipa: this is a development export, not an App Store one"
    else row WARN "get-task-allow" "true: normal for a development-signed archive (Xcode re-signs at export); check the exported .ipa"; fi
  else row PASS "get-task-allow" "${GTA:-absent}"; fi
  APS=$(plutil -extract aps-environment raw -o - "$WORK/ent.plist" 2>/dev/null)
  [ -n "$APS" ] && row INFO "aps-environment" "$APS: keep it only if the app uses push"
else
  row INFO "entitlements" "none embedded"
fi
SIGINFO=$(codesign -dvv "$APP" 2>&1)
if printf '%s' "$SIGINFO" | grep -q 'not signed at all'; then
  if [ "$KIND" = "ipa" ]; then row FAIL "codesign" "the .ipa is not signed"
  else row INFO "codesign" "unsigned build: signing checks only mean something on a device archive or .ipa"; fi
elif printf '%s' "$SIGINFO" | grep -q 'Signature=adhoc'; then
  row INFO "codesign" "ad-hoc signed (simulator or unsigned build): signing checks only mean something on a device archive or .ipa"
elif codesign --verify --deep --strict "$APP" 2>"$WORK/cs.err"; then
  row PASS "codesign --verify --deep --strict" "$(printf '%s' "$SIGINFO" | grep -E '^Authority=' | head -1)"
else
  row FAIL "codesign --verify --deep --strict" "$(head -2 "$WORK/cs.err" | tr '\n' ' ')"
fi
if [ -f "$APP/embedded.mobileprovision" ]; then
  security cms -D -i "$APP/embedded.mobileprovision" > "$WORK/profile.plist" 2>/dev/null
  PNAME=$(/usr/libexec/PlistBuddy -c 'Print Name' "$WORK/profile.plist" 2>/dev/null)
  PEXP=$(/usr/libexec/PlistBuddy -c 'Print ExpirationDate' "$WORK/profile.plist" 2>/dev/null)
  if /usr/libexec/PlistBuddy -c 'Print ProvisionedDevices' "$WORK/profile.plist" >/dev/null 2>&1; then
    if [ "$KIND" = "ipa" ]; then row FAIL "provisioning profile" "\"$PNAME\" lists devices: development or ad hoc, not App Store"
    else row INFO "provisioning profile" "\"$PNAME\" lists devices (development signing; Xcode re-signs at export)"; fi
  else
    row PASS "provisioning profile" "\"$PNAME\" has no device list (distribution); expires $PEXP"
  fi
else
  row INFO "provisioning profile" "none embedded (simulator build)"
fi

# ------------------------------------------------------------ summary
section "Summary"
for s in FAIL WARN INFO PASS; do
  n=$(awk -F'\t' -v s="$s" '$1==s' "$ROWS" | wc -l | tr -d ' ')
  [ "$n" -gt 0 ] && printf '  %s %s\n' "$n" "$s"
done
awk -F'\t' '$1=="FAIL"{printf "  FAIL  %s: %s\n", $2, $3}' "$ROWS"
grep -q "^FAIL" "$ROWS" && exit 1
exit 0
