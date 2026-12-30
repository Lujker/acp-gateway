import json
import sys

import pytest

import study_radio as lab


@pytest.fixture
def study():
    return lab.example()


def test_completed_example_is_labelled_and_separates_all_three_stages(study):
    result = lab.analyze(study)
    assert result["evidence"] == "synthetic"
    assert result["status"] == "recorded"
    assert result["issues"] == []
    assert result["planned"] == result["observed"] == 8
    assert result["stages"] == {
        "contact": {"count": 7, "p50_ms": 120, "p95_ms": 470},
        "connection": {"count": 6, "p50_ms": 260, "p95_ms": 1200},
        "reply": {"count": 5, "p50_ms": 480, "p95_ms": 1540},
    }
    assert result["reply_percent"] == 62.5
    first, second = result["runs"]
    assert first["rates"]["phone_mw"] == {"idle": 600, "trial": 720, "added": 120}
    assert first["rates"]["peer_mw"] == {"idle": 18000, "trial": 18240, "added": 240}
    assert [r["rates"]["bytes_per_second"]["added"] for r in (first, second)] == [20, 30]
    assert first["recovery"] == "same-id"
    assert "events" not in first
    assert study == lab.example()


def test_empty_template_and_a_measured_miss_have_different_denominators(study):
    template = lab.analyze(lab.template())
    assert template["status"] == "incomplete" and template["observed"] == 0
    assert template["reply_percent"] is None
    for run in study["runs"]:
        run["events"] = [[]] * 4
    result = lab.analyze(study)
    assert result["observed"] == 8 and result["reply_percent"] == 0
    assert all(v["p95_ms"] is None for v in result["stages"].values())
    assert "no-verified-reply" in result["runs"][0]["issues"]


def test_partial_windows_and_half_open_cutoff(study):
    study["runs"][0]["events"] = [[], [0], [6998, 6998, 6999]]
    data = lab.analyze(study)
    assert data["observed"] == 7 and data["planned"] == 8
    assert "missing-windows" in data["runs"][0]["issues"]
    assert data["stages"]["reply"]["p95_ms"] == 6999
    study["runs"][0]["events"][-1][-1] = 7000
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


@pytest.mark.parametrize(("unit", "scale"), [("nWh", 1_000_000), ("uWh", 1000), ("mWh", 1)])
@pytest.mark.parametrize("kind", ["remaining", "used"])
def test_discharge_and_meter_use_identical_mw_without_charge_conversion(study, unit, scale, kind):
    study["meters"]["phone"] = f"{kind}-{unit}"
    for run in study["runs"]:
        for name, value in (("idle", 50), ("trial", 60)):
            points = [5000 * scale, (5000 - value) * scale]
            run[name]["phone"] = points if kind == "remaining" else points[::-1]
    result = lab.analyze(study)
    assert result["status"] == "recorded"
    assert result["runs"][0]["rates"]["phone_mw"]["added"] == 120


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (None, "unavailable"),
        ([0, 0], "missing-level"),
        ([41, 41], "below-resolution"),
        ([41, 42], "counter-direction"),
    ],
)
def test_bad_battery_data_never_implies_free_work(study, bad, reason):
    study["runs"][0]["trial"]["phone"] = bad
    result = lab.analyze(study)
    row = result["runs"][0]
    assert result["status"] == "incomplete"
    assert "phone_mw.trial." + reason in row["issues"]
    assert row["rates"]["phone_mw"]["added"] is None
    assert row["rates"]["peer_mw"]["added"] == 240


def test_limits_use_unrounded_measurements_and_do_not_average_away_one_overrun(study):
    study["plan"]["phone_mw"] = 120
    assert lab.analyze(study)["status"] == "recorded"
    study["runs"][0]["trial"]["phone"][1] -= 1
    data = lab.analyze(study)
    assert data["status"] == "stop"
    assert data["runs"][0]["stop"] == ["phone_mw.over-budget"]
    assert "after-stop" in data["runs"][1]["stop"]


def test_negative_difference_is_not_clipped(study):
    study["runs"][0]["idle"]["bytes"] = 6300
    data = lab.analyze(study)
    assert data["runs"][0]["rates"]["bytes_per_second"]["added"] == -1


