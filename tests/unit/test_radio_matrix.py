"""A collection of observations is not proof of device support."""

import json
import sys
from copy import deepcopy

import pytest

import matrix_radio as matrix
import study_radio as lab


def study(state="foreground", **fields):
    data = lab.separate_clocks()
    data.update(evidence="hardware", state=state)
    data.update(fields)
    if state in lab.BLOCKED:
        for run in data["runs"]:
            run["events"] = [[] for _ in run["events"]]
            run["recovery"] = "not-tried"
            run["trial"]["bytes"] = 0
            run["trial"]["meter_ms"]["traffic"] = run["trial"]["ms"]
    return data


def row(result, pair="android-windows", link="ble"):
    return next(r for r in result["rows"] if (r["pair"], r["link"]) == (pair, link))


def test_grid_has_twelve_distinct_positions_even_without_observations():
    result = matrix.collect([])
    assert {(r["pair"], r["link"]) for r in result["rows"]} == {
        ("android-" + peer, link) for peer in ("windows", "linux", "android") for link in lab.ROLES
    }
    assert len(result["rows"]) == 12
    assert all(not r["groups"] and not r["files"] for r in result["rows"])
    assert result["records"] == [] and result["duplicates"] == []
    assert result["status"] == "incomplete"


def test_demonstrations_and_virtual_phones_never_fill_a_physical_slot():
    data = [lab.example(), study(evidence="emulator")]
    loop = study(evidence="jvm-loopback", link="lan", role="client", pair="android-linux")
    loop["meters"].update(phone="unknown", peer="unknown")
    for run in loop["runs"]:
        for name in ("idle", "trial"):
            for device in ("phone", "peer"):
                run[name][device] = run[name]["meter_ms"][device] = None
    data.append(loop)
    report = matrix.collect(data)
    assert not any(r["groups"] for r in report["rows"])
    assert row(report)["files"] == [1, 2]
    assert row(report, "android-linux", "lan")["files"] == [3]
    assert [r["evidence"] for r in report["records"]] == ["synthetic", "emulator", "jvm-loopback"]
    assert report["records"][0]["replies"] == 5
    assert report["records"][0]["reply_p95_ms"] == 1540
    assert report["status"] == "incomplete"


def test_each_record_retains_its_own_denominator_and_recovery_evidence():
    data = [study(s) for s in matrix.REQUIRED]
    original = deepcopy(data)
    report = matrix.collect(data)
    assert data == original
    assert report["status"] == "recorded"
    (group,) = row(report)["groups"]
    assert group["files"] == [1, 2, 3, 4, 5]
    assert group["missing"] == []
    assert group["same_id"] == [1]
    expected = ["foreground", "screen-off", "saver", "permission-denied", "force-stopped"]
    assert [r["state"] for r in report["records"]] == expected
    for item in report["records"]:
        assert item["observed"] == item["planned"] == 8
        assert item["replies"] == (None if item["state"] in lab.BLOCKED else 5)
    assert report["records"][0]["peer_role"] == "central-client"
    assert "events" not in json.dumps(report)
    assert "approved" not in json.dumps(report)


@pytest.mark.parametrize("difference", ["role", "lan", "meter", "slack", "budget", "schema"])
def test_different_plans_roles_networks_clocks_or_meters_never_close_each_others_gaps(difference):
    a = study()
    b = study("saver")
    if difference == "role":
        b["role"] = "central-server"
    elif difference == "lan":
        b["lan"] = "phone-hotspot"
    elif difference == "meter":
        b["meters"]["traffic"] = "interface"
    elif difference == "slack":
        b["plan"]["slack_ms"] += 1
    elif difference == "budget":
        b["plan"]["peer_mw"] += 1
    else:
        b = lab.example() | {"evidence": "hardware", "state": "saver"}
    one, two = row(matrix.collect([a, b]))["groups"]
    assert one["files"] == [1] and "saver" in one["missing"]
    assert two["files"] == [2] and "foreground" in two["missing"]
    assert two["same_id"] == []


def test_stops_survive_good_results_and_duplicate_exports():
    a = study()
    b = study()
    b["runs"][0].update(reason="identity-mismatch", recovery="unavailable")
    b["runs"][1]["recovery"] = "same-id"
    copy = dict(reversed(list(b.items())))
    result = matrix.collect([b, a, copy, study(evidence="synthetic")])
    assert result["duplicates"] == [{"file": 3, "same_as": 1}]
    assert row(result)["files"] == [1, 2, 4]
    (group,) = row(result)["groups"]
    assert group["files"] == [1, 2]
    assert group["stopped"] == [1]
    assert group["same_id"] == [2]
    assert result["status"] == "stop"
    stopped = result["records"][0]
    assert stopped["stops"] == ["identity-mismatch"]
    assert stopped["observed"] == stopped["excluded"] == 4
    assert stopped["replies"] == 2
    assert stopped["same_id"] == 0


