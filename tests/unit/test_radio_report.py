import json
import sys
from html.parser import HTMLParser

import pytest

import report_radio as page
import study_radio as lab


class Document(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.markup = path.read_text(encoding="utf-8")
        self.tags = []
        self.text = []
        self.feed(self.markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)

    def select(self, tag):
        return [attrs for name, attrs in self.tags if name == tag]


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_one_offline_page_contains_the_computed_stages_and_provenance(tmp_path, lang):
    path = tmp_path / "PRIVATE_FILENAME.html"
    example = lab.example()
    result = page.write(example, path, lang)
    assert example == lab.example()
    assert result == "recorded"
    doc = Document(path)
    assert doc.select("html") == [{"lang": lang}]
    assert len(doc.select("style")) == 1
    assert len(doc.select("table")) == len(doc.select("caption")) == 3
    for name in ("Окон" if lang == "ru" else "Count", "p50", "p95"):
        assert doc.markup.count(f'<span aria-hidden="true">{name}</span>') == 3
    assert all(t["scope"] in ("row", "col") for t in doc.select("th"))
    assert [int(r["value"]) for r in doc.select("progress")] == [7, 6, 5]
    assert all(int(r["max"]) == 8 for r in doc.select("progress"))
    assert "PRIVATE_FILENAME" not in doc.markup
    assert "62,5" in doc.markup if lang == "ru" else "62.5" in doc.markup
    assert page.LABELS["synthetic"][lang == "en"] in doc.text
    for value in ("+120", "+240", "+20", "+30"):
        assert value in doc.text
    assert "default-src 'none'" in doc.markup
    assert "url(" not in doc.markup and "@import" not in doc.markup
    assert not any(name in {"script", "iframe", "a", "img", "form", "link"} for name, _ in doc.tags)
    assert not any(key.startswith("on") for _, attrs in doc.tags for key in attrs)


@pytest.mark.parametrize("reason", [*sorted(lab.STOP), "over-budget", "replayed", "different-id"])
def test_stop_explained_before_first_statistic_and_later_run_excluded(reason, tmp_path):
    study = lab.example()
    first = study["runs"][0]
    if reason in lab.STOP:
        first["reason"] = reason
    elif reason == "over-budget":
        study["plan"]["phone_mw"] = 120
        first["trial"]["phone"][1] -= 1
    else:
        first["recovery"] = reason
    path = tmp_path / "stop.html"
    assert page.write(study, path, "en") == "stop"
    doc = Document(path)
    assert doc.markup.index(page.REASONS[reason][1]) < doc.markup.index("<table>")
    assert all(p["max"] == "4" for p in doc.select("progress"))
    assert doc.select("article")[-1]["class"] == "excluded"
    assert page.REASONS["after-stop"][1] in doc.text
    assert "50\u2009%" in doc.text
    assert "62.5" not in doc.text


@pytest.mark.parametrize("state", sorted(lab.BLOCKED))
def test_no_success_rate_when_no_activity_is_expected(tmp_path, state):
    study = lab.example()
    study["state"] = state
    for row in study["runs"]:
        row.update(events=[[]] * 4, recovery="not-tried")
        row["trial"]["bytes"] = 0
    target = tmp_path / "silence.html"
    assert page.write(study, target, "en") == "recorded"
    doc = Document(target)
    assert "Expect silence" in doc.text and "\u2009%" not in "".join(doc.text)
    assert all(p["value"] == "0" for p in doc.select("progress"))
    study["runs"][0]["trial"]["bytes"] = 1
    assert page.write(study, tmp_path / "activity.html", "ru") == "stop"


def test_empty_template_and_unknown_intervals_have_no_estimate(tmp_path):
    target = tmp_path / "blank.html"
    assert page.write(lab.template(), target, "en") == "incomplete"
    doc = Document(target)
    assert doc.select("progress") == [] and doc.select("article") == []
    assert "—" in doc.text and "None" not in doc.text
    assert page.REASONS["missing-runs"][1] in doc.text
    study = lab.example()
    study["runs"][0].update(idle=None, trial=None, events=[])
    study["plan"].update(phone_mw=None, peer_mw=None)
    other = tmp_path / "lost.html"
    assert page.write(study, other, "en") == "incomplete"
    result = Document(other)
    assert page.REASONS["trial-unavailable"][1] in result.text
    assert page.REASONS["no-budget"][1] in result.markup
    assert "None" not in result.markup


def test_every_link_role_meter_and_os_state_has_labels():
    for link, roles in lab.ROLES.items():
        for role in roles:
            for lang in ("ru", "en"):
                study = lab.example()
                study.update(link=link, role=role)
                html = page.Report(study, lang).page("")
                assert page.LABELS[role][lang == "en"] in html
    study = lab.example()
    for evidence in ("emulator", "synthetic", "hardware"):
        for state in ("foreground", "doze", "process-loss", "saver", "screen-off"):
            study.update(evidence=evidence, state=state)
            for meter in lab.METERS:
                study["meters"]["phone"] = meter
                html = page.Report(study, "ru").page("")
                assert page.LABELS[evidence][0] in html and page.LABELS[state][0] in html


def test_report_never_replaces_any_existing_file(tmp_path):
    path = tmp_path / "keep.html"
    path.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        page.write(lab.example(), path, "ru")
    assert path.read_bytes() == b"keep"


def test_rejected_fields_cannot_create_files_or_leak_data(tmp_path, monkeypatch, capsys):
    source = tmp_path / "PRIVATE_FILE.json"
    target = tmp_path / "PRIVATE_FILE.html"
    study = lab.example()
    study["role"] = "<img src=PRIVATE>"
    source.write_text(json.dumps(study), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["report_radio.py", str(source), "--out", str(target)])
    with pytest.raises(SystemExit) as exc:
        page.main()
    assert exc.value.code == 2 and not target.exists()
    msg = capsys.readouterr()
    assert "PRIVATE" not in msg.out + msg.err
    with pytest.raises(ValueError):
        page.write(lab.example(), target, "<html>")
    assert not target.exists()


@pytest.mark.parametrize("status", ["recorded", "incomplete", "stop"])
def test_cli_saves_even_incomplete_or_stopped_reports_and_returns_status(
    tmp_path, monkeypatch, capsys, status
):
    source = tmp_path / "input.json"
    target = tmp_path / "report.html"
    record = lab.example()
    if status == "stop":
        record["runs"][1]["reason"] = "expired"
    if status == "incomplete":
        record["runs"].pop()
    source.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["report_radio.py", str(source), "--out", str(target)])
    assert page.main() == {"recorded": 0, "incomplete": 4, "stop": 3}[status]
    assert "Report saved. " + status in capsys.readouterr().out
    assert page.LABELS[status][1] in Document(target).text


