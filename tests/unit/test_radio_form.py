import copy
import json
import re
import sys

import pytest

import record_radio as form
import study_radio as lab


def settings(document):
    raw = re.search(r'<script type="application/json" id="settings">(.+?)</script>', document)
    assert raw and "<" not in raw.group(1)
    return json.loads(raw.group(1))


@pytest.mark.parametrize("language", ["ru", "en"])
def test_offline_blank_form_contains_no_measurements_or_remote_sources(language):
    document = form.render(lang=language)
    config = settings(document)
    study = config["study"]
    assert f'<html lang="{language}">' in document
    assert "default-src 'none'" in document
    assert "form-action 'none'" in document
    for term in (
        "<script src=",
        "<iframe",
        "<img",
        "window.open(",
        "innerHTML",
        "localStorage",
        "sessionStorage",
        "navigator.clipboard",
        "FileReader(",
        "showOpenFilePicker(",
        "document.cookie",
        "fetch(",
        "http://",
        "https://",
        "WebSocket(",
        "sendBeacon(",
    ):
        assert term not in document
    assert "function pcReading(" in document
    assert "function androidReading(" in document and "ACP-NWH1" in document
    assert "Добавить показания Android" in document and "Add Android readings" in document
    assert "Добавить показания ПК" in document and "Add PC readings" in document
    assert not config["imported"] and study["schema"] == 2
    assert study["evidence"] == "synthetic" and study["link"] == "lan"
    assert study["meters"] == dict.fromkeys(("phone", "peer", "traffic"), "unknown")
    assert not study["runs"]
    assert lab.analyze(study)["status"] == "incomplete"
    assert all(study["plan"][key] is None for key in lab.LIMITS)
    assert all(config["labels"][key] for key in (*lab.ROLES, *lab.BLOCKED, *lab.STOP))
    assert {k: set(v) for k, v in config["roles"].items()} == lab.ROLES
    assert config["clocks"] == lab.CLOCKS and config["energy"] == lab.ENERGY
    for reason in (
        "setup.charging",
        "observer-time-unavailable",
        "meter-time-unavailable",
        "duration-mismatch",
        "meter-drift",
        "unavailable",
        "missing-level",
        "counter-direction",
        "below-resolution",
        "no-budget",
        "over-budget",
    ):
        assert config["reasons"][reason]
    assert config["labels"]["unavailable"] != config["reasons"]["unavailable"]


@pytest.mark.parametrize("source", ["synthetic", "emulator", "hardware"])
@pytest.mark.parametrize("schema", [1, 2])
def test_resume_preserves_source_readings_and_old_input_without_mutation(source, schema):
    study = lab.example() if schema == 1 else lab.separate_clocks()
    study.update(evidence=source)
    study["runs"][0].update(idle=None, reason="manual")
    study["runs"][1]["trial"]["peer"] = None
    original = copy.deepcopy(study)
    config = settings(form.render(study))
    assert config["imported"] and study == original
    data = config["study"]
    report = lab.analyze(data)
    assert data["evidence"] == source and data["schema"] == 2
    assert report["status"] == "incomplete"
    assert data["runs"][0]["idle"] is None
    if schema == 2:
        assert data == study
    else:
        for run in data["runs"]:
            for key in ("idle", "trial"):
                item = run[key]
                if item is not None:
                    assert item.pop("meter_ms") == dict.fromkeys(lab.CLOCKS.values(), item["ms"])
        data["schema"] = 1
        assert data == original


def test_large_counters_and_budgets_are_exact_decimal_strings_in_the_browser():
    record = lab.separate_clocks()
    record["runs"][0]["trial"]["phone"] = [2**63 - 1, 2**53 + 1]
    record["runs"][0]["trial"]["bytes"] = 2**53 - 1
    record["plan"]["peer_mw"] = 2**63 - 1
    data = settings(form.render(record))["study"]
    assert data["runs"][0]["trial"]["phone"] == ["9223372036854775807", "9007199254740993"]
    assert data["runs"][0]["trial"]["bytes"] == 2**53 - 1
    assert data["plan"]["peer_mw"] == "9223372036854775807"


def test_invalid_input_never_reaches_a_script_element():
    study = lab.separate_clocks()
    study["link"] = "</script><img src=TEST_PRIVATE>"
    with pytest.raises(lab.InvalidStudy):
        form.render(study)
    with pytest.raises(ValueError):
        form.render(lang='"><script>')


@pytest.mark.parametrize("args", [[], ["--example"], ["--resume"]])
def test_cli_creates_once_and_never_exposes_paths(tmp_path, monkeypatch, capsys, args):
    dest = tmp_path / "PRIVATE_REPORT.html"
    if "--resume" in args:
        record = lab.separate_clocks()
        record["runs"][0]["reason"] = "revoked"
        src = tmp_path / "PRIVATE_STUDY.json"
        src.write_text(json.dumps(record), encoding="utf-8-sig")
        args = [*args, str(src)]
    monkeypatch.setattr(sys, "argv", ["record_radio.py", *args, "--lang", "ru", "--out", str(dest)])
    form.main()
    page = dest.read_text(encoding="utf-8")
    config = settings(page)
    assert bool(args) == config["imported"]
    assert "PRIVATE" not in page
    assert lab.analyze(config["study"])["status"] == (
        "stop" if "--resume" in args else "recorded" if args else "incomplete"
    )
    with pytest.raises(SystemExit) as exc:
        form.main()
    assert exc.value.code == 2 and page == dest.read_text(encoding="utf-8")
    output = capsys.readouterr()
    assert "PRIVATE" not in output.out + output.err


@pytest.mark.parametrize("content", [b'{"schema":1,"schema":1}', b"\xff", b'{"PRIVATE":true}'])
def test_unreadable_or_ambiguous_source_leaves_no_partial_file(
    tmp_path, monkeypatch, capsys, content
):
    source = tmp_path / "PRIVATE_INPUT.json"
    dest = tmp_path / "PRIVATE_DOCUMENT.html"
    source.write_bytes(content)
    monkeypatch.setattr(
        sys, "argv", ["record_radio.py", "--resume", str(source), "--out", str(dest)]
    )
    with pytest.raises(SystemExit) as exc:
        form.main()
    assert exc.value.code == 2 and not dest.exists()
    output = capsys.readouterr()
    assert "PRIVATE" not in output.out + output.err


def test_stop_labels_follow_a_stable_order_across_processes():
    data = settings(form.render(lab.separate_clocks()))
    assert [key for key in data["labels"] if key in lab.STOP] == data["stop"]
