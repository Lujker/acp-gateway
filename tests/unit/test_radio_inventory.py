import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import inspect_radio as radio


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(radio, "SYS_CLASS", tmp_path)
    monkeypatch.setattr(radio.platform, "release", lambda: "6.18.5.2-vendor-TEST_PRIVATE")
    monkeypatch.setattr(radio.platform, "version", lambda: "10.0.19045")
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    return tmp_path


def test_reports_neither_identifiers_nor_shell_expressions(local, monkeypatch, capsys):
    monkeypatch.setattr(radio, "SYSTEM", "win32")

    def read(command, **kw):
        assert Path(command[0]) == local / "System32/WindowsPowerShell/v1.0/powershell.exe"
        assert command[1:-1] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-File"]
        assert Path(command[-1]) == Path(radio.__file__).resolve().with_name("radio_windows.ps1")
        assert kw["stdin"] == subprocess.DEVNULL and kw["stderr"] == subprocess.DEVNULL
        assert kw["timeout"] == 12 and not kw.get("shell")
        source = {
            "wifi": 0,
            "unclassified": 1,
            "defaultAdapter": True,
            "le": True,
            "central": True,
            "peripheral": False,
            "name": "TEST_PRIVATE",
            "address": "192.0.2.1",
        }
        return SimpleNamespace(stdout=json.dumps(source).encode("ascii"))

    monkeypatch.setattr(radio.subprocess, "run", read)
    monkeypatch.setattr(radio.sys, "argv", ["inspect_radio.py", "--json"])
    radio.main()
    s = capsys.readouterr().out
    assert "TEST_PRIVATE" not in s and "192.0.2.1" not in s
    data = json.loads(s)
    assert data == {
        "os": "windows",
        "schema": 1,
        "version": "10.0.19045",
        "evidence": "local-properties",
        "wifi_count": 0,
        "unclassified_count": 1,
        "wifi_source": "cim-hardware",
        "bluetooth_source": "winrt-default",
        "bluetooth": [{"central": True, "peripheral": False, "le": True}],
    }


@pytest.mark.parametrize(("default", "found"), [(False, []), (None, None), (1, None)])
def test_windows_distinguishes_no_default_from_inaccessible(local, monkeypatch, default, found):
    monkeypatch.setattr(
        radio,
        "_read_json",
        lambda *a: {"defaultAdapter": default, "central": True, "wifi": True, "unclassified": -2},
    )
    report = radio.windows()
    assert report["bluetooth"] == found
    assert report["wifi_count"] is report["unclassified_count"] is None


def test_missing_properties_are_not_false(local, monkeypatch):
    monkeypatch.setattr(
        radio,
        "_read_json",
        lambda *a: {
            "defaultAdapter": True,
            "central": "True",
            "peripheral": "TEST_PRIVATE",
            "wifi": 3,
        },
    )
    report = radio.windows()
    assert report["bluetooth"] == [{"central": None, "peripheral": None, "le": None}]
    assert report["wifi_count"] == 3


def test_linux_empty_class_differs_from_unknown(local, monkeypatch, capsys):
    monkeypatch.setattr(radio, "SYSTEM", "linux")
    monkeypatch.setattr(radio.subprocess, "run", lambda *_a, **_k: pytest.fail("unexpected helper"))
    monkeypatch.setattr(radio.platform, "release", lambda: "6.18.5.2-microsoft-TEST_PRIVATE")
    (local / "ieee80211").mkdir()
    first = radio.snapshot()
    assert first["wsl"] and first["version"] == "6.18.5.2"
    assert first["bluetooth"] is None and first["wifi_count"] == 0
    radio.describe(first)
    s = capsys.readouterr().out
    assert "WSL guest only" in s and "unknown" in s and "TEST_PRIVATE" not in s
    (local / "bluetooth").mkdir()
    assert radio.snapshot()["bluetooth"] == []
    (local / "ieee80211" / "phy3").mkdir()
    assert radio.snapshot()["wifi_count"] == 1


