"""Opt-in activity ↔ PC recovery test. Prepare the host classpath with :writeDesktopClasspath."""

import argparse
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from check_link import MODULE, ROOT, require
from check_recovery import recovery


def prepare(classes, sdk):
    javac, java = shutil.which("javac"), shutil.which("java")
    require(javac and java, "Put the JDK on PATH")
    require(Path.cwd().samefile(ROOT), "Run from clients/android-lan for relative APK resources")
    listing = ROOT / "build" / "desktop-ui" / "classpath.list"
    require(listing.is_file(), "Run gradle :writeDesktopClasspath first")
    entries = listing.read_text(encoding="utf-8").splitlines()
    require(entries and all(p and Path(p).exists() for p in entries), "Stale Gradle classpath")
    require(sdk.is_dir(), "Specify the local directory of the Robolectric API 37 jar")
    source = ROOT / "src/probe/java" / MODULE.replace(".", "/") / "DesktopUi.java"
    subprocess.run(  # noqa: S603 - local opt-in test using the current checkout's Gradle build
        [
            javac,
            "--release",
            "11",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-cp",
            os.pathsep.join(entries),
            "-d",
            classes,
            source,
        ],
        check=True,
        timeout=60,
    )
    return (
        java,
        "-Drobolectric.offline=true",
        f"-Drobolectric.dependency.dir={sdk.resolve()}",
        "--add-opens=java.base/java.io=ALL-UNNAMED",
        "-Dfile.encoding=UTF-8",
        "-cp",
        os.pathsep.join([str(classes), *entries]),
        MODULE + ".DesktopUi",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robolectric-dir", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT.parents[1] / "tests"))
    with tempfile.TemporaryDirectory() as work, pytest.MonkeyPatch.context() as patch:
        tmp = Path(work)
        classes = tmp / "classes"
        classes.mkdir(mode=0o700)
        command = prepare(classes, args.robolectric_dir)
        asyncio.run(recovery(tmp, command, patch))
    print(
        "OK: MainActivity, local file picker, confirmation, encrypted restart, read-only recovery"
    )


if __name__ == "__main__":
    main()