@pytest.mark.parametrize("state", ["permission-denied", "force-stopped"])
def test_negative_controls_are_separate_and_require_application_evidence(study, state):
    study["state"] = state
    for run in study["runs"]:
        run["events"] = [[]] * 4
        run["trial"]["bytes"] = 0
        run["recovery"] = "not-tried"
    data = lab.analyze(study)
    assert data["status"] == "recorded" and data["reply_percent"] is None
    study["meters"]["traffic"] = "interface"
    assert lab.analyze(study)["status"] == "incomplete"
    study["meters"]["traffic"] = "app"
    study["runs"][0]["trial"]["bytes"] = 1
    assert "activity-while-blocked" in lab.analyze(study)["runs"][0]["stop"]
    study["runs"][0]["trial"]["bytes"] = 0
    study["runs"][0]["events"][0] = [0]
    assert lab.analyze(study)["status"] == "stop"


@pytest.mark.parametrize("reason", sorted(lab.STOP))
def test_approval_and_budget_stops_cannot_be_cancelled_by_later_replies(study, reason):
    study["runs"][0]["reason"] = reason
    result = lab.analyze(study)
    assert result["status"] == "stop"
    assert result["runs"][0]["stop"] == [reason]
    assert result["runs"][1]["stop"] == ["after-stop"]


@pytest.mark.parametrize("reason", ["different-id", "replayed"])
def test_unrelated_or_repeated_work_is_not_recovery(study, reason):
    study["runs"][-1]["recovery"] = reason
    assert lab.analyze(study)["status"] == "stop"


def test_invalid_setup_is_not_compared(study):
    first = study["runs"][0]
    first["trial"]["ms"] += 501
    run = lab.analyze(study)["runs"][0]
    assert "duration-mismatch" in run["issues"]
    assert run["rates"]["phone_mw"]["added"] is None
    first["trial"]["ms"] -= 1
    assert lab.analyze(study)["runs"][0]["rates"]["phone_mw"]["added"] == pytest.approx(
        60_000_000 * 3.6 / 300500 - 600
    )
    first["setup"] = "charging"
    assert lab.analyze(study)["runs"][0]["rates"]["phone_mw"]["added"] is None


@pytest.mark.parametrize(
    "event", [[10, -1], [3, 2], [5, 7, 6], [1, 1, 1, 1], [True], [1.0], [None], "secret", {}]
)
def test_bad_event_shape_or_time_is_rejected(study, event):
    study["runs"][0]["events"][0] = event
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("schema", True),
        ("evidence", "desktop"),
        ("pair", "android-secret"),
        ("link", "lte"),
        ("role", "client"),
        ("state", "testing"),
        ("lan", True),
        ("runs", "x"),
    ],
)
def test_unknown_schema_or_conditions_are_rejected(study, field, bad):
    study[field] = bad
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


@pytest.mark.parametrize("value", [True, 1.5, -1, -(1 << 63), 1 << 63, [1, 2], {}, None])
def test_invalid_remaining_energy_including_android_sentinel_is_not_accepted(study, value):
    study["runs"][0]["trial"]["phone"][1] = value
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


def test_missing_limits_and_unclassified_meter(study):
    study["plan"]["bytes_per_second"] = None
    assert lab.analyze(study)["status"] == "incomplete"
    study["meters"]["phone"] = "remaining-uAh"
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


@pytest.mark.parametrize(
    "body",
    [b"\xff", b"{", b'{"id":"test","id":"other"}', b"[" * 5000, b" " * 1_048_577],
    ids=["non-utf8", "truncated", "duplicate", "too-deep", "too-large"],
)
def test_bounded_unambiguous_json(tmp_path, body):
    p = tmp_path / "trial.json"
    p.write_bytes(body)
    with pytest.raises(lab.InvalidStudy):
        lab.read(p)


def test_unknown_fields_and_input_names_stay_private(study, tmp_path, capsys, monkeypatch):
    study["runs"][0]["TEST_PRIVATE"] = "TEST_PRIVATE"
    p = tmp_path / "TEST_PRIVATE.json"
    p.write_text(json.dumps(study), encoding="utf-8-sig")
    monkeypatch.setattr(sys, "argv", ["study_radio.py", str(p)])
    with pytest.raises(SystemExit) as exc:
        lab.main()
    assert exc.value.code == 2
    out = capsys.readouterr()
    assert "TEST_PRIVATE" not in out.err and "TEST_PRIVATE" not in out.out


