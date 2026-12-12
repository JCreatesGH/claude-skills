#!/bin/bash
# Tests for scripts/inspect_app.sh against a synthetic app bundle.
# Builds tiny host Mach-Os with clang and swiftc (Xcode command-line tools), so
# no xcodebuild, simulator or signing identity is needed. Run:
#   bash tests/test_inspect_app.sh
set -o pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
INSPECT="$HERE/../scripts/inspect_app.sh"
T=$(mktemp -d "${TMPDIR:-/tmp}/inspect-test.XXXXXX") || exit 2
cleanup() { [ -n "$T" ] && [ -d "$T" ] && rm -rf -- "$T"; }
trap cleanup EXIT
FAILS=0; PASSES=0
expect() { # output-file regex description
  if grep -qE -e "$2" "$1"; then PASSES=$((PASSES + 1)); else echo "  not found: $3  /$2/"; FAILS=$((FAILS + 1)); fi
}
reject() {
  if grep -qE -e "$2" "$1"; then echo "  unexpected: $3  /$2/"; grep -E -e "$2" "$1" | sed 's/^/    > /'; FAILS=$((FAILS + 1)); else PASSES=$((PASSES + 1)); fi
}
expect_exit() { # actual expected description
  if [ "$1" -eq "$2" ]; then PASSES=$((PASSES + 1)); else echo "  exit $1, expected $2: $3"; FAILS=$((FAILS + 1)); fi
}
run_limited() { # seconds outfile args...: run the inspector, kill it if it hangs
  local secs="$1" out="$2"; shift 2
  bash "$INSPECT" "$@" > "$out" 2>&1 &
  local pid=$!
  ( sleep "$secs"; kill "$pid" 2>/dev/null ) > /dev/null 2>&1 &
  local dog=$!
  wait "$pid"; local rc=$?
  kill "$dog" 2>/dev/null; wait "$dog" 2>/dev/null
  return "$rc"
}

# ---- a fake app: camera key present, location key missing, privacy manifest
# ---- declares UserDefaults only, debug argument compiled in, .storekit copied
APP="$T/Fake.app"; mkdir -p "$APP" "$T/src"
cat > "$T/fake.m" <<'M'
#import <Foundation/Foundation.h>
#import <AVFoundation/AVFoundation.h>
#import <CoreLocation/CoreLocation.h>
#include <sys/stat.h>
#include <mach/mach_time.h>
int main(int argc, char **argv) {
  @autoreleasepool {
    struct stat st; stat("/", &st);
    uint64_t t = mach_absolute_time();
    NSUserDefaults *d = [NSUserDefaults standardUserDefaults];
    Class cam = [AVCaptureDevice class];
    Class loc = [CLLocationManager class];
    BOOL reset = [[[NSProcessInfo processInfo] arguments] containsObject:@"-uitest-reset"];
    NSLog(@"%@ %@ %@ %llu %d %d", d, cam, loc, t, reset, (int)st.st_mode);
  }
  return 0;
}
M
clang -fobjc-arc -framework Foundation -framework AVFoundation -framework CoreLocation "$T/fake.m" -o "$APP/Fake" 2> "$T/clang.err" \
  || { echo "clang failed (install the Xcode command-line tools):"; cat "$T/clang.err"; exit 2; }