@pytest.mark.parametrize(
    ("roles", "expected"),
    [
        (["central"], (True, False, False)),
        (["peripheral"], (False, True, False)),
        (["central", "peripheral"], (True, True, False)),
        (["central-peripheral"], (True, True, True)),
        ([], (None, None, None)),
        (["unknown"], (None, None, None)),
        (None, (None, None, None)),
    ],
)
def test_local_bluez_role_is_not_gatt_support(local, monkeypatch, roles, expected):
    (local / "bluetooth" / "hci12").mkdir(parents=True)
    (local / "bluetooth" / "hci12_256").mkdir()
    (local / "bluetooth" / "hciBAD").mkdir()
    calls = []

    def read(args, **kw):
        assert args[:8] == [
            "/usr/bin/busctl",
            "--system",
            "--no-pager",
            "--json=short",
            "--auto-start=no",
            "--allow-interactive-authorization=no",
            "--timeout=2",
            "call",
        ]
        assert args[8:13] == [
            "org.bluez",
            "/org/bluez/hci12",
            "org.freedesktop.DBus.Properties",
            "Get",
            "ss",
        ]
        assert args[13] in {"org.bluez.Adapter1", "org.bluez.LEAdvertisingManager1"}
        assert "DBUS_SYSTEM_BUS_ADDRESS" not in kw["env"]
        assert 0 < kw["timeout"] <= 2
        sig, value = {
            "Roles": ("as", roles),
            "Powered": ("b", False),
            "SupportedInstances": ("y", 1),
            "ActiveInstances": ("y", 2),
        }[args[14]]
        calls.append(args[14])
        reply = {"type": "v", "data": [{"type": sig, "data": value}]}
        return SimpleNamespace(stdout=json.dumps(reply).encode())

    monkeypatch.setattr(radio.subprocess, "run", read)
    data = radio.linux()
    (adapter,) = data["bluetooth"]
    assert len(set(calls)) == len(calls) == 4
    assert tuple(adapter[k] for k in ("central", "peripheral", "concurrent")) == expected
    assert adapter["powered"] is False
    assert adapter["advertising_available"] == 1 and adapter["advertising_active"] == 2
    assert "hci" not in json.dumps(data) and "gatt" not in json.dumps(data).lower()


@pytest.mark.parametrize(
    "reply",
    [
        b"\xff",
        b"[]",
        b"a" * 8193,
        b'{"type":"v","data":[]}',
        b'{"type":"v","data":[{"type":"y","data":false}]}',
        b'{"type":"v","data":[{"type":"b","data":2}]}',
        b'{"type":"v","data":[{"type":"s","data":"TEST_PRIVATE"}]}',
        b'{"type":"v","data":[{"type":"as","data":["central"]},{}]}',
        b'{"type":"v","data":[{"type":"y","data":256}]}',
        FileNotFoundError("TEST_PRIVATE"),
        subprocess.TimeoutExpired("private", 2),
        subprocess.CalledProcessError(1, "private"),
    ],
)
def test_unavailable_or_malformed_result_is_unknown(local, monkeypatch, reply):
    (local / "bluetooth" / "hci0").mkdir(parents=True)

    def read(*a, **kw):
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(stdout=reply)

    monkeypatch.setattr(radio.subprocess, "run", read)
    (adapter,) = radio.linux()["bluetooth"]
    assert adapter and all(v is None for v in adapter.values())


def test_overall_budget_and_maximum_number_of_controllers(local, monkeypatch, capsys):
    for i in range(radio.MAX_ADAPTERS + 1):
        (local / "bluetooth" / f"hci{i}").mkdir(parents=True)
    now = [0.0]

    def blocked(*a, **kw):
        now[0] += kw["timeout"]
        raise subprocess.TimeoutExpired("TEST_PRIVATE", kw["timeout"])

    monkeypatch.setattr(radio, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(radio.subprocess, "run", blocked)
    monkeypatch.setattr(radio, "SYSTEM", "linux")
    data = radio.snapshot()
    assert now[0] == 6 and data["truncated"] and len(data["bluetooth"]) == radio.MAX_ADAPTERS
    radio.describe(data)
    msg = capsys.readouterr().out
    assert "Only the first" in msg and "TEST_PRIVATE" not in msg


def test_linux_controller_children_are_excluded_even_when_names_are_not_portable():
    children = ["hci10", "hci0:42", "hci1", "hci1:256", "hci2:0", "hci9-extra"]
    root = SimpleNamespace(iterdir=lambda: (SimpleNamespace(name=s) for s in children))
    assert radio._devices(root, radio.HCI) == ["hci1", "hci10"]


def test_rejects_non_local_target_before_call(monkeypatch):
    monkeypatch.setattr(radio.subprocess, "run", lambda *_a, **_k: pytest.fail("unexpected helper"))
    monkeypatch.setattr(radio.sys, "argv", ["inspect_radio.py", "--host", "invalid"])
    with pytest.raises(SystemExit) as exc:
        radio.main()
    assert exc.value.code == 2
    assert radio._property("hci3/device", "Adapter1", "Roles", "as", 100) is None
    monkeypatch.setattr(radio, "SYSTEM", "unsupported")
    with pytest.raises(SystemExit, match="Linux and Windows"):
        radio.snapshot()