def test_cli_can_round_trip_the_example_and_report_partial_runs(tmp_path, capsys, monkeypatch):
    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["study_radio.py", *args])
        status = lab.main()
        return status, capsys.readouterr().out

    rc, body = invoke("--example")
    assert rc == 0
    p = tmp_path / "ex.json"
    p.write_text(body, encoding="utf-8")
    code, message = invoke(str(p))
    assert code == 0 and "SYNTHETIC" in message and "62.5" in message
    code, report = invoke(str(p), "--json")
    assert code == 0 and json.loads(report) == lab.analyze(lab.example())
    first = json.loads(body)
    first["runs"][0]["reason"] = "identity-mismatch"
    p.write_text(json.dumps(first), encoding="utf-8")
    assert invoke(str(p))[0] == 3
    rc, empty = invoke("--template")
    p.write_text(empty, encoding="utf-8")
    assert invoke(str(p))[0] == 4


def test_stop_excludes_subsequent_activity_from_the_observed_success_rate(study):
    study["runs"][0]["reason"] = "revoked"
    result = lab.analyze(study)
    assert result["status"] == "stop"
    assert result["observed"] == 4 and result["excluded"] == 4
    assert result["stages"]["reply"]["count"] == 2
    assert result["reply_percent"] == 50
    assert result["runs"][1]["stages"]["reply"]["count"] == 3


def test_recovery_does_not_turn_replayed_work_into_a_verified_reply(study):
    first = study["runs"][0]
    first["events"] = [[]] * 4
    first["recovery"] = "same-id"
    data = lab.analyze(study)
    assert data["runs"][0]["stages"]["reply"]["count"] == 0
    assert data["reply_percent"] == 37.5


def test_duration_and_volume_are_reported_with_rates(study):
    result = lab.analyze(study)
    first, second = result["runs"]
    assert (first["idle_bytes"], first["trial_bytes"]) == (0, 6000)
    assert second["trial_ms"] == 300_000
    assert first["stages"]["contact"]["count"] == 3


def test_a_windows_hotspot_and_direct_require_review_but_phone_hotspot_does_not_prove_conflict(
    study,
):
    study.update(link="direct", role="group-owner", lan="peer-hotspot")
    result = lab.analyze(study)
    assert result["status"] == "incomplete" and "windows-hotspot-conflict" in result["issues"]
    study.update(lan="phone-hotspot")
    assert lab.analyze(study)["status"] == "recorded"


def test_no_shared_network_is_not_a_valid_lan_trial(study):
    study.update(link="lan", role="client", lan="absent")
    result = lab.analyze(study)
    assert result["status"] == "incomplete" and "lan-absent" in result["issues"]


def test_only_full_authorized_observation_windows_can_mark_the_record_complete(study):
    study["runs"][1]["order"] = "idle-first"
    study["runs"][0]["trial"]["ms"] = 100
    result = lab.analyze(study)
    assert result["status"] == "incomplete"
    assert "short-trial" in result["runs"][0]["issues"]
    assert "order-not-alternated" in result["runs"][1]["issues"]


def test_all_miss_patterns_and_nearest_rank_on_twenty_observations(study):
    from itertools import product

    study["plan"].update(runs=1)
    study["runs"] = study["runs"][:1]
    row = study["runs"][0]
    for pattern in product(range(4), repeat=4):
        row["events"] = [[5, 6, 9][:k] for k in pattern]
        result = lab.analyze(study)
        for i, name in enumerate(("contact", "connection", "reply")):
            assert result["stages"][name]["count"] == sum(k > i for k in pattern)
        assert result["reply_percent"] == 25 * pattern.count(3)
    study["plan"]["windows"] = 20
    row["events"] = [[0, i, i * i] for i in range(20, 0, -1)]
    assert lab.analyze(study)["stages"]["reply"] == {"count": 20, "p50_ms": 100, "p95_ms": 361}


def test_maximum_bounded_series_and_order(study):
    study["plan"].update(runs=128, windows=32)
    rows = study["runs"]
    study["runs"] = [
        dict(rows[i % 2], number=i + 1, events=rows[i % 2]["events"] * 8) for i in range(128)
    ]
    result = lab.analyze(study)
    assert result["status"] == "recorded" and result["observed"] == 4096
    assert result["stages"]["reply"]["count"] == 2560
    study["plan"]["windows"] += 1
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


def test_precise_budget_for_single_byte_overrun_and_plateau_on_external_meter(study):
    study["plan"]["bytes_per_second"] = 30
    study["runs"][1]["trial"]["bytes"] += 1
    study["runs"][1]["idle"]["peer"] = [55, 55]
    result = lab.analyze(study)
    assert result["status"] == "stop"
    assert result["runs"][1]["stop"] == ["bytes_per_second.over-budget"]
    assert result["runs"][1]["issues"] == ["peer_mw.idle.below-resolution"]


