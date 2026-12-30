"""Verify the opt-in Android Keystore probe and its target, without installing either APK."""

import argparse
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from check_apk import APP, NS, manifest, require

TARGET = APP + ".keycheck"
RUNNER = APP + ".KeyCheck"


def check(root, *, runner):
    name = TARGET + ".test" if runner else TARGET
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
    require(len(app) == 0, "A probe must not expose any components")
    for option in ("debuggable", "testOnly"):
        require(app.get(NS + option) == "true", f"Missing {option}")
    for option in ("allowBackup", "fullBackupContent", "usesCleartextTraffic"):
        require(app.get(NS + option) == "false", f"Unexpected {option}")
    if runner:
        test = root.find("instrumentation")
        require(test.get(NS + "targetPackage") == TARGET, "Wrong instrumentation target")
        require(test.get(NS + "name") == RUNNER, "Wrong runner class")
        require(test.get(NS + "targetProcesses") is None, "Unexpected target processes")
    else:
        require(app.get(NS + "name") == APP + ".GatewayApplication", "Wrong target class")


def inspect(path, *, runner):
    check(manifest(path), runner=runner)
    with ZipFile(path) as archive:
        require(archive.testzip() is None, "Invalid APK entry")
        dex = [entry for entry in archive.namelist() if entry.endswith(".dex")]
        require(dex, "No bytecode")
        marker = ("L" + RUNNER.replace(".", "/") + ";").encode("ascii")
        present = any(marker in archive.read(entry) for entry in dex)
        require(present == runner, "Missing or misplaced probe code")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("runner", type=Path)
    args = parser.parse_args()
    inspect(args.target.resolve(strict=True), runner=False)
    inspect(args.runner.resolve(strict=True), runner=True)
    print("OK: 2 test-only packages, dedicated target, no permissions or app components")


if __name__ == "__main__":
    main()
