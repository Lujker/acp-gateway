import json
import sys
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest

import measure_power as energy
import study_radio as lab


def supply(root, name="TEST_PRIVATE_BATTERY", **fields):
    folder = root / name
    folder.mkdir()
    for key, value in fields.items():
        (folder / key).write_text(str(value) + "\n", encoding="ascii")
    return folder


def battery(root, name):
    return supply(
        root,
        name,
        type="Battery",
        scope="System",
        present=1,
        status="Discharging",
        energy_now=30_000_000,
    )


def mock_clock(monkeypatch, change, elapsed=300_050):
    values = iter((910_000_000_000, 910_000_000_000 + elapsed * 1_000_000))

    def clock(field):
        assert field == "sleep-aware"
        return next(values)

    monkeypatch.setattr(
        energy,
        "time",
        SimpleNamespace(CLOCK_BOOTTIME="sleep-aware", clock_gettime_ns=clock, sleep=change),
    )


@pytest.fixture
def linux(tmp_path, monkeypatch):
    power_source = tmp_path / "supply"
    power_source.mkdir()
    supply(power_source, "PRIVATE_AC", type="Mains", online=0)
    # A peripheral must never contribute to system readings.
    supply(power_source, "PRIVATE_MOUSE", type="Battery", scope="Device", present=1, energy_now=5)
    bat = battery(power_source, "PRIVATE_COMPUTER")
    monkeypatch.setattr(energy, "SYSTEM", "linux")
    monkeypatch.setattr(energy, "ROOT", power_source)
    mock_clock(monkeypatch, lambda _: pytest.fail("Unexpected wait"))
    return bat


@pytest.fixture
def windows(tmp_path, monkeypatch):
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    monkeypatch.setattr(energy, "SYSTEM", "win32")
    first = {"state": "Discharging", "external": "NotPresent", "saver": "Off", "remaining": 30_000}
    raw = {"first": first, "last": dict(first, remaining=29_940), "ms": 300_009}
    monkeypatch.setattr(energy, "_read_json", lambda *args: raw)
    return raw


def test_linux_only_uses_the_system_battery_and_measured_duration_with_suspend(linux, monkeypatch):
    def act(seconds):
        assert seconds == 300
        (linux / "energy_now").write_text("29940000")

    mock_clock(monkeypatch, act, elapsed=330_000)
    capture = energy.measure(300)
    assert capture["pair"] == [30_000_000, 29_940_000]
    assert capture["ms"] == 330_000 and capture["first"]["scope"] == "system"
    assert capture["first"]["external"] is False
    assert "PRIVATE" not in json.dumps(capture)
    assert capture["meter"] == "remaining-uWh" and capture["reason"] is None
    data = lab.example()
    data["meters"]["peer"] = capture["meter"]
    run = data["runs"][0]
    run["trial"].update(peer=capture["pair"], ms=capture["ms"])
    result = lab.analyze(data)["runs"][0]
    assert "duration-mismatch" in result["issues"] and result["rates"]["peer_mw"]["added"] is None


def test_windows_mwh_fit_the_study_protocol(windows):
    got = energy.measure(300)
    assert got["meter"] == "remaining-mWh" and got["ms"] == 300_009
    assert got["pair"] == [30_000, 29_940]
    assert got["first"]["scope"] == "aggregate"
    demo = lab.example()
    demo["meters"]["phone"] = got["meter"]
    run = demo["runs"][0]
    run["trial"].update(phone=got["pair"], ms=got["ms"])
    run["idle"].update(phone=[31000, 30950])
    assert lab.analyze(demo)["runs"][0]["rates"]["phone_mw"]["added"] == pytest.approx(
        60_000_000 * 3.6 / 300_009 - 600
    )