@pytest.mark.parametrize("phase", ["idle", "trial", "both"])
def test_missing_interval_before_a_stop_never_requires_invented_readings(study, phase, capsys):
    row = study["runs"][0]
    row["reason"] = "revoked"
    row["recovery"] = "not-tried"
    if phase in ("idle", "both"):
        row["idle"] = None
    if phase in ("trial", "both"):
        row.update(trial=None, events=[])
    report = lab.analyze(study)
    assert report["status"] == "stop"
    first = report["runs"][0]
    assert first["stop"] == ["revoked"]
    assert report["excluded"] == 4
    for name in ("idle", "trial"):
        assert (first[name + "_ms"] is None) == (row[name] is None)
        assert (name + "-unavailable" in first["issues"]) == (row[name] is None)
    for result in first["rates"].values():
        assert result["added"] is None
        assert (result["idle"] is None) == (row["idle"] is None)
        assert (result["trial"] is None) == (row["trial"] is None)
    lab.summary(report)
    output = capsys.readouterr().out
    assert "unknown" in output and "None" not in output


def test_independent_observer_can_save_windows_even_if_the_meter_was_lost(study):
    row = study["runs"][1]
    row.update(trial=None, reason="interrupted")
    report = lab.analyze(study)
    last = report["runs"][1]
    assert report["status"] == "incomplete" and report["observed"] == 8
    assert "trial-unavailable" in last["issues"]
    assert "duration-mismatch" not in last["issues"] and "short-trial" not in last["issues"]
    assert last["stages"]["reply"]["count"] == 3


def test_no_activity_is_unknown_when_the_observer_is_missing(study):
    study["state"] = "force-stopped"
    for row in study["runs"]:
        row.update(idle=None, trial=None, events=[], recovery="not-tried")
    report = lab.analyze(study)
    assert report["status"] == "incomplete" and report["reply_percent"] is None
    assert all("unverified-silence" in r["issues"] for r in report["runs"])
    assert report["observed"] == 0


@pytest.mark.parametrize("invalid", [False, {}, 0, []])
def test_unrecorded_duration_is_null_only(study, invalid):
    study["runs"][0]["trial"] = invalid
    with pytest.raises(lab.InvalidStudy):
        lab.analyze(study)


def test_unanswered_windows_show_the_last_stage_and_the_first_longest_gap(study, capsys):
    for row in study["runs"]:
        row["events"] = [[0, 0, 0], [], [10], [10, 20]]
    result = lab.analyze(study)
    assert result["unanswered"] == {
        "no_contact": 2,
        "contact_only": 2,
        "connection_only": 2,
        "longest": {"run": 1, "first": 2, "windows": 3},
    }
    lab.summary(result)
    text = capsys.readouterr().out
    assert "No contact 2" in text
    assert "Run 1, windows 2-4" in text


def test_unanswered_streaks_do_not_cross_runs_or_include_unobserved_or_excluded_windows(study):
    first, second = study["runs"]
    first["events"] = [[2, 3, 5], []]
    second["events"] = [[0], [], [1, 2], [1, 2, 3]]
    observed = lab.analyze(study)
    assert observed["observed"] == 6 and observed["status"] == "incomplete"
    assert observed["unanswered"] == {
        "no_contact": 2,
        "contact_only": 1,
        "connection_only": 1,
        "longest": {"run": 2, "first": 1, "windows": 3},
    }
    first["reason"] = "revoked"
    excluded = lab.analyze(study)
    assert excluded["excluded"] == 4 and excluded["observed"] == 2
    assert excluded["unanswered"] == {
        "no_contact": 1,
        "contact_only": 0,
        "connection_only": 0,
        "longest": {"run": 1, "first": 2, "windows": 1},
    }


def test_unanswered_silence_unknown_and_complete_delivery_are_distinct(study):
    assert lab.analyze(lab.template())["unanswered"] is None
    for row in study["runs"]:
        row["events"] = [[0, 0, 0]] * 4
    assert lab.analyze(study)["unanswered"] == {
        "no_contact": 0,
        "contact_only": 0,
        "connection_only": 0,
        "longest": None,
    }
    for row in study["runs"]:
        row["events"] = [[]] * 4
    assert lab.analyze(study)["unanswered"]["longest"] == {"run": 1, "first": 1, "windows": 4}
    for state in lab.BLOCKED:
        study["state"] = state
        assert lab.analyze(study)["unanswered"] is None
        study["runs"][0]["events"][0] = [0]
        assert lab.analyze(study)["unanswered"] is None
        study["runs"][0]["events"][0] = []