write_plist() { # extra xml keys [bundle dir] [executable name]
cat > "${2:-$APP}/Info.plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>${3:-Fake}</string>
<key>CFBundleIdentifier</key><string>com.example.app</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>CFBundleVersion</key><string>1</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>MinimumOSVersion</key><string>17.0</string>
<key>UIDeviceFamily</key><array><integer>1</integer><integer>2</integer></array>
<key>CFBundleIcons</key><dict><key>CFBundlePrimaryIcon</key><dict><key>CFBundleIconName</key><string>AppIcon</string></dict></dict>
<key>NSCameraUsageDescription</key><string>Scan a receipt with the camera to fill in the amount.</string>
$1
</dict></plist>
P
}
write_manifest() { # categories... (into $APP/PrivacyInfo.xcprivacy, or $MANIFEST if set)
  {
    echo '<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
    echo '<plist version="1.0"><dict><key>NSPrivacyTracking</key><false/><key>NSPrivacyCollectedDataTypes</key><array/><key>NSPrivacyAccessedAPITypes</key><array>'
    for c in "$@"; do
      echo "<dict><key>NSPrivacyAccessedAPIType</key><string>$c</string><key>NSPrivacyAccessedAPITypeReasons</key><array><string>REPLACE_WITH_REASON_CODE</string></array></dict>"
    done
    echo '</array></dict></plist>'
  } > "${MANIFEST:-$APP/PrivacyInfo.xcprivacy}"
}
write_plist '<key>NSUserTrackingUsageDescription</key><string>Ads</string>'
write_manifest NSPrivacyAccessedAPICategoryUserDefaults
touch "$APP/Assets.car"
echo '{}' > "$APP/Config.storekit"
cat > "$T/src/App.swift" <<'S'
import Contacts
let reset = ProcessInfo.processInfo.arguments.contains("-uitest-reset")
let skip = LaunchFlags.has("--skipOnboarding")
enum Flag: String { case demo = "-demoData" }
let store = CNContactStore()
let dateFormat = "yyyy-MM-dd"   // not a launch argument
let offset = format("-1")         // not a launch argument (no letter after the dash)
S

echo "1. problem bundle with --src"
bash "$INSPECT" "$APP" --src "$T/src" > "$T/out1.txt" 2>&1; rc=$?
expect_exit $rc 1 "problem bundle should fail"
expect "$T/out1.txt" 'PASS +AVCaptureDevice: .*key present \(binary\)' "camera key present"
expect "$T/out1.txt" 'FAIL +CLLocationManager: .*none of \[NSLocationWhenInUseUsageDescription' "missing location key"
expect "$T/out1.txt" 'FAIL +CNContactStore: .*found in source .*App\.swift' "source-only contacts API"
expect "$T/out1.txt" 'FAIL +NSPrivacyAccessedAPICategoryFileTimestamp' "stat() undeclared"
expect "$T/out1.txt" 'FAIL +NSPrivacyAccessedAPICategorySystemBootTime' "mach_absolute_time undeclared"
expect "$T/out1.txt" 'PASS +NSPrivacyAccessedAPICategoryUserDefaults' "UserDefaults declared"
expect "$T/out1.txt" 'FAIL +debug argument -uitest-reset' "debug argument auto-collected from source and found"
expect "$T/out1.txt" 'PASS +debug argument --skipOnboarding' "accessor-style flag collected"
expect "$T/out1.txt" 'PASS +debug argument -demoData' "enum raw value flag collected"
reject "$T/out1.txt" 'debug argument -1|debug argument -MM' "non-flags not collected"
expect "$T/out1.txt" 'WARN +\.storekit files' "storekit file in bundle"
expect "$T/out1.txt" 'WARN +ITSAppUsesNonExemptEncryption' "encryption key missing"
expect "$T/out1.txt" 'WARN +NSUserTrackingUsageDescription: "Ads"' "too-short usage string"
expect "$T/out1.txt" 'WARN +NSUserTrackingUsageDescription: present but nothing requests tracking' "tracking key without ATT"
expect "$T/out1.txt" 'INFO +device family: includes iPad' "device family"

echo "2. explicit debug args, no source"
bash "$INSPECT" "$APP" --debug-args "-neverCompiledIn,-uitest-reset" > "$T/out2.txt" 2>&1
expect "$T/out2.txt" 'PASS +debug argument -neverCompiledIn' "absent argument passes"
expect "$T/out2.txt" 'FAIL +debug argument -uitest-reset' "present argument fails"

echo "3. canary mode"
bash "$INSPECT" "$APP" --canary --debug-args "-uitest-reset" > "$T/out3.txt" 2>&1
expect "$T/out3.txt" 'PASS +canary' "canary finds the argument in a debug-like build"
bash "$INSPECT" "$APP" --canary --debug-args "-notThere" > "$T/out4.txt" 2>&1
expect "$T/out4.txt" 'FAIL +canary' "canary with zero hits fails"

