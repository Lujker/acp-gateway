import json
import sys
from itertools import product

import pytest

import report_radio
import study_radio as lab


@pytest.fixture
def study():
    trial = lab.example()
    trial["schema"] = 2
    for row in trial["runs"]:
        for phase in ("idle", "trial"):
            row[phase]["meter_ms"] = dict.fromkeys(("phone", "peer", "traffic"), 300_000)
    return trial


def test_identical_clocks_preserve_existing_results(study):
    original = lab.analyze(lab.example())
    report = lab.analyze(study)
    assert report["status"] == "recorded"
    for index, row in enumerate(report["runs"]):
        for phase in ("idle", "trial"):
            assert row["meter_ms"][phase] == study["runs"][index][phase]["meter_ms"]
        assert {k: v for k, v in row.items() if k != "meter_ms"} == original["runs"][index]


def test_two_hosts_and_traffic_have_independent_denominators(study):
    first = study["runs"][0]
    first["trial"]["meter_ms"].update(phone=300_018, peer=299_997, traffic=300_055)
    result = lab.analyze(study)
    assert result["status"] == "recorded"
    rates = result["runs"][0]["rates"]
    assert rates["phone_mw"]["trial"] == pytest.approx(60_000_000 * 3.6 / 300_018)
    assert rates["peer_mw"]["trial"] == pytest.approx(1520_000_000 * 3.6 / 299_997)
    assert rates["bytes_per_second"]["trial"] == pytest.approx(6000 * 1000 / 300_055)


def test_rollover_of_one_clock_does_not_destroy_other_comparisons(study):
    run = study["runs"][0]
    run["trial"]["meter_ms"].update(phone=300_501)
    report = lab.analyze(study)
    row = report["runs"][0]
    assert report["status"] == "incomplete"
    assert row["rates"]["phone_mw"]["trial"] is not None
    assert row["rates"]["phone_mw"]["added"] is None
    assert "phone_mw.trial.meter-drift" in row["issues"]
    assert row["rates"]["peer_mw"]["added"] == 240
    assert row["rates"]["bytes_per_second"]["added"] == 20


def test_unknown_clock_not_replaced_by_observer_time(study):
    first = study["runs"][0]
    first["trial"]["meter_ms"]["traffic"] = None
    row = lab.analyze(study)["runs"][0]
    assert row["trial_bytes"] == 6000
    assert row["rates"]["bytes_per_second"] == {"idle": 0, "trial": None, "added": None}
    assert row["issues"] == ["bytes_per_second.trial.meter-time-unavailable"]


def test_measurement_tolerance_applies_to_reference_and_each_idle_trial_pair(study):
    for idle, trial in product([299499, 299500, 300000, 300500, 300501], repeat=2):
        first = study["runs"][0]
        first["idle"]["meter_ms"]["phone"] = idle
        first["trial"]["meter_ms"]["phone"] = trial
        row = lab.analyze(study)["runs"][0]
        valid = max(300000, idle, trial) - min(300000, idle, trial) <= 500
        assert (row["rates"]["phone_mw"]["added"] is not None) == valid
        if not valid:
            assert any("meter-drift" in s for s in row["issues"])


def test_one_missing_millisecond_does_not_establish_blocked_silence(study):
    study["state"] = "permission-denied"
    for row in study["runs"]:
        row.update(events=[[]] * 4, recovery="not-tried")
        row["trial"]["bytes"] = 0
    assert lab.analyze(study)["status"] == "recorded"
    study["runs"][1]["trial"]["meter_ms"]["traffic"] = 299_999
    partial = lab.analyze(study)
    assert partial["status"] == "incomplete"
    assert "unverified-silence" in partial["runs"][1]["issues"]
    study["runs"][1]["trial"]["bytes"] = 1
    assert lab.analyze(study)["status"] == "stop"


@pytest.mark.parametrize("bad", [0, -1, True, 0.5, 86400001, [], {}, "PRIVATE"])
def test_duration_is_positive_or_unknown(study, bad):
    study["runs"][0]["idle"]["meter_ms"]["peer"] = bad
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


