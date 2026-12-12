# Usage-description and required-reason API map

`inspect_app.sh` carries both tables below and applies them to the built product (binary
imports and strings, plus your source with `--src`; `NWBrowser` is matched in source only).
This file is for reading the results and for grepping a source tree by hand.

## API to Info.plist usage key

Every row: if the code can reach the API, the **built** Info.plist needs one of the keys, or
the app is terminated the moment the permission is requested. Check the product, not the
project: `plutil -p <App.app>/Info.plist | grep UsageDescription`.

| Source grep | Key (any of) | Notes |
|---|---|---|
| `AVCaptureDevice` | `NSCameraUsageDescription`, `NSMicrophoneUsageDescription` | which one depends on the media type you capture |
| `UIImagePickerController` | `NSCameraUsageDescription` | needed for the `.camera` source. Simulators have no camera, so the fallback path hides the crash |
| `UIImageWriteToSavedPhotosAlbum` | `NSPhotoLibraryAddUsageDescription` | saving only |
| `PHPhotoLibrary` | `NSPhotoLibraryUsageDescription` or `...AddUsageDescription` | full library access |
| `PhotosPicker`, `PHPickerViewController` | none | runs out of process |
| `CLLocationManager` | `NSLocationWhenInUseUsageDescription` (plus `NSLocationAlwaysAndWhenInUseUsageDescription` for Always) | |
| `AVAudioRecorder`, `requestRecordPermission` | `NSMicrophoneUsageDescription` | |
| `SFSpeechRecognizer` | `NSSpeechRecognitionUsageDescription` | plus the microphone key for live audio |
| `CNContactStore` | `NSContactsUsageDescription` | `CNContactPickerViewController` needs none |
| `EKEventStore` | `NSCalendarsFullAccessUsageDescription`, `NSCalendarsWriteOnlyAccessUsageDescription`, `NSRemindersFullAccessUsageDescription` (iOS 17+), older `NSCalendarsUsageDescription` / `NSRemindersUsageDescription` | |
| `HKHealthStore` | `NSHealthShareUsageDescription`, `NSHealthUpdateUsageDescription` | plus the HealthKit entitlement |
| `CBCentralManager`, `CBPeripheralManager` | `NSBluetoothAlwaysUsageDescription` | |
| `CMMotionActivityManager`, `CMPedometer` | `NSMotionUsageDescription` | |
| `LAContext` | `NSFaceIDUsageDescription` | without it Face ID fails at runtime |
| `ATTrackingManager` | `NSUserTrackingUsageDescription` | also declare tracking in App Privacy |
| `MPMediaLibrary`, `MPMediaQuery` | `NSAppleMusicUsageDescription` | |
| `HMHomeManager` | `NSHomeKitUsageDescription` | |
| `NFCNDEFReaderSession`, `NFCTagReaderSession` | `NFCReaderUsageDescription` | |
| `INPreferences.requestSiriAuthorization` | `NSSiriUsageDescription` | |
| `NWBrowser`, `NSNetServiceBrowser`, Bonjour | `NSLocalNetworkUsageDescription` (+ `NSBonjourServices`) | |

One-liner for a source tree (quote the path: folder names with spaces split unquoted loops):

```bash
grep -rnE 'AVCaptureDevice|UIImagePickerController|UIImageWriteToSavedPhotosAlbum|PHPhotoLibrary|CLLocationManager|AVAudioRecorder|requestRecordPermission|SFSpeechRecognizer|CNContactStore|EKEventStore|HKHealthStore|CB(Central|Peripheral)Manager|CMMotionActivityManager|CMPedometer|LAContext|ATTrackingManager|MPMedia(Library|Query)|HMHomeManager|NFC(NDEF|Tag)ReaderSession|INPreferences|NWBrowser|NSNetServiceBrowser' \
  --include='*.swift' --include='*.m' --include='*.mm' "$SRC"
```