echo "4. ad-hoc signed with get-task-allow, as .app, .xcarchive and .ipa"
cat > "$T/ent.plist" <<'E'
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>get-task-allow</key><true/></dict></plist>
E
rm -f "$APP/Config.storekit"
if codesign -s - -f --entitlements "$T/ent.plist" "$APP" 2> "$T/cs.err"; then
  bash "$INSPECT" "$APP" > "$T/out5.txt" 2>&1
  expect "$T/out5.txt" 'WARN +get-task-allow: true' "get-task-allow warns on an .app"
  expect "$T/out5.txt" 'INFO +codesign: ad-hoc signed' "ad-hoc signature recognised"
  mkdir -p "$T/Fake.xcarchive/Products/Applications" "$T/ipa/Payload"
  cp -R "$APP" "$T/Fake.xcarchive/Products/Applications/"
  bash "$INSPECT" "$T/Fake.xcarchive" > "$T/out6.txt" 2>&1
  expect "$T/out6.txt" '^Inspecting archive: Fake\.app' "archive layout found"
  cp -R "$APP" "$T/ipa/Payload/"
  (cd "$T/ipa" && zip -qry "$T/Fake.ipa" Payload)
  bash "$INSPECT" "$T/Fake.ipa" > "$T/out7.txt" 2>&1
  expect "$T/out7.txt" '^Inspecting ipa: Fake\.app' "ipa unzipped"
  expect "$T/out7.txt" 'FAIL +get-task-allow: true in an \.ipa' "get-task-allow fails in an .ipa"
else
  echo "  codesign unavailable, skipped: $(head -1 "$T/cs.err")"
fi

echo "5. fixed bundle exits 0"
write_plist '<key>NSLocationWhenInUseUsageDescription</key><string>Shows your position on the tide map so you can pick the nearest beach.</string><key>ITSAppUsesNonExemptEncryption</key><false/>'
write_manifest NSPrivacyAccessedAPICategoryUserDefaults NSPrivacyAccessedAPICategoryFileTimestamp NSPrivacyAccessedAPICategorySystemBootTime
codesign --remove-signature "$APP" 2>/dev/null
bash "$INSPECT" "$APP" --debug-args "-neverCompiledIn" > "$T/out8.txt" 2>&1; rc=$?
expect_exit $rc 0 "fixed bundle should pass"
reject "$T/out8.txt" '^  FAIL' "no FAIL rows on the fixed bundle"
expect "$T/out8.txt" 'PASS +CLLocationManager' "location key now present"

echo "6. argument errors exit 2 instead of hanging or being ignored"
for flag in --src --debug-args --debug-args-file; do
  run_limited 10 "$T/out9.txt" "$APP" "$flag"; rc=$?
  expect_exit $rc 2 "$flag with no value"
  expect "$T/out9.txt" "$flag needs a value" "$flag error message"
done
run_limited 10 "$T/out10.txt" "$APP" --debug-args-file "$T/no-such-file.txt"; rc=$?
expect_exit $rc 2 "unreadable --debug-args-file"
expect "$T/out10.txt" 'cannot read .*no-such-file\.txt' "unreadable file named"

echo "7. required-reason APIs are judged per binary"
LIB="$T/Lib.app"; mkdir -p "$LIB/Frameworks/Foo.framework" "$LIB/Frameworks/Bar.framework" "$LIB/SDK.bundle"
printf '#include <sys/stat.h>\nint main(void) { struct stat st; return stat("/", &st); }\n' > "$T/main2.c"
printf '#import <Foundation/Foundation.h>\nNSString *FooRead(void) { return [[NSUserDefaults standardUserDefaults] stringForKey:@"k"]; }\n' > "$T/foo.m"
printf '#include <mach/mach_time.h>\nunsigned long long BarNow(void) { return mach_absolute_time(); }\n' > "$T/bar.c"
clang "$T/main2.c" -o "$LIB/Lib" 2>> "$T/clang.err" \
  && clang -fobjc-arc -dynamiclib -framework Foundation "$T/foo.m" -o "$LIB/Frameworks/Foo.framework/Foo" 2>> "$T/clang.err" \
  && clang -dynamiclib "$T/bar.c" -o "$LIB/Frameworks/Bar.framework/Bar" 2>> "$T/clang.err" \
  || { echo "clang failed:"; cat "$T/clang.err"; exit 2; }
