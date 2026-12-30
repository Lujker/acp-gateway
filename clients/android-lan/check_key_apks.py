"""Verify one isolated instrumentation pair without installing either APK."""

import argparse
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from check_apk import APP, NS, manifest, require

TARGET = APP + ".keycheck"
RUNNER = APP + ".KeyCheck"


def check(root, *, runner, screen=False):
    target = APP + ".screencheck" if screen else TARGET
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
    if screen and not runner:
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
        require(
            test.get(NS + "name") == (APP + ".ScreenCheck" if screen else RUNNER),
            "Wrong runner class",
        )
        require(test.get(NS + "targetProcesses") is None, "Unexpected target processes")
    else:
        require(app.get(NS + "name") == APP + ".GatewayApplication", "Wrong target class")


def inspect(path, *, runner, screen=False):
    check(manifest(path), runner=runner, screen=screen)
    with ZipFile(path) as archive:
        require(archive.testzip() is None, "Invalid APK entry")
        dex = [entry for entry in archive.namelist() if entry.endswith(".dex")]
        require(dex, "No bytecode")
        names = {RUNNER, APP + ".ScreenCheck"}
        markers = {name: ("L" + name.replace(".", "/") + ";").encode("ascii") for name in names}
        present = set()
        for entry in dex:
            classes = archive.read(entry)
            present.update(name for name, marker in markers.items() if marker in classes)
        expected = {APP + ".ScreenCheck" if screen else RUNNER} if runner else set()
        require(present == expected, "Missing or misplaced probe code")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("runner", type=Path)
    parser.add_argument("--screen", action="store_true", help="Expect the private screen probe")
    args = parser.parse_args()
    inspect(args.target.resolve(strict=True), runner=False, screen=args.screen)
    inspect(args.runner.resolve(strict=True), runner=True, screen=args.screen)
    components = "one private activity" if args.screen else "no app components"
    print(f"OK: 2 test-only packages, dedicated target, no permissions, {components}")


if __name__ == "__main__":
    main()