Write the string as a full sentence about what the app does with the access ("Scan a receipt
with the camera to fill in the amount."). The inspector warns on strings under 15 characters
or containing placeholder words.

## Required-reason APIs (PrivacyInfo.xcprivacy)

If a binary uses one of these, the privacy manifest that covers it must list the category
with a reason code that is true for your use. Otherwise App Store Connect sends an ITMS-91053
email after upload. `inspect_app.sh` matches imported symbols (`nm -u`) and selector strings
per binary: a framework in `Frameworks/` against its own manifest; the app's executable and
extensions against the app's `PrivacyInfo.xcprivacy` plus any `*.bundle/PrivacyInfo.xcprivacy`
at the top of the app (where statically linked SDKs ship theirs). A static SDK's calls land in
the app's executable, so the tool cannot tell them from your own code: if a FAIL names the app
binary, check whether the call is yours or the SDK's before adding a reason.

| Category | Symbols the inspector looks for | Common reason codes |
|---|---|---|
| `NSPrivacyAccessedAPICategoryUserDefaults` | `NSUserDefaults` class, SwiftUI `AppStorage` | `CA92.1` app's own defaults |
| `NSPrivacyAccessedAPICategorySystemBootTime` | `mach_absolute_time`, `systemUptime` | `35F9.1` elapsed time inside the app |
| `NSPrivacyAccessedAPICategoryFileTimestamp` | `NSFileCreationDate`, `NSFileModificationDate`, `NSURLCreationDateKey`, `NSURLContentModificationDateKey`, `stat`, `fstat`, `lstat`, `getattrlist` | `C617.1` files in the app container, `DDA9.1` shown to the user, `3B52.1` user-chosen files |
| `NSPrivacyAccessedAPICategoryDiskSpace` | `NSURLVolumeAvailableCapacity...Key`, `NSFileSystemFreeSize`, `statfs`, `statvfs` | `E174.1` check space before writing, `85F4.1` shown to the user |
| `NSPrivacyAccessedAPICategoryActiveKeyboards` | `activeInputModes` | `54BD.1` adapt UI to the active keyboard |

Pick reasons from Apple's "Describing use of required reason API" page; the codes above are
the common ones, not a complete list. Some teams also declare `35F9.1` for
`CACurrentMediaTime`, which reads the same clock; the inspector does not flag it.

Embedded third-party frameworks need their own `PrivacyInfo.xcprivacy` (and a signature for
SDKs on Apple's list). The inspector warns for every framework in `Frameworks/` without one, and
when such a framework uses a category that only the app's manifest declares.

## Debug launch arguments

Route every launch-argument read through one accessor that returns nothing unless `DEBUG` is
set, so a Release build cannot be put into a staged state:

```swift
enum LaunchFlags {
    static func has(_ flag: String) -> Bool {
        #if DEBUG
        return ProcessInfo.processInfo.arguments.contains(flag)
        #else
        return false
        #endif
    }
}
```

Then `inspect_app.sh --src <root>` collects every `arguments.contains("-x")` literal and expects
zero hits in the Release binaries. Two limits:

- **The canary must run on an optimized build.** Build with the `#if DEBUG` gate temporarily
  removed in the Release configuration, or a Debug build with `SWIFT_OPTIMIZATION_LEVEL=-O`, and
  run `--canary`: it FAILs unless every flag is found. A plain Debug build (`-Onone`) keeps
  literals that `-O` hides, so it proves nothing about Release.
- **Short Swift literals are invisible.** Under `-O`, Swift stores string literals of 15 UTF-8
  bytes or fewer (`-resetSave`) as instruction immediates (`mov`/`movk`), never in the string
  table, so `strings` cannot see them whether or not they are gated. In a Swift app the
  inspector reports a 0-hit short flag as WARN, and the canary lists it as not found. Verify
  those flags in source: every read sits inside `#if DEBUG`. Flags of 16 bytes or more
  (`--skipOnboarding`) stay in the string table and are checked reliably.
