"""Exercise the two endpoint readings without touching any host adapter."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import inspect_radio as inventory
import measure_traffic as meter
import study_radio as studies


@pytest.fixture
def windows(monkeypatch, tmp_path):
    monkeypatch.setattr(meter, "SYSTEM", "win32")
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    result = dict(
        first=[2**55 + 10, 30], last=[2**55 + 13, 45], same=True, loopback=False, ms=12043
    )

    def read(command, **kw):
        assert Path(command[0]) == tmp_path / "System32/WindowsPowerShell/v1.0/powershell.exe"
        assert command[1:5] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-File"]
        assert Path(command[5]) == Path(meter.__file__).resolve().with_name("traffic_windows.ps1")
        assert command[6:] == ["-IfIndex", "41", "-Seconds", "12"]
        assert not kw.get("shell") and kw["timeout"] == 20
        return SimpleNamespace(stdout=json.dumps(result).encode("ascii"))

    monkeypatch.setattr(inventory.subprocess, "run", read)
    return result


@pytest.fixture
def linux(monkeypatch, tmp_path):
    root = tmp_path / "private_device_name"
    root.mkdir()
    (root / "statistics").mkdir()
    values = {
        "ifindex": "41",
        "iflink": "41",
        "carrier": "1",
        "carrier_changes": "8",
        "type": "1",
        "operstate": "up",
        "statistics/rx_bytes": str(2**55 + 10),
        "statistics/tx_bytes": "30",
    }
    for key, value in values.items():
        (root / key).write_text(value + "\n")
    monkeypatch.setattr(meter, "SYSTEM", "linux")
    monkeypatch.setattr(meter, "ROOT", tmp_path)
    monkeypatch.setattr(
        meter.socket, "if_indextoname", lambda n: root.name if n == 41 else "missing"
    )
    ticks = iter([10**12, 10**12 + 12_043_999_999])
    monkeypatch.setattr(meter, "_boot_ns", lambda: next(ticks))

    def sleep(seconds):
        assert seconds == 12
        (root / "statistics/rx_bytes").write_text(str(2**55 + 13))
        (root / "statistics/tx_bytes").write_text("45")

    monkeypatch.setattr(meter.time, "sleep", sleep)
    return root


@pytest.mark.parametrize("source", ["windows", "linux"])
def test_subtracts_before_disclosing_any_values(source, request):
    request.getfixturevalue(source)
    result = meter.measure(41, 12)
    assert result["reason"] is None and result["ms"] == 12043
    assert (result["rx"], result["tx"], result["bytes"]) == (3, 15, 18)
    assert result["meter"] == "interface" and result["loopback"] is False
    public = json.dumps(result)
    assert str(2**55 + 13) not in public and "private_device_name" not in public
    data = studies.separate_clocks()
    data["meters"]["traffic"] = result["meter"]
    data["state"] = "permission-denied"
    d = data["runs"][0]
    d.update(events=[[]] * 4, recovery="not-tried")
    d["trial"].update(bytes=result["bytes"], ms=result["ms"])
    d["trial"]["meter_ms"]["traffic"] = result["ms"]
    x = studies.analyze(data)["runs"][0]
    assert x["rates"]["bytes_per_second"]["trial"] == pytest.approx(18000 / 12043)
    assert "unverified-silence" in x["issues"] and "activity-while-blocked" not in x["stop"]


@pytest.mark.parametrize(
    ("update", "reason"),
    [
        ({"first": None}, "missing-counters"),
        ({"first": [True, 3]}, "missing-counters"),
        ({"last": ["100", 3]}, "missing-counters"),
        ({"last": [0, -1]}, "missing-counters"),
        ({"last": [0, 1, 2]}, "missing-counters"),
        ({"last": [2**64, 3]}, "missing-counters"),
        ({"same": 1}, "interface-changed"),
        ({"same": False}, "interface-changed"),
        ({"loopback": None}, "missing-counters"),
        ({"ms": 0}, "invalid-duration"),
        ({"ms": 11999}, "invalid-duration"),
        ({"ms": True}, "invalid-duration"),
        ({"ms": 86400001}, "invalid-duration"),
        ({"last": [2**55 + 9, 150]}, "counter-reset"),
        ({"last": [2**55 + 99, 29]}, "counter-reset"),
        ({"first": [0, 0], "last": [0, 0], "loopback": True}, "unverified-counter"),
        ({"first": [12, 0], "last": [103, 0]}, "unverified-counter"),
        ({"first": [1, 1], "last": [2**62 + 1, 2**62 + 1]}, "volume-out-of-range"),
    ],
)
def test_bad_windows_inputs_remain_unknown_even_if_counters_were_checked(windows, update, reason):
    windows.update(update)
    result = meter.measure(41, 12, confirmed=True)
    assert result["reason"] == reason
    assert result["rx"] is result["tx"] is result["bytes"] is None


@pytest.mark.parametrize("moved", [0, 1, 2])
def test_unchanged_counter_needs_independent_confirmation(windows, moved):
    windows.update(first=[90, 30], last=[90 + (moved & 1), 30 + (moved >> 1)])
    unresolved = meter.measure(41, 12)
    assert unresolved["reason"] == "unchanged-counter"
    assert unresolved["bytes"] is None
    checked = meter.measure(41, 12, confirmed=True)
    assert checked["bytes"] == int(moved > 0)
    assert checked["confirmed"] and not unresolved["confirmed"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("carrier", "0"),
        ("carrier_changes", "9"),
        ("operstate", "down"),
        ("ifindex", "42"),
        ("iflink", "16"),
        ("type", "772"),
        ("statistics/rx_bytes", "-1"),
        ("statistics/tx_bytes", "12.5"),
        ("statistics/tx_bytes", None),
        ("statistics/rx_bytes", "1" * 5000),
        ("statistics/rx_bytes", "0"),
    ],
)
def test_changed_or_partial_linux_reading_never_creates_a_volume(linux, monkeypatch, field, value):
    before = meter.time.sleep

    def change(n):
        before(n)
        dest = linux / field
        if value is not None:
            dest.write_text(value)
        else:
            dest.unlink()

    monkeypatch.setattr(meter.time, "sleep", change)
    r = meter.measure(41, 12, confirmed=True)
    assert r["reason"] and r["bytes"] is None and "private_device_name" not in json.dumps(r)


def test_interface_replaced_with_same_number_and_counters(linux, monkeypatch):
    def replace(n):
        saved = linux.with_name("saved")
        linux.rename(saved)
        import shutil

        shutil.copytree(saved, linux)

    monkeypatch.setattr(meter.time, "sleep", replace)
    assert meter.measure(41, 12, confirmed=True)["reason"] == "interface-changed"


def test_invalid_local_source_does_not_wait_or_publish_an_id(linux, monkeypatch):
    def fail(_):
        pytest.fail("No sleep with an invalid first sample")

    monkeypatch.setattr(meter.time, "sleep", fail)
    for name in ("..", "/", "private/invalid", "missing"):
        monkeypatch.setattr(meter.socket, "if_indextoname", lambda ix, n=name: n)
        r = meter.measure(41, 12)
        assert r["reason"] and r["bytes"] is None and "private" not in json.dumps(r)


@pytest.mark.parametrize(
    ("index", "seconds", "confirmed"),
    [
        (False, 3, False),
        (1, True, False),
        (1, 2, 0),
        ("test", 1, False),
        (0, 12, False),
        (2**31, 1, False),
        (1, 0, False),
        (1, 3601, False),
    ],
)
def test_bound_before_any_read(index, seconds, confirmed):
    with pytest.raises(ValueError):
        meter.measure(index, seconds, confirmed)


def test_command_exits_for_unknown_and_interrupted(monkeypatch, capsys):
    monkeypatch.setattr(meter, "SYSTEM", "linux")
    monkeypatch.setattr(meter.sys, "argv", ["meter", "--index", "41", "--seconds", "12", "--json"])
    for error in [OSError("PRIVATE"), KeyboardInterrupt()]:

        def fail(index, err=error):
            raise err

        monkeypatch.setattr(meter.socket, "if_indextoname", fail)
        assert meter.main() == (4 if isinstance(error, OSError) else 130)
        result = capsys.readouterr()
        assert "PRIVATE" not in result.out + result.err
        if isinstance(error, OSError):
            assert json.loads(result.out)["bytes"] is None
        else:
            assert not result.out