@pytest.mark.parametrize(
    ("field", "value", "why"),
    [
        ("energy_now", None, "energy-unavailable"),
        ("energy_now", "0", "energy-unavailable"),
        ("energy_now", "-1", "energy-unavailable"),
        ("energy_now", "+15025", "energy-unavailable"),
        ("energy_now", "0x01", "energy-unavailable"),
        ("energy_now", 2**31, "energy-unavailable"),
        ("energy_now", "1" * 48, "invalid-property"),
        ("present", "0", "no-visible-battery"),
        ("present", "2", "unknown-presence"),
        ("status", "Full", "discharge-unconfirmed"),
        ("status", "Charging", "discharge-unconfirmed"),
        ("status", "Unknown", "discharge-unconfirmed"),
        ("scope", "Device", "no-visible-battery"),
        ("scope", "Unknown", "unconfirmed-system-battery"),
        ("scope", "Ignored", "unconfirmed-system-battery"),
        ("scope", None, "unconfirmed-system-battery"),
    ],
)
def test_bad_linux_sources_never_trigger_a_wait_or_fake_a_value(linux, field, value, why):
    if value is None:
        (linux / field).unlink()
    else:
        (linux / field).write_text(str(value))
    for prop in ("charge_now", "power_now", "capacity"):
        (linux / prop).write_text("770")
    record = energy.measure(300)
    assert record["reason"] == why and record["pair"] is None
    assert "PRIVATE" not in json.dumps(record)


def test_human_confirmation_limited_to_one_battery_without_declared_scope(linux):
    (linux / "scope").unlink()
    assert energy.measure(confirm=True)["first"]["scope"] == "operator-confirmed"
    other = battery(linux.parent, "PRIVATE_ANOTHER")
    assert energy.measure(300, confirm=True)["reason"] == "multiple-batteries"
    (other / "present").write_text("0")
    (linux / "scope").write_text("Device")
    assert energy.measure(300, confirm=True)["reason"] == "no-visible-battery"


@pytest.mark.parametrize("online", ["1", "2", "3", "Unknown", None])
def test_programmable_and_unknown_power_supplies_block_comparison(linux, online):
    if online is not None:
        supply(linux.parent, "PRIVATE_USB", type="USB", online=online)
    else:
        (linux.parent / "PRIVATE_AC" / "online").unlink()
    record = energy.measure(5)
    assert record["pair"] is None and record["reason"] in ("external-power", "unknown-power-source")


def test_battery_replaced_between_readings_is_not_compared(linux, monkeypatch):
    other = battery(linux.parent, "SPARE")
    (other / "present").write_text("0")
    (other / "energy_now").write_text("20000000")

    def swap(_):
        (linux / "present").write_text("0")
        (other / "present").write_text("1")

    mock_clock(monkeypatch, swap)
    record = energy.measure(300)
    assert record["reason"] == "battery-changed" and record["pair"] is None


def test_solar_or_usb_power_change_on_last_reading_invalidates_pair(linux, monkeypatch):
    def plug(_):
        (linux.parent / "PRIVATE_AC" / "online").write_text("1")
        (linux / "energy_now").write_text("20000000")

    mock_clock(monkeypatch, plug)
    record = energy.measure(300)
    assert record["reason"] == "external-power" and record["pair"] is None


def test_missing_or_unreadable_sysfs_and_supply_limit_are_bounded(linux, monkeypatch):
    monkeypatch.setattr(energy, "MAX_SUPPLIES", 2)
    assert energy.measure()["reason"] == "supply-limit"
    monkeypatch.setattr(energy, "ROOT", linux / "NOT_FOUND")
    assert energy.measure()["reason"] == "reading-unavailable"