write_plist '<key>ITSAppUsesNonExemptEncryption</key><false/>' "$LIB" Lib
touch "$LIB/Assets.car"
MANIFEST="$LIB/PrivacyInfo.xcprivacy" write_manifest                                         # the app declares nothing itself
MANIFEST="$LIB/SDK.bundle/PrivacyInfo.xcprivacy" write_manifest NSPrivacyAccessedAPICategoryFileTimestamp   # a static SDK's bundle
MANIFEST="$LIB/Frameworks/Foo.framework/PrivacyInfo.xcprivacy" write_manifest NSPrivacyAccessedAPICategoryUserDefaults
MANIFEST="$LIB/Frameworks/Bar.framework/PrivacyInfo.xcprivacy" write_manifest NSPrivacyAccessedAPICategoryUserDefaults
bash "$INSPECT" "$LIB" > "$T/out11.txt" 2>&1; rc=$?
expect_exit $rc 1 "a framework that under-declares fails"
reject "$T/out11.txt" 'FAIL +NSPrivacyAccessedAPICategoryUserDefaults' "a framework declaring its own UserDefaults use is not blamed on the app"
expect "$T/out11.txt" 'PASS +NSPrivacyAccessedAPICategoryUserDefaults \[Foo\.framework\]: UserDefaults used in Frameworks/Foo\.framework/Foo' "framework judged against its own manifest"
expect "$T/out11.txt" 'PASS +NSPrivacyAccessedAPICategoryFileTimestamp: .*used in Lib ' "resource-bundle manifest counts for the app's binary"
expect "$T/out11.txt" 'FAIL +NSPrivacyAccessedAPICategorySystemBootTime \[Bar\.framework\]: .*Frameworks/Bar\.framework/Bar .*not declared in Frameworks/Bar\.framework/PrivacyInfo\.xcprivacy' "owning binary named"
rm -rf "$LIB/Frameworks/Bar.framework"
bash "$INSPECT" "$LIB" > "$T/out12.txt" 2>&1; rc=$?
expect_exit $rc 0 "every binary covered by its own manifest"
reject "$T/out12.txt" '^  FAIL' "no FAIL rows once Bar is gone"

echo "8. optimized Swift hides short flag literals"
SW="$T/Swift.app"; mkdir -p "$SW"
cat > "$T/flags.swift" <<'S'
let args = CommandLine.arguments
if args.contains("-resetSave") { print("reset") }                // 10 bytes: an immediate under -O
if args.contains("--uitest-reset-all-data") { print("reset all") } // 23 bytes: stays in the string table
S
if xcrun swiftc -O "$T/flags.swift" -o "$SW/Flags" 2> "$T/swiftc.err"; then
  write_plist '<key>ITSAppUsesNonExemptEncryption</key><false/>' "$SW" Flags
  bash "$INSPECT" "$SW" --debug-args "-resetSave,--uitest-reset-all-data" > "$T/out13.txt" 2>&1
  reject "$T/out13.txt" 'PASS +debug argument -resetSave' "an ungated short flag in -O Swift must not PASS"
  expect "$T/out13.txt" 'WARN +debug argument -resetSave: 0 hits, but optimized Swift' "short flag is WARN"
  expect "$T/out13.txt" 'FAIL +debug argument --uitest-reset-all-data' "long flag still found"
  bash "$INSPECT" "$SW" --canary --debug-args "-resetSave,--uitest-reset-all-data" > "$T/out14.txt" 2>&1
  expect "$T/out14.txt" 'FAIL +canary: not found: -resetSave\..*15 bytes or fewer' "canary fails when any flag is missed"
  xcrun swiftc -Onone "$T/flags.swift" -o "$SW/Flags" 2>> "$T/swiftc.err"
  bash "$INSPECT" "$SW" --canary --debug-args "-resetSave,--uitest-reset-all-data" > "$T/out15.txt" 2>&1
  expect "$T/out15.txt" 'PASS +canary: every debug argument found' "-Onone keeps short literals, canary passes"
else
  echo "  swiftc unavailable, skipped: $(head -1 "$T/swiftc.err")"
fi

echo
echo "inspect_app tests: $PASSES passed, $FAILS failed"
[ "$FAILS" -eq 0 ]
