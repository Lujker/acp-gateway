"""Check our built APK without installing it. Requires the Android SDK command-line tools."""

import argparse
import os
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

APP = "io.github.lujker.acpgw.lan"
NS = "{http://schemas.android.com/apk/res/android}"
PERMISSIONS = {
    "android.permission.ACCESS_NETWORK_STATE",
    "android.permission.INTERNET",
    "android.permission.ACCESS_LOCAL_NETWORK",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def verify_manifest(root, debug):
    require(root.tag == "manifest" and root.get("package") == APP, "Wrong application")
    require(root.get(NS + "sharedUserId") is None, "Unexpected shared UID")
    declarations = Counter(child.tag for child in root)
    require(
        declarations == {"uses-sdk": 1, "uses-permission": len(PERMISSIONS), "application": 1},
        f"Unexpected manifest declarations: {declarations}",
    )
    sdk = root.find("uses-sdk")
    require(sdk.get(NS + "minSdkVersion") == "29", "Check Android 10 support")
    require(sdk.get(NS + "targetSdkVersion") == "37", "Recheck the LAN permission model")
    declared = {p.get(NS + "name") for p in root.findall("uses-permission")}
    require(declared == PERMISSIONS, f"Unexpected permissions: {declared}")
    app = root.find("application")
    require(app.get(NS + "name") == APP + ".GatewayApplication", "Unexpected application class")
    require(app.get(NS + "debuggable", "false") == str(debug).lower(), "Wrong build variant")
    require(app.get(NS + "testOnly", "false") == "false", "Test APK")
    for option in ("usesCleartextTraffic", "allowBackup", "fullBackupContent"):
        require(app.get(NS + option) == "false", f"{option} must be false")
    require(app.get(NS + "dataExtractionRules"), "Missing device transfer rules")
    verify_launcher(app, APP + ".MainActivity")


def verify_launcher(app, activity):
    require([node.tag for node in app] == ["activity"], "Expected one activity, no services")
    main = app[0]
    require(main.get(NS + "name") == activity, "Unexpected activity")
    require(main.get(NS + "process") is None, "Unexpected activity process")
    require(main.get(NS + "exported") == "true", "No launcher")
    require(main.get(NS + "launchMode") in {"2", "singleTask"}, "Wrong launch mode")
    require([n.tag for n in main] == ["intent-filter"], "Unexpected intent filter")
    intents = sorted((n.tag, n.get(NS + "name", "")) for n in main[0])
    require(
        intents
        == [
            ("action", "android.intent.action.MAIN"),
            ("category", "android.intent.category.LAUNCHER"),
        ],
        "Unexpected inbound route",
    )


def manifest(apk):
    analyzer = shutil.which("apkanalyzer")
    if not analyzer and "ANDROID_HOME" in os.environ:
        binary = "apkanalyzer.bat" if os.name == "nt" else "apkanalyzer"
        analyzer = Path(os.environ["ANDROID_HOME"]) / "cmdline-tools" / "latest" / "bin" / binary
    require(analyzer and Path(analyzer).is_file(), "Add apkanalyzer to PATH or set ANDROID_HOME")
    require(apk.is_file() and apk.suffix == ".apk", "Expected a local APK")
    # Inspect only the project's own APK. The SDK launcher on Windows is a batch file.
    if os.name == "nt":
        require(not any(c in str(apk) for c in '%!&|<>^"\r\n'), "Use a plain APK path")
    xml = subprocess.check_output(  # noqa: S603 - fixed SDK command, local build artifact
        [analyzer, "manifest", "print", apk], timeout=60
    ).decode("utf-8-sig")
    # Some Windows SDK launchers print a JDK diagnostic with exit status zero.
    require(xml.lstrip().startswith("<"), "apkanalyzer returned no XML. Check the SDK and JDK.")
    require(len(xml) <= 64 * 1024 and "<!" not in xml and "\0" not in xml, "Unexpected XML")
    return ElementTree.fromstring(xml)  # noqa: S314 - bounded SDK output with no DTD or entities


def inspect(apk, debug):
    verify_manifest(manifest(apk), debug)
    with ZipFile(apk) as archive:
        files = archive.namelist()
        require(len(files) == len(set(files)), "Duplicated APK entry")
        require(archive.testzip() is None, "Invalid APK entry")
        require("META-INF/LICENSE.md" in files, "Missing library license")
        for entry in files:
            require(
                not entry.endswith((".key", ".pem", ".p12", ".jks", ".so", ".db")),
                f"Review {entry}",
            )
        dex = [name for name in files if name.endswith(".dex")]
        require(dex, "No bytecode")
        for name in dex:
            classes = archive.read(name)
            for marker in (
                b"ACP_KEYCHECK",
                b"ACP_SCREENCHECK",
                b"ACP_RADIOSTUDY",
                b"Lio/github/lujker/acpgw/radiostudy/",
                b"Lorg/robolectric/",
                b"simulation.p12",
            ):
                require(marker not in classes, "Test code in the application")
            if not debug:
                # Also detect accidental packaging without shrinking.
                require(
                    b"Lorg/bouncycastle/est/" not in classes,
                    "Unused EST classes in release",
                )
    print(
        f"OK: {apk.name}, {apk.stat().st_size} bytes, {len(dex)} DEX, "
        f"1 activity, {len(PERMISSIONS)} permissions"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--debug", action="store_true", help="Expect the unoptimized debug variant")
    args = parser.parse_args()
    inspect(args.apk.resolve(strict=True), args.debug)
