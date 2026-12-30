# ACP LAN · Android

[Pair with your PC](../../docs/setup/android-lan.md) · [Инструкция на русском](../../docs/setup/android-lan.ru.md) · [Protocol checks](#check-the-desktop-protocol)

An experimental foreground controller for **one test report on your own PC**.
A fixed address and a live dispatcher are optional. The PC shares an ID
for a limited time. The app can read it, request approval, run the counter
read or cancel a prepared task, depending on the PC's current grant.

<p align="center">
  <img src="../../docs/setup/images/android-lan/welcome-en.png" width="30%" alt="Create a phone key">
  <img src="../../docs/setup/images/android-lan/unknown-en.png" width="30%" alt="Recover the original ID">
  <img src="../../docs/setup/images/android-lan/saved-en.png" width="30%" alt="Last verified counts and their age">
</p>

**Development branch `feature/dynamic-mesh`.** These are Robolectric renders
with synthetic data. JVM tests and package checks do not establish device
compatibility. No release APK is distributed here.

## Build locally

Run from `clients/android-lan`. This is a standalone Android project.
Use JDK 21 on `PATH`, Gradle 9.5.0, [Android Gradle Plugin 9.3.1](https://developer.android.com/build/releases/agp-9-3-0-release-notes),
[SDK Platform 37](https://developer.android.com/about/versions/17/setup-sdk),
Build Tools 36.0.0 and SDK command-line tools. Set `ANDROID_HOME` to your
SDK. Minimum Android API 29, target 37. Use the Gradle installation on your
machine. The first run needs the build and Robolectric dependencies.

```console
gradle :testDebugUnitTest :lintDebug :assembleDebug
gradle :assembleRelease
python check_apk.py --debug build/outputs/apk/debug/ACP-LAN-debug.apk
python check_apk.py build/outputs/apk/release/ACP-LAN-release-unsigned.apk
```

The Python checks need `apkanalyzer` on `PATH` or under
`ANDROID_HOME/cmdline-tools/latest/bin`. They inspect the manifest and
bytecode without installing the app. The debug APK is for a dedicated
device only. The release build uses R8 and is unsigned. Both checks reject
test code in the app. The release check also rejects the unused EST package.
Lint reports the custom peer certificate check and a trust manager in that
library. Neither warning is suppressed.

To render the guide images from the real views, run the following command.
The PNGs in `build/panel-previews/testDebugUnitTest/` use a synthetic report.
The guides use `guide-*.png`, `times-ok-*.png` and `times-lost-*.png`.

```console
gradle -PrenderPanels=true :testDebugUnitTest --tests "*PanelTest.guideRecovery*" --tests "*PanelTest.readStages*"
```

## Check the desktop protocol

Use the repository's Python 3.12 development environment, with the package
and test dependencies installed from this checkout. `check_reports.py`
compares the Python encoder and Java reader. The next two programs require
a local directory `JARS` containing the three Gradle dependencies
`bcpkix-jdk18on-1.87.jar`, `bcprov-jdk18on-1.87.jar` and
`bcutil-jdk18on-1.87.jar`. The driver checks their SHA-256 digests.

```console
python check_reports.py
python check_link.py --jars JARS
python check_recovery.py --jars JARS
```

To time the read-only path with the same dependencies, choose a new JSON
file in a private directory. The [loopback study](../../docs/setup/radio-records.md#time-the-local-exchange)
runs a JVM client and a temporary PC profile on the same host. It includes
discovery loss, an interrupted connection and a dropped reply. It never
runs a task. The driver checks discovery counts, completed stages and
application bytes in each direction on both sides. It prints the client's
`client_ms`, `client_sent` and `client_read` separately. The output file uses
just the PC's observation windows and byte totals. Allow about a minute
with default settings.

```console
python study_lan.py --jars JARS --out "$HOME/lan-trial.json"
```

For the full activity test, replace `SDK_JAR_DIR` with the directory
containing Robolectric's API 37 instrumented Android JAR. After a successful
unit test, look for `android-all-instrumented-17-*.jar` in the matching
version directory under `~/.m2/repository/org/robolectric/android-all-instrumented/`.
Use the current local build's classpath. Regenerate it after changes or
moving the checkout.

```console
gradle :writeDesktopClasspath
python check_ui.py --robolectric-dir SDK_JAR_DIR
```

The UI check runs three scenarios in separate temporary profiles. It opens
the real [read stages](../../docs/setup/android-lan.md#where-did-the-read-stop)
after a manual read and checks that confirmed actions, process restarts and
permission loss do not expose old measurements. Pass
`--scenario recovery`, `--scenario access` or `--scenario move` to select one.

- **Recovery** runs two JVM processes. The first goes through the picker
  and confirmation UI, then loses the response to an accepted action.
  The second loads the encrypted copy at a different address, reconciles
  the original ID and loses access. The PC queues the original result, loses
  the storage receipt and verifies the retry. Expect one source read and one
  dispatcher record.
- **Access** checks the fingerprint before pairing, read-only screens for
  legacy and current PCs, and the precise actions offered for each grant.
  It advances the phone's clock past expiry with a dialog open, replaces a
  grant for the same ID, declines a cancellation, accepts a second one,
  and checks refusal and approval on the PC. Finally the phone loses LAN
  permission with a dialog open. Expect three IDs, one cancellation, one
  approved read and one unchanged task.
- **Move** keeps one activity, one grant and the PC's listener running.
  The phone changes address before a confirmed action can send anything.
  The second change comes after the PC commits the result, before the
  phone accepts the reply. Each time, the PC loses its interface and
  regains it at a different address. The phone must wait for its own
  network update, then for a tap. Expect four discovery sockets, four
  TLS connections across three address pairs, one source read and one
  dispatcher record after a lost receipt. The verified request order is
  `SHOW → SHOW → RUN → SHOW`.

UDP and TLS use loopback only. The driver checks the selected Wi-Fi at
each transport checkpoint. It substitutes loopback addresses and socket
binding. Wi-Fi events, the document provider and Keystore are simulated. No live dispatcher, account or model is needed.
The special drivers are excluded from the application.

## Check Android Keystore on a disposable device

This separate build has **no launcher or network permissions**. Both
packages are test-only. It uses the actual app's key and file classes in
a separate application ID. Building the APKs alone does not run the test.

```console
gradle -PkeyCheck=true :assembleKeyCheck :assembleKeyCheckAndroidTest :lintKeyCheck
python check_key_apks.py build/outputs/apk/keyCheck/ACP-LAN-keyCheck.apk build/outputs/apk/androidTest/keyCheck/ACP-LAN-keyCheck-androidTest.apk
```

Only on an authorized, disposable device or emulator, replace `SERIAL`
with its exact [ADB serial](https://developer.android.com/tools/adb). Check
that neither test package is already installed. Use fresh packages and the
same debug signing key for both. Do not point the runner at the normal app.

```console
adb -s SERIAL install -t build/outputs/apk/keyCheck/ACP-LAN-keyCheck.apk
adb -s SERIAL install -t build/outputs/apk/androidTest/keyCheck/ACP-LAN-keyCheck-androidTest.apk
adb -s SERIAL shell am instrument -w io.github.lujker.acpgw.lan.keycheck.test/io.github.lujker.acpgw.lan.KeyCheck
```

The [instrumentation](https://developer.android.com/studio/test/command-line)
must report `ACP_KEYCHECK PASS`. Missing output, a failure stage, or success
of the install command alone is insufficient. The probe checks package
identity and empty storage before creating its test profile. It exercises
non-exportable signing and storage keys, both TLS signing modes, the imported
discovery key, an authenticated record, a modified in-memory copy, reopening
and removal. The same journal implementation flushes its parent directory
after replacement and deletion. This check passed on an isolated Android 12
AOSP test device (API 31 emulator). It does not simulate power loss or a
TLS handshake over Wi-Fi.

## Check the saved screen across process loss

The opt-in `screenCheck` target has a different application ID, no network
permissions, one non-exported activity and no launcher. It uses the app's
actual `MainActivity`, Android Keystore and local journal. The test models a
previous pairing and writes only the disposable example generated below.
Use an empty, authorized emulator and keep the normal app, key check and
screen check separate. Select only one check per Gradle invocation.

On Windows or Linux, `screen_sample.py` prepares a fresh report on a
temporary PC profile, reads the test file and compares the PC's journal
with that result. The sample contains a new task ID and two fixed-size
read-only v1 observations. It contains no grants or pairing material.
Use only these generated samples, never a real report or credentials.

```console
gradle -PscreenCheck=true :assembleScreenCheck :assembleScreenCheckAndroidTest :lintScreenCheck
python check_key_apks.py --screen build/outputs/apk/screenCheck/ACP-LAN-screenCheck.apk build/outputs/apk/androidTest/screenCheck/ACP-LAN-screenCheck-androidTest.apk
python screen_sample.py PATH_TO_NEW_SAMPLE
```

Set `PATH_TO_NEW_SAMPLE` to a new file outside the checkout. The generator
refuses to overwrite it. Replace `SERIAL` with the disposable emulator's
serial and `SAMPLE_HEX`
with the same 312 lower-case hexadecimal characters from the new file in
both [instrumentation calls](https://developer.android.com/studio/test/command-line).
Check for the exact pass message and `INSTRUMENTATION_CODE: -1` each time.

```console
adb -s SERIAL install -t --no-streaming build/outputs/apk/screenCheck/ACP-LAN-screenCheck.apk
adb -s SERIAL install -t --no-streaming build/outputs/apk/androidTest/screenCheck/ACP-LAN-screenCheck-androidTest.apk
adb -s SERIAL shell am instrument -w -r -e step seed -e sample SAMPLE_HEX io.github.lujker.acpgw.lan.screencheck.test/io.github.lujker.acpgw.lan.ScreenCheck
adb -s SERIAL shell am instrument -w -r -e step reopen -e sample SAMPLE_HEX io.github.lujker.acpgw.lan.screencheck.test/io.github.lujker.acpgw.lan.ScreenCheck
```

1. Expect `ACP_SCREENCHECK PASS seed`. The app shows a prepared task with
   no counters. The test saves the result under the same ID before exit.
2. Within an hour, expect `ACP_SCREENCHECK PASS reopen`. A new process
   reads the encrypted result. The app must show the same ID, counts
   47/1/2, a saved copy at least two minutes old and no available actions.
   The probe sets back the observation timestamp, leaving the device clock
   unchanged. It removes its matching test profile after success.

Stop on a failure or a missing marker. The seed step refuses a nonempty profile. If
testing two PCs, complete both calls for the first sample before starting
the other. This is a storage and screen check. It uses no Wi-Fi radio,
multicast or live PC connection. Test those separately below.

## Check local features and battery readings

The optional [study tool](../../docs/setup/radio-study.md) ([по-русски](../../docs/setup/radio-study.ru.md))
has an independent application ID, no permissions, a single launcher
activity and no release variant. It reads device declarations and two
user-selected battery readings. It cannot pair, scan, control a radio or
open a controller profile. It has no telemetry. A new process starts
without a pending sample.

Before starting an interval, **Check Bluetooth and show summary** adds a
[planner line](../../docs/setup/radio-study.md#check-bluetooth-on-the-phone)
with the four declarations, Bluetooth power and two advertising flags.
On API 29–30 only the declarations are read. The check never scans or
advertises. Leaving the screen discards the summary and any late result.

For a completed, measurable interval of up to a day, **Show nWh and ms**
includes a selectable line for the [offline field notebook](../../docs/setup/radio-records.md#transfer-an-android-interval).
The operator can copy the readings, elapsed milliseconds, difference and
saver flag. The app does not read the clipboard, export a file or send data.

Build from `clients/android-lan` using the tools listed above. The module
is included only when `-PradioStudy=true` is set. Use the same switch
when listing available tasks.

```console
gradle -PradioStudy=true :radio-study:testDebugUnitTest :radio-study:lintDebug :radio-study:assembleDebug :radio-study:assembleDebugAndroidTest
python check_key_apks.py --radio radio-study/build/outputs/apk/debug/radio-study-debug.apk radio-study/build/outputs/apk/androidTest/debug/radio-study-debug-androidTest.apk
```

Use a dedicated test device with neither package installed. Replace
`SERIAL` with that device's serial. For manual observation install only
the first APK and open **ACP · Link study**. For the optional UI smoke
test install both. Finish any manual measurement first. Instrumentation
starts a new process and uses disposable readings.

```console
adb -s SERIAL install -t --no-streaming radio-study/build/outputs/apk/debug/radio-study-debug.apk
adb -s SERIAL install -t --no-streaming radio-study/build/outputs/apk/androidTest/debug/radio-study-debug-androidTest.apk
adb -s SERIAL shell am instrument -w -r io.github.lujker.acpgw.radiostudy.test/io.github.lujker.acpgw.radiostudy.VerifyMeter
```

Require both `ACP_RADIOSTUDY PASS` and `INSTRUMENTATION_CODE: -1`. The
check covers the four local rows, taking two readings and resetting the
screen. It does not evaluate radio performance or the accuracy of the
device's energy counter. Do not use a charging USB connection for power
comparisons.

To reproduce the guide images with fixed example data, run
`gradle -PradioStudy=true -PrenderPanels=true :radio-study:testDebugUnitTest --tests "*RadioActivityTest.screens*"`.
Find the PNG files under `radio-study/build/panel-previews/testDebugUnitTest/`.

## Device acceptance checklist

Use a clean test profile and your locally built debug APK on a dedicated
phone. Do not replace an existing installation. Follow the [pairing guide](../../docs/setup/android-lan.md)
with a Windows PC and again with Linux. Record the OS versions, outcome
and stage without private keys or actual IDs. Report emulator and physical
results separately.

| Trial | Expected result |
| --- | --- |
| First pairing | Full fingerprints match both screens. A wrong suffix or another phone's pair file fails. |
| API 37 consent | Denial keeps cached data. Granting access does not contact the PC. Revocation closes controls. |
| Network change | A new address on the same subnet works on the next request. A different subnet needs explicit editing. No cellular fallback. |
| Interrupted action | Stop the connection before and after acceptance. Reopen after process loss. Verify the same ID before attempting any further action. |
| Expiry or withdrawal | No new action is possible from a saved copy. Reopening for reading does not renew run or cancel permission. |
| Reconnection | Match all three counters and one ID on the phone and PC. Check publication and receipt separately on the PC. |