@pytest.mark.parametrize("phase", ["idle", "trial"])
def test_missing_phase_is_explained_once_without_hiding_other_measurement_gaps(phase):
    study = lab.example()
    row = study["runs"][0]
    row[phase] = None
    other = "idle" if phase == "trial" else "trial"
    row[other]["peer"] = None
    report = page.Report(study, "en")
    first = report.data["runs"][0]
    markup = report.run(first)
    assert markup.count(page.REASONS[phase + "-unavailable"][1]) == 1
    assert markup.count(page.REASONS["unavailable"][1]) == 1
    assert "Peer · " + page.LABELS[other][1] in markup
    assert f"phone_mw.{phase}.unavailable" in first["issues"]


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_unanswered_windows_explain_interruptions_without_mixing_runs(lang):
    data = lab.example()
    data["runs"][0]["events"] = [[1, 2, 3], [0], [], [2, 3]]
    data["runs"][1]["events"] = [[], [0, 0, 0]]
    html = page.Report(data, lang).page("")
    if lang == "ru":
        assert "Окна без ответа" in html and "Замер 1 · окна 2\u20134" in html
        assert (
            "Без встречи" in html and "Только встреча" in html and "Соединение без ответа" in html
        )
    else:
        assert "Unanswered windows" in html and "Run 1 · windows 2\u20134" in html
        assert "No contact" in html and "Contact only" in html and "Connected without reply" in html
    assert 'class="gaps"' in html

    data["runs"][0]["events"] = [[0, 0, 0]]
    data["runs"][1]["events"] = []
    html = page.Report(data, lang).page("")
    assert (
        "Для каждого учтённого окна есть ответ"
        if lang == "ru"
        else "Every observed window had a reply"
    ) in html
    for state in lab.BLOCKED:
        data["state"] = state
        assert 'class="gaps"' not in page.Report(data, lang).page("")
    assert 'class="gaps"' not in page.Report(lab.template(), lang).page("")