def test_blocked_activity_and_incomplete_silence_leave_gaps():
    a = study("force-stopped")
    a["runs"][1]["trial"]["bytes"] = 1
    b = study("permission-denied")
    b["runs"][0]["trial"]["bytes"] = None
    report = matrix.collect([a, b, study("process-loss"), study("doze")])
    assert report["status"] == "stop"
    assert report["records"][0]["stops"] == ["activity-while-blocked"]
    assert "unverified-silence" in report["records"][1]["issues"]
    assert row(report)["groups"][0]["missing"] == list(matrix.REQUIRED)


def test_incomplete_measurements_do_not_verify_recovery():
    item = study()
    item["runs"].pop()
    summary = matrix.collect([item])
    assert summary["records"][0]["same_id"] == 1
    (group,) = row(summary)["groups"]
    assert not group["same_id"] and group["missing"] == list(matrix.REQUIRED)


def test_header_only_synthetic_and_blocked_files_do_not_count_as_replies():
    template = lab.template()
    summary = matrix.collect([template, study("permission-denied")])
    assert [r["replies"] for r in summary["records"]] == [None, None]
    assert [r["observed"] for r in summary["records"]] == [0, 8]


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_text_and_json_do_not_disclose_the_path_or_echo_invalid_data(
    lang, tmp_path, monkeypatch, capsys
):
    path = tmp_path / "private-device.json"
    path.write_text(json.dumps(study()), encoding="utf-8-sig")
    monkeypatch.setattr(sys, "argv", ["matrix_radio.py", "--lang", lang, str(path)])
    assert matrix.main() == 0
    text = capsys.readouterr().out
    assert ("Нет измерений" if lang == "ru" else "No measurements") in text
    assert "5/8" in text and "private-device" not in text
    monkeypatch.setattr(sys, "argv", ["matrix_radio.py", "--json", str(path), str(path)])
    assert matrix.main() == 0
    output = capsys.readouterr().out
    assert "private-device" not in output
    assert json.loads(output) == matrix.collect([study(), study()])
    for raw in ('{"role":"secret","role":"secret"}', '{"SSID":"secret"}', "!" * (lab.MAX_FILE + 1)):
        path.write_text(raw, encoding="utf-8")
        with pytest.raises(SystemExit) as failure:
            matrix.main()
        assert failure.value.code == 2
        out, err = capsys.readouterr()
        assert not out and "secret" not in err and "private-device" not in err


def test_source_count_bound_applies_to_duplicates_too():
    with pytest.raises(lab.InvalidStudy):
        matrix.collect([lab.example()] * (matrix.MAX_FILES + 1))


@pytest.mark.parametrize("reason", sorted(lab.STOP | {"different-id", "replayed"}))
def test_text_localizes_all_stop_reasons(reason, capsys):
    bad = study()
    if reason in lab.STOP:
        bad["runs"][0]["reason"] = reason
    else:
        bad["runs"][0]["recovery"] = reason
    report = matrix.collect([bad, lab.example()])
    assert report["status"] == "stop"
    for lang in ("en", "ru"):
        matrix.describe(report, lang)
        text = capsys.readouterr().out
        assert matrix.report_radio.reason_text(reason, lang) in text
        assert ("Excluded 4" if lang == "en" else "Исключено 4") in text


def test_source_numbers_and_no_partial_output_on_failure(tmp_path, monkeypatch, capsys):
    entry = tmp_path / "secret.json"
    entry.write_text(json.dumps(study()), encoding="utf-8")
    invalid = tmp_path / "private.json"
    invalid.write_text(json.dumps(study() | {"role": "secret"}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["matrix_radio.py", "--json", str(entry), str(invalid)])
    with pytest.raises(SystemExit) as failure:
        matrix.main()
    assert failure.value.code == 2
    out, err = capsys.readouterr()
    assert not out and "secret" not in err and "private" not in err and "#2" in err


def test_exit_codes_grade_the_supplied_records_only(tmp_path, monkeypatch, capsys):
    def run(*args):
        monkeypatch.setattr(sys, "argv", ["matrix_radio.py", "--json", *args])
        status = matrix.main()
        return status, json.loads(capsys.readouterr().out)

    assert run()[0] == 4
    code, report = run("--example")
    assert code == 0 and not any(r["groups"] for r in report["rows"])
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text(json.dumps(lab.template()), encoding="utf-8")
    data = study()
    data["plan"]["phone_mw"] = 0
    b.write_text(json.dumps(data), encoding="utf-8")
    assert run(str(a))[0] == 4
    for files in ((a, b), (b, a)):
        code, report = run(*map(str, files))
        assert code == 3
        matrix.describe(report, "ru")
        assert "Предел превышен до округления" in capsys.readouterr().out


@pytest.mark.parametrize("peer", ["linux", "windows", "android"])
@pytest.mark.parametrize(
    ("link", "role"), [(link, role) for link, roles in lab.ROLES.items() for role in sorted(roles)]
)
def test_roles_and_link_stay_on_both_ends(link, role, peer):
    result = matrix.collect([study(pair="android-" + peer, link=link, role=role)])
    cell = row(result, "android-" + peer, link)
    (group,) = cell["groups"]
    assert cell["files"] == group["files"] == [1]
    assert len(group["missing"]) == 4
    (item,) = result["records"]
    assert item["role"] == role and item["peer_role"] == matrix.plan_radio.PARTNER[role]
