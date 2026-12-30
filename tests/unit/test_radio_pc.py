"""Common PC observation boundaries and the two independent meter records."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import measure_pc as pc
import study_radio as lab


def clock(values):
    stamps = iter(values)
    return lambda: next(stamps)


@pytest.fixture
def windows(monkeypatch, tmp_path):
    for meter in pc.traffic, pc.power:
        monkeypatch.setattr(meter, "SYSTEM", "win32")
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path))
    first = {
        "state": "Discharging",
        "external": "NotPresent",
        "saver": "Off",
        "remaining": 1200,
        "serial": "PRIVATE",
    }
    fake = {
        "ticks": [0, 10_000, 20_000, 10_020_000, 10_030_000, 10_040_000],
        "first": first,
        "last": dict(first, remaining=1199),
        "traffic": {
            "same": True,
            "loopback": False,
            "first": [100, 200],
            "last": [102, 210],
            "key": "PRIVATE",
            "name": "PRIVATE",
            "ms": 42,
        },
        "UNKNOWN": "PRIVATE",
    }

    def helper(cmd, timeout):
        assert cmd == [
            str(tmp_path / "System32/WindowsPowerShell/v1.0/powershell.exe"),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(Path(pc.__file__).resolve().with_name("pc_windows.ps1")),
            "-IfIndex",
            "12",
            "-Seconds",
            "1",
        ]
        assert timeout == 9
        return fake

    monkeypatch.setattr(pc, "_read_json", helper)
    return fake


def test_two_valid_readings_share_only_the_guaranteed_interval(windows):
    result = pc.measure(12, 1, 4)
    assert result["reason"] is None
    assert result["bounds"] == dict(inner_ms=1000, outer_ms=1004, start_span_ms=2, end_span_ms=2)
    assert result["evidence"] == "local-pc-interval"
    power, traffic = result["power"], result["traffic"]
    assert power["ms"] == traffic["ms"] == 1002
    assert power["meter"] == "remaining-mWh" and power["pair"] == [1200, 1199]
    assert traffic["bytes"] == 12 and (traffic["rx"], traffic["tx"]) == (2, 10)
    assert "PRIVATE" not in json.dumps(result)
    # Copy just the measured PC fields into one phase. Phone and total time
    # are not inferred from the PC helper.
    block = {
        "ms": None,
        "phone": None,
        "peer": power["pair"],
        "bytes": traffic["bytes"],
        "meter_ms": {"peer": power["ms"], "traffic": traffic["ms"], "phone": None},
    }
    meters = dict(phone="unknown", peer=power["meter"], traffic=traffic["meter"])
    assert lab._block(block, meters, 2) == block


@pytest.mark.parametrize(
    ("which", "diff", "reason"),
    [
        (3, -1, "short-overlap"),
        (5, 1, "outside-tolerance"),
        (5, 0, None),
        (0, 1, None),
    ],
)
def test_rejects_even_submillisecond_boundary_errors_before_rounding(windows, which, diff, reason):
    windows["ticks"][which] += diff
    result = pc.measure(12, 1, 4)
    assert result["reason"] == reason
    assert result["power"]["pair"] and result["traffic"]["bytes"] == 12


@pytest.mark.parametrize(
    "ticks",
    [
        None,
        {},
        [],
        [0] * 5,
        [0] * 7,
        [0, 1, 2, 1, 3, 4],
        [-1, 0, 0, 1, 2, 3],
        [0, 0, True, 10**7, 10**7, 10**7],
        [0, 0, 0, 10**7, 10**7, 1.0],
        [0, 0, 0, 10**7, 10**7, 864_000_000_001],
        [0] * 5 + ["PRIVATE"],
    ],
)
def test_missing_or_unordered_clocks_do_not_create_individual_reports(windows, ticks):
    windows["ticks"] = ticks
    result = pc.measure(12, 1, 4)
    assert result["reason"] == "no-timed-pair" and result["bounds"] is None
    assert result["power"]["pair"] is None and result["traffic"]["bytes"] is None
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize(
    ("field", "bad"), [("first", None), ("last", "PRIVATE"), ("traffic", []), ("traffic", {})]
)
def test_one_missing_meter_preserves_the_other(windows, field, bad):
    windows[field] = bad
    result = pc.measure(12, 1, 4)
    assert result["reason"] == "incomplete"
    assert (result["power"]["pair"] is None) == (field != "traffic")
    assert (result["traffic"]["bytes"] is None) == (field == "traffic")
    assert "PRIVATE" not in json.dumps(result)


def test_single_interval_still_checks_direction_saver_and_adapter(windows):
    windows["last"]["saver"] = "On"
    windows["traffic"]["last"] = [99, 800]
    result = pc.measure(12, 1, 4)
    assert result["power"]["reason"] == "saver-changed"
    assert result["traffic"]["reason"] == "counter-reset"
    windows["last"]["remaining"] = 1200
    windows["last"]["saver"] = "Off"
    windows["traffic"]["same"] = 1
    result = pc.measure(12, 1, 4)
    assert result["power"]["reason"] == "below-resolution"
    assert result["traffic"]["reason"] == "interface-changed"


def test_whole_interface_only_and_no_unconfirmed_zeros(windows):
    windows["traffic"]["last"] = [100, 200]
    assert pc.measure(12, 1, 4)["reason"] == "incomplete"
    assert pc.measure(12, 1, 4, confirm_counters=True)["traffic"]["bytes"] == 0
    windows["traffic"]["loopback"] = True
    assert pc.measure(12, 1, 4, confirm_counters=True)["reason"] == "loopback"
    windows["traffic"]["last"] = windows["traffic"]["first"] = [0, 0]
    assert pc.measure(12, 1, 4, confirm_counters=True)["traffic"]["bytes"] is None


@pytest.fixture
def linux(monkeypatch):
    for meter in pc.traffic, pc.power:
        monkeypatch.setattr(meter, "SYSTEM", "linux")
    data = SimpleNamespace(identity="same", link=78, steps=[], failures=set())

    def observe(which):
        data.steps.append(which)
        if which in data.failures:
            raise OSError("PRIVATE")

    def battery(confirm):
        assert confirm
        observe("p")
        return (
            {
                "state": "discharging",
                "external": False,
                "remaining": 1020 - data.steps.count("p"),
                "scope": "system",
                "saver": None,
            },
            data.identity,
        )

    def counters(index):
        assert index == 7
        observe("t")
        return (
            (1, 1, 1, 1, data.link),
            [100 + data.steps.count("t"), 200 + data.steps.count("t")],
            0,
        )

    def wait(n):
        assert n == 1
        data.steps.append("wait")
        data.change()

    data.change = lambda: None
    stamps = [0, 1, 3, 1003, 1004, 1006]
    monkeypatch.setattr(pc.traffic, "_boot_ns", clock(2**54 + n * pc.MS for n in stamps))
    monkeypatch.setattr(pc.traffic, "_linux_point", counters)
    monkeypatch.setattr(pc.power, "_linux_point", battery)
    monkeypatch.setattr(pc, "time", SimpleNamespace(sleep=wait))
    return data


def test_linux_orders_both_meters_around_one_sleep(linux):
    result = pc.measure(7, 1, 6, confirm_system_battery=True)
    assert linux.steps == ["p", "t", "wait", "p", "t"]
    assert result["reason"] is None
    assert result["power"]["pair"] == [1019, 1018] and result["power"]["meter"] == "remaining-uWh"
    assert result["traffic"]["bytes"] == 2
    assert result["bounds"] == dict(start_span_ms=3, end_span_ms=3, inner_ms=1000, outer_ms=1006)
    assert result["power"]["ms"] == 1003 and result["traffic"]["ms"] == 1003


def test_hardware_replacement_closes_both_comparisons(linux):
    def replace():
        linux.identity = "other"
        linux.link += 1

    linux.change = replace
    result = pc.measure(7, 1, 6, confirm_system_battery=True)
    assert result["power"]["reason"] == "battery-changed"
    assert result["traffic"]["reason"] == "interface-changed"
    assert result["reason"] == "incomplete"


@pytest.mark.parametrize("failures", ["p", "t", "pt"])
@pytest.mark.parametrize("phase", ["start", "end"])
def test_linux_local_failures_are_independent_and_private(linux, phase, failures):
    if phase == "start":
        linux.failures = set(failures)
    else:
        linux.change = lambda: linux.failures.update(failures)
    result = pc.measure(7, 1, 6, confirm_system_battery=True)
    assert (result["power"]["pair"] is None) == ("p" in failures)
    assert (result["traffic"]["bytes"] is None) == ("t" in failures)
    assert ("wait" not in linux.steps) == (phase == "start" and failures == "pt")
    assert result["reason"] and "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize(
    ("index", "seconds", "slack"),
    [
        (0, 1, 0),
        (2**31, 1, 0),
        (True, 1, 0),
        (1, 0, 0),
        (1, None, 0),
        (1, True, 0),
        (1, 3601, 0),
        (1, 1, -1),
        (1, 1, 86_400_001),
        (1, 1, True),
        (1, 1, 0.5),
    ],
)
def test_bound_before_reading_any_device(monkeypatch, index, seconds, slack):
    def unexpected(*args):
        pytest.fail("No source should be accessed")

    monkeypatch.setattr(pc, "_windows", unexpected)
    monkeypatch.setattr(pc, "_linux", unexpected)
    with pytest.raises(ValueError):
        pc.measure(index, seconds, slack)


def test_cli_keeps_failures_visible_and_cancellation_quiet(windows, monkeypatch, capsys):
    args = ["measure_pc.py", "--index", "12", "--seconds", "1", "--slack-ms", "4"]
    monkeypatch.setattr(sys, "argv", args)
    assert pc.main() == 0 and "Interface bytes 12" in capsys.readouterr().out
    args[-1] = "3"
    args.append("--json")
    assert pc.main() == 4
    assert json.loads(capsys.readouterr().out)["reason"] == "outside-tolerance"

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(pc, "_read_json", interrupt)
    assert pc.main() == 130
    assert capsys.readouterr().out == ""


def test_distinct_meter_times_and_incomplete_cli_message(windows, monkeypatch, capsys):
    windows["ticks"] = [0, 10_000, 30_000, 10_030_001, 10_100_000, 10_170_000]
    report = pc.measure(12, 1, 17)
    assert report["reason"] is None
    assert report["power"]["ms"] == 1009
    assert report["traffic"]["ms"] == 1014
    assert report["bounds"] == dict(inner_ms=1000, outer_ms=1017, start_span_ms=3, end_span_ms=14)
    windows["first"] = None
    monkeypatch.setattr(
        sys, "argv", ["measure_pc.py", "--index", "12", "--seconds", "1", "--slack-ms", "17"]
    )
    assert pc.main() == 4
    message = capsys.readouterr().out
    assert "Time between reads at least 1000 ms" in message
    assert "Do not combine these readings. incomplete" in message
    assert "missing-reading" in message and "Interface bytes 12 ms 1014" in message
