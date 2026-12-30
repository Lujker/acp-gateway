"""Verify one isolated instrumentation pair without installing either APK."""

import argparse
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from check_apk import APP, NS, manifest, require, verify_launcher

TARGET = APP + ".keycheck"
RUNNER = APP + ".KeyCheck"
RADIO = "io.github.lujker.acpgw.radiostudy"
METER = RADIO + ".VerifyMeter"


def identity(screen, radio):
    require(not (screen and radio), "Select one probe")
    if radio:
        return RADIO, METER
    if screen:
        return APP + ".screencheck", APP + ".ScreenCheck"
    return TARGET, RUNNER


def check(root, *, runner, screen=False, radio=False):
    target, expected_runner = identity(screen, radio)
    name = target + ".test" if runner else target
    require(root.tag == "manifest" and root.get("package") == name, "Wrong probe package")
    require(root.get(NS + "sharedUserId") is None, "Unexpected shared UID")
    expected = {"uses-sdk": 1, "application": 1}
    if runner:
        expected["instrumentation"] = 1
    require(Counter(child.tag for child in root) == expected, "Unexpected declarations")
    sdk = root.find("uses-sdk")
    require(sdk.get(NS + "minSdkVersion") == "29", "Unexpected minimum SDK")
    require(sdk.get(NS + "targetSdkVersion") == "37", "Unexpected target SDK")
    app = root.find("application")
    require(app.get(NS + "process") is None, "Unexpected probe process")
    if radio and not runner:
        require(app.get(NS + "dataExtractionRules"), "Missing device transfer rules")
        verify_launcher(app, RADIO + ".RadioActivity")
    elif screen and not runner:
        require([node.tag for node in app] == ["activity"], "Expected one private screen")
        main = app[0]
        require(main.get(NS + "process") is None, "Unexpected activity process")
        require(main.get(NS + "name") == APP + ".MainActivity", "Unexpected screen")
        require(main.get(NS + "exported") == "false" and len(main) == 0, "External route")
        require(main.get(NS + "excludeFromRecents") == "true", "Visible in recent tasks")
    else:
        require(len(app) == 0, "A probe must not expose any components")
    for option in ("debuggable", "testOnly"):
        require(app.get(NS + option) == "true", f"Missing {option}")
    for option in ("allowBackup", "fullBackupContent", "usesCleartextTraffic"):
        require(app.get(NS + option) == "false", f"Unexpected {option}")
    if runner:
        test = root.find("instrumentation")
        require(test.get(NS + "targetPackage") == target, "Wrong instrumentation target")
        require(test.get(NS + "name") == expected_runner, "Wrong runner class")
        require(test.get(NS + "targetProcesses") is None, "Unexpected target processes")
    else:
        require(
            app.get(NS + "name") == (RADIO + ".Study" if radio else APP + ".GatewayApplication"),
            "Wrong target class",
        )


def inspect(path, *, runner, screen=False, radio=False):
    check(manifest(path), runner=runner, screen=screen, radio=radio)
    with ZipFile(path) as archive:
        require(archive.testzip() is None, "Invalid APK entry")
        dex = [entry for entry in archive.namelist() if entry.endswith(".dex")]
        require(dex, "No bytecode")
        names = {RUNNER, APP + ".ScreenCheck", METER}
        markers = {name: ("L" + name.replace(".", "/") + ";").encode("ascii") for name in names}
        present = set()
        for entry in dex:
            classes = archive.read(entry)
            if radio:
                for forbidden in (
                    b"Lio/github/lujker/acpgw/lan/",
                    b"Lorg/bouncycastle/",
                    b"Lkotlin/",
                    b"Lorg/robolectric/",
                ):
                    require(forbidden not in classes, "Unexpected dependency in the meter")
            else:
                require(
                    b"Lio/github/lujker/acpgw/radiostudy/" not in classes,
                    "Unexpected meter code",
                )
            present.update(name for name, marker in markers.items() if marker in classes)
        expected = {identity(screen, radio)[1]} if runner else set()
        require(present == expected, "Missing or misplaced probe code")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("runner", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--screen", action="store_true", help="Expect the private screen probe")
    mode.add_argument("--radio", action="store_true", help="Expect the local meter with launcher")
    args = parser.parse_args()
    for path, is_runner in ((args.target, False), (args.runner, True)):
        inspect(
            path.resolve(strict=True),
            runner=is_runner,
            screen=args.screen,
            radio=args.radio,
        )
    components = "one private activity" if args.screen else "no app components"
    if args.radio:
        components = "one study launcher"
    print(f"OK: 2 test-only packages, dedicated target, no permissions, {components}")


if __name__ == "__main__":
    main()