@pytest.mark.parametrize(
    ("field", "bad", "reason"),
    [
        ("state", "NotPresent", "no-visible-battery"),
        ("state", "Charging", "discharge-unconfirmed"),
        ("external", "Inadequate", "external-power"),
        ("external", "Adequate", "external-power"),
        ("external", False, "unknown-power-source"),
        ("remaining", None, "energy-unavailable"),
        ("remaining", True, "energy-unavailable"),
        ("remaining", 0.125, "energy-unavailable"),
        ("remaining", 2**31, "energy-unavailable"),
        ("remaining", 30000, "below-resolution"),
        ("remaining", 30001, "counter-direction"),
        ("saver", ["PRIVATE"], "unknown-saver"),
        ("saver", "On", "saver-changed"),
    ],
)
def test_bad_windows_readings_are_unusable_even_on_one_endpoint(windows, field, bad, reason):
    windows["last"][field] = bad
    record = energy.measure(300)
    assert record["reason"] == reason and record["pair"] is None
    assert "PRIVATE" not in json.dumps(record)


def test_endpoint_matrix_rejects_power_and_mode_changes(windows):
    valid = []
    for a, b, c, d, e, f in product(
        ("Discharging", "Charging", "NotPresent"),
        ("NotPresent", "Inadequate", "Adequate"),
        ("Disabled", "Off", "On"),
        repeat=2,
    ):
        windows["first"].update(state=a, external=b, saver=c)
        windows["last"].update(state=d, external=e, saver=f)
        reading = energy.measure(300)
        if reading["pair"] is not None:
            valid.append((a, b, c, d, e, f))
        else:
            assert reading["reason"]
    assert valid == [("Discharging", "NotPresent", s) * 2 for s in ("Disabled", "Off", "On")]


@pytest.mark.parametrize("ms", [None, 0, False, -1, 300_000.0, 299999, 86400001])
def test_backward_short_and_unbounded_clocks_never_produce_a_comparable_pair(windows, ms):
    windows["ms"] = ms
    assert energy.measure(300)["reason"] == "invalid-time"


def test_whitelisted_windows_args_timeout_and_no_raw_properties(windows, monkeypatch, tmp_path):
    examined = []

    def invoke(argv, timeout):
        examined.append(True)
        assert Path(argv[0]) == tmp_path / "System32/WindowsPowerShell/v1.0/powershell.exe"
        assert argv[1:5] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-File"]
        assert Path(argv[5]) == Path(energy.__file__).resolve().with_name("power_windows.ps1")
        assert argv[6:] == ["-Seconds", "1"]
        assert timeout == 9
        return {"first": {"state": "NotPresent", "name": "PRIVATE", "serial": "PRIVATE"}}

    monkeypatch.setattr(energy, "_read_json", invoke)
    result = energy.measure(1)
    assert result["reason"] == "no-visible-battery" and "PRIVATE" not in json.dumps(result)
    monkeypatch.delenv("SYSTEMROOT")
    assert energy.measure(1)["reason"] == "missing-reading"
    assert examined == [True]


@pytest.mark.parametrize("seconds", ["-3", "0", "3601"])
def test_duration_limit_applies_before_windows_helper(monkeypatch, seconds):
    monkeypatch.setattr(energy, "SYSTEM", "win32")
    monkeypatch.setattr(energy, "_read_json", lambda *a: pytest.fail("Unexpected helper call"))
    monkeypatch.setattr(sys, "argv", ["measure_power.py", "--seconds", seconds])
    with pytest.raises(SystemExit) as exc:
        energy.main()
    assert exc.value.code == 2


def test_machine_output_and_cancel_are_separate_from_partial_records(linux, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["measure_power.py", "--json"])
    assert energy.main() == 0
    data = json.loads(capsys.readouterr().out)
    assert data["pair"] is None and data["first"]["remaining"] == 30_000_000
    monkeypatch.setattr(sys, "argv", ["measure_power.py", "--seconds", "300", "--json"])

    def abort(_):
        raise KeyboardInterrupt

    mock_clock(monkeypatch, abort)
    assert energy.main() == 130
    msg = capsys.readouterr()
    assert not msg.out and "cancelled" in msg.err
    (linux / "energy_now").write_text("0")
    assert energy.main() == 4
    assert json.loads(capsys.readouterr().out)["reason"] == "energy-unavailable"