def test_one_missing_meter_interval_and_one_missing_block_remain_independent(study):
    study["runs"][0].update(idle=None, reason="interrupted")
    report = lab.analyze(study)
    assert report["status"] == "incomplete"
    row = report["runs"][0]
    assert set(row["meter_ms"]["idle"].values()) == {None}
    assert row["rates"]["peer_mw"]["trial"] == 18240
    assert row["rates"]["peer_mw"]["added"] is None
    assert row["meter_ms"]["trial"] is not study["runs"][0]["trial"]["meter_ms"]


def test_elapsed_fields_are_required_only_in_version_two(study):
    study["schema"] = 1
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)
    study["schema"] = 2
    del study["runs"][1]["trial"]["meter_ms"]["phone"]
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)
    del study["runs"][1]["trial"]["meter_ms"]
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


def test_overrun_of_valid_channel_still_stops_the_trial_if_other_meter_drifted(study):
    study["plan"].update(bytes_per_second=20)
    study["runs"][0]["trial"]["meter_ms"].update(traffic=299999, phone=300501)
    data = lab.analyze(study)
    assert data["status"] == "stop" and data["excluded"] == 4
    assert data["runs"][0]["stop"] == ["bytes_per_second.over-budget"]
    assert data["runs"][0]["rates"]["phone_mw"]["added"] is None


def test_text_json_and_html_show_per_device_time(study, tmp_path, monkeypatch, capsys):
    for option in ("--template", "--example"):
        monkeypatch.setattr(sys, "argv", ["study_radio.py", option, "--separate-clocks"])
        assert lab.main() == 0
        data = json.loads(capsys.readouterr().out)
        assert data["schema"] == 2
        if option == "--template":
            assert lab.analyze(data)["status"] == "incomplete"
        else:
            assert lab.analyze(data)["status"] == "recorded"
    data["runs"][0]["trial"]["meter_ms"]["traffic"] = None
    data["runs"][0]["idle"]["meter_ms"]["peer"] = 299_002
    lab.summary(lab.analyze(data))
    summary = capsys.readouterr().out
    assert "phone=300018 peer=299997 traffic=unknown" in summary
    path = tmp_path / "report.html"
    assert report_radio.write(data, path, "en") == "incomplete"
    html = path.read_text(encoding="utf-8")
    assert "300\u2009018" in html and "299\u2009997" in html
    assert "Meter duration unavailable." in html
    assert "Meter times differ beyond tolerance." in html


@pytest.mark.parametrize("phase", ["idle", "trial"])
def test_missing_observer_time_preserves_the_other_clocks_but_blocks_comparison(study, phase):
    row = study["runs"][0]
    row[phase]["ms"] = None
    report = lab.analyze(study)
    assert report["status"] == "incomplete"
    first = report["runs"][0]
    assert first["issues"] == [phase + ".observer-time-unavailable"]
    assert first[phase + "_ms"] is None
    assert first["meter_ms"][phase]["peer"] == 300_000
    for values in first["rates"].values():
        assert values["idle"] is not None and values["trial"] is not None
        assert values["added"] is None
    view = report_radio.Report(study, "en").page("")
    assert "Observer duration unavailable." in view


def test_blocked_condition_needs_a_full_observation_even_with_complete_meters(study):
    study["state"] = "force-stopped"
    for row in study["runs"]:
        row["trial"]["ms"] = None
        row.update(events=[[]] * 4, recovery="not-tried")
        row["trial"]["bytes"] = 0
    report = lab.analyze(study)
    assert report["status"] == "incomplete"
    assert all("unverified-silence" in run["issues"] for run in report["runs"])
    study["runs"][0]["trial"]["bytes"] = 1
    assert lab.analyze(study)["status"] == "stop"


def test_original_schema_never_marks_a_missing_clock_as_known():
    data = lab.example()
    data["runs"][0]["idle"]["ms"] = None
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(data)
