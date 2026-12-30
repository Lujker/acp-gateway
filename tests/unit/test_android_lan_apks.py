"""Exercise Android build checks without the SDK or an installed device."""

import importlib.util
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

import pytest

MODULE = Path(__file__).resolve().parents[2] / "clients/android-lan"


def load(name):
    spec = importlib.util.spec_from_file_location(name, MODULE / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def probes(monkeypatch):
    common = load("check_apk")
    monkeypatch.setitem(sys.modules, "check_apk", common)
    return load("check_key_apks")


def manifest(check, screen, runner):
    name, ns = check.APP, check.NS
    target = name + (".screencheck" if screen else ".keycheck")
    root = ET.Element("manifest", package=target + (".test" if runner else ""))
    ET.SubElement(root, "uses-sdk", {ns + "minSdkVersion": "29", ns + "targetSdkVersion": "37"})
    app = ET.SubElement(root, "application")
    for key in ("testOnly", "debuggable"):
        app.set(ns + key, "true")
    for key in ("allowBackup", "fullBackupContent", "usesCleartextTraffic"):
        app.set(ns + key, "false")
    if runner:
        instrument = ET.SubElement(root, "instrumentation")
        instrument.set(ns + "name", name + (".ScreenCheck" if screen else ".KeyCheck"))
        instrument.set(ns + "targetPackage", target)
    else:
        app.set(ns + "name", name + ".GatewayApplication")
        if screen:
            activity = ET.SubElement(app, "activity")
            activity.set(ns + "name", name + ".MainActivity")
            activity.set(ns + "exported", "false")
            activity.set(ns + "excludeFromRecents", "true")
    return root


@pytest.mark.parametrize("screen", [False, True])
@pytest.mark.parametrize("runner", [False, True])
def test_probe_is_distinct_and_has_no_permissions(probes, screen, runner):
    root = manifest(probes, screen, runner)
    ns = probes.NS
    probes.check(root, screen=screen, runner=runner)
    for wrong in (
        {"screen": not screen, "runner": runner},
        {"screen": screen, "runner": not runner},
    ):
        with pytest.raises(ValueError):
            probes.check(root, **wrong)
    app = root.find("application")
    for tag in ("uses-permission", "uses-permission-sdk-23", "queries"):
        declaration = ET.SubElement(root, tag, {ns + "name": "android.permission.INTERNET"})
        with pytest.raises(ValueError):
            probes.check(root, screen=screen, runner=runner)
        root.remove(declaration)
    for tag in ("activity", "activity-alias", "provider", "service", "receiver"):
        extra = ET.SubElement(app, tag)
        with pytest.raises(ValueError):
            probes.check(root, screen=screen, runner=runner)
        app.remove(extra)
    for node, attr, value in (
        (root, "sharedUserId", probes.APP),
        (app, "testOnly", "false"),
        (app, "allowBackup", "true"),
        (app, "fullBackupContent", "true"),
        (app, "usesCleartextTraffic", "true"),
        (app, "process", ":worker"),
    ):
        changed = manifest(probes, screen, runner)
        where = changed if node is root else changed.find("application")
        where.set(ns + attr, value)
        with pytest.raises(ValueError):
            probes.check(changed, screen=screen, runner=runner)


@pytest.mark.parametrize("screen", [False, True])
def test_runner_only_targets_the_corresponding_sandbox(probes, screen):
    for attr, value in (
        ("targetPackage", probes.APP),
        ("targetProcesses", "*"),
        ("name", probes.APP + ".MainActivity"),
    ):
        root = manifest(probes, screen, True)
        root.find("instrumentation").set(probes.NS + attr, value)
        with pytest.raises(ValueError):
            probes.check(root, screen=screen, runner=True)


def test_activity_cannot_be_opened_from_other_apps_or_recents(probes):
    for key, value in (
        ("name", probes.APP + ".AnotherActivity"),
        ("exported", "true"),
        ("excludeFromRecents", "false"),
        ("process", ":worker"),
    ):
        root = manifest(probes, True, False)
        root.find("application/activity").set(probes.NS + key, value)
        with pytest.raises(ValueError):
            probes.check(root, screen=True, runner=False)
    root = manifest(probes, True, False)
    ET.SubElement(root.find("application/activity"), "intent-filter")
    with pytest.raises(ValueError):
        probes.check(root, screen=True, runner=False)


@pytest.mark.parametrize("screen", [False, True])
def test_each_runner_contains_only_its_own_probe_across_all_dex_files(
    probes, monkeypatch, tmp_path, screen
):
    stub = tmp_path / "synthetic.apk"
    root = manifest(probes, screen, True)
    monkeypatch.setattr(probes, "manifest", lambda path: root)
    markers = [
        ("L" + probes.APP.replace(".", "/") + "/" + name + ";").encode("ascii")
        for name in ("KeyCheck", "ScreenCheck")
    ]
    for data in ([markers[screen]], [], [markers[not screen]], markers):
        with ZipFile(stub, "w") as archive:
            archive.writestr("classes.dex", b"fixture")
            for n, value in enumerate(data, 2):
                archive.writestr(f"classes{n}.dex", value)
        if data == [markers[screen]]:
            probes.inspect(stub, runner=True, screen=screen)
        else:
            with pytest.raises(ValueError):
                probes.inspect(stub, runner=True, screen=screen)


def test_screen_observations_are_read_only_and_refer_to_one_local_result(tmp_path):
    module = load("screen_sample")
    sample = module.sample(tmp_path)
    assert len(sample) == 312
    task, first, final = (
        bytes.fromhex(sample[:32]),
        bytes.fromhex(sample[32:172]),
        bytes.fromhex(sample[172:]),
    )
    assert first[:33] == final[:33] == b"screen-test-v1!!" + task + b"\0"
    assert first[33] == 0 and final[33] == 2
    assert first[-12:] == bytes(12)
    assert final[-12:] == b"".join(number.to_bytes(4, "big") for number in (47, 1, 2))


def meter_manifest(probes, runner):
    root = manifest(probes, False, runner)
    ns = probes.NS
    name = "io.github.lujker.acpgw.radiostudy"
    root.set("package", name + (".test" if runner else ""))
    if runner:
        instrument = root.find("instrumentation")
        instrument.set(ns + "targetPackage", name)
        instrument.set(ns + "name", name + ".VerifyMeter")
    else:
        app = root.find("application")
        app.set(ns + "name", name + ".Study")
        app.set(ns + "dataExtractionRules", "@xml/no_copy")
        activity = ET.SubElement(app, "activity")
        activity.set(ns + "name", name + ".RadioActivity")
        activity.set(ns + "exported", "true")
        activity.set(ns + "launchMode", "singleTask")
        intent = ET.SubElement(activity, "intent-filter")
        ET.SubElement(intent, "action", {ns + "name": "android.intent.action.MAIN"})
        ET.SubElement(intent, "category", {ns + "name": "android.intent.category.LAUNCHER"})
    return root


@pytest.mark.parametrize("runner", [False, True])
def test_meter_cannot_acquire_a_permission_or_share_the_controller_uid(probes, runner):
    root = meter_manifest(probes, runner)
    ns = probes.NS
    probes.check(root, runner=runner, radio=True)
    for wrong in ({"screen": True}, {"radio": True, "screen": True}, {}):
        with pytest.raises(ValueError):
            probes.check(root, runner=runner, **wrong)
    for tag in ("uses-permission", "uses-permission-sdk-23", "queries", "provider"):
        node = ET.SubElement(root, tag, {ns + "name": "android.permission.BLUETOOTH_SCAN"})
        with pytest.raises(ValueError):
            probes.check(root, runner=runner, radio=True)
        root.remove(node)
    for key, value in (
        ("sharedUserId", probes.APP),
        ("process", ":other"),
        ("testOnly", "false"),
    ):
        where = root if key == "sharedUserId" else root.find("application")
        where.set(ns + key, value)
        with pytest.raises(ValueError):
            probes.check(root, runner=runner, radio=True)
        del where.attrib[ns + key]


def test_meter_has_only_the_manual_launcher(probes):
    for tag in ("data", "action", "category"):
        root = meter_manifest(probes, False)
        ET.SubElement(root.find("application/activity/intent-filter"), tag)
        with pytest.raises(ValueError):
            probes.check(root, runner=False, radio=True)
    for field in ("name", "targetPackage", "targetProcesses"):
        root = meter_manifest(probes, True)
        root.find("instrumentation").set(probes.NS + field, probes.APP)
        with pytest.raises(ValueError):
            probes.check(root, runner=True, radio=True)


@pytest.mark.parametrize("runner", [False, True])
def test_meter_rejects_controller_and_test_code_in_secondary_dex(
    probes, monkeypatch, tmp_path, runner
):
    stub = tmp_path / "radio.apk"
    root = meter_manifest(probes, runner)
    monkeypatch.setattr(probes, "manifest", lambda path: root)
    probe = b"Lio/github/lujker/acpgw/radiostudy/VerifyMeter;"
    for marker in (
        b"",
        b"Lkotlin/",
        b"Lorg/bouncycastle/",
        b"Lorg/robolectric/",
        b"Lio/github/lujker/acpgw/lan/",
        probe if not runner else b"absent",
    ):
        with ZipFile(stub, "w") as archive:
            archive.writestr("classes.dex", probe if runner and marker != b"absent" else b"fixture")
            archive.writestr("classes2.dex", marker)
        if marker:
            with pytest.raises(ValueError):
                probes.inspect(stub, runner=runner, radio=True)
        else:
            probes.inspect(stub, runner=runner, radio=True)
