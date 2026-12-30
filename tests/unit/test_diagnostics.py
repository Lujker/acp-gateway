"""What can be concluded from one scoped observation, without joining other grants?"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from acp_gateway import diagnostics as d

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
PRIVATE = "private-fixture"


def at(seconds):
    return (NOW - timedelta(seconds=seconds)).isoformat()


def visible(**update):
    return (
        dict(
            id="home",
            name=PRIVATE,
            aliases=[PRIVATE],
            agents=[PRIVATE],
            status="online",
            link={"via": [], "since": at(90)},
        )
        | update
    )


def test_direct_connection_does_not_prove_agent_model_or_execution():
    view = d.node(visible(), NOW)
    assert view["device"] == {"status": "online", "contact": "registration", "age_s": 90}
    assert view["path"] == {"kind": "direct", "order_reason": "unknown", "probes": []}
    for key in ("endpoint", "model_access", "model_availability", "execution", "delivery"):
        assert view[key] == "unknown"
    assert PRIVATE not in json.dumps(view)


def sample(result, age=50, via=None):
    return dict(
        via=via or [], checked_at=at(age), stale=False, elapsed_ms=8, result=result, hop=None
    )


def route(probes, *, status="online", age=25, stale=False, via=("mini",), **kwargs):
    link = {
        "since": at(400),
        "via": list(via),
        "order_reason": "available",
        "health": {
            "reported_at": at(age),
            "stale": stale,
            "probes": probes,
            "neighbors": [{"node": PRIVATE}],
        },
    }
    return d.node(visible(status=status, link=link | kwargs), NOW)


def test_fallback_is_distinct_from_permission_or_trust_and_an_inconclusive_timeout():
    row = route(
        [
            sample("timeout"),
            sample("auth-required", via=["mini"]),
            sample("relay-denied", via=["b"]),
            sample("certificate", via=["c"]),
        ]
    )
    assert row["device"] == {"status": "online", "contact": "health", "age_s": 25}
    path = row["path"]
    assert path["kind"] == "relay" and path["order_reason"] == "available"
    assert [s["category"] for s in path["probes"]] == ["transport", "responded", "refused", "trust"]
    assert path["probes"][0] == {
        "kind": "direct",
        "result": "timeout",
        "category": "transport",
        "matches_path": False,
        "age_s": 50,
        "stale": False,
        "elapsed_ms": 8,
    }
    assert path["probes"][1]["matches_path"] is True
    assert row["endpoint"] == "unknown"
    assert "mini" not in json.dumps(row) and PRIVATE not in json.dumps(row)


@pytest.mark.parametrize(
    ("options", "probe_age", "stale"),
    [
        ({}, 899, False),
        ({}, 900, True),
        ({"age": 90}, 123, True),
        ({"stale": True}, 60, True),
        ({"status": "offline"}, 60, True),
        ({"since": at(5)}, 70, True),
        ({"age": -60}, 40, True),
        ({}, -5, True),
        ({}, 24, True),
    ],
)
def test_age_and_epoch_boundaries_cannot_turn_stale_evidence_into_live_proof(
    options, probe_age, stale
):
    node = route([sample("auth-required", probe_age)], **options)
    probe = node["path"]["probes"][0]
    assert probe["stale"] is stale
    assert probe["age_s"] == (probe_age if probe_age >= 0 else None)
    if options.get("since"):
        assert node["device"]["contact"] == "registration"


def test_incomplete_or_malformed_never_invents_live_path_or_other_names():
    for obj in [visible(link=None), {"id": "home"}, visible(status="disabled")]:
        snap = d.node(obj, NOW)
        assert snap["path"]["kind"] == "unknown" and snap["device"]["age_s"] is None
    masked = route([], via=(None,))
    assert masked["path"] == {"kind": "relay", "order_reason": "unknown", "probes": []}
    # A previous enrollment may have left its disconnected_at.
    legacy = d.node(visible(status="offline"), NOW)
    assert legacy["device"]["age_s"] is None
    for value in (None, {}, "bad", at(-2), "2026-12-30", True, 10**120):
        row = d.node(visible(link={"via": [], "since": value}), NOW)
        assert row["device"]["age_s"] is None
    row = route(
        [sample([PRIVATE]) | {"elapsed_ms": PRIVATE, "checked_at": PRIVATE}], order_reason=[PRIVATE]
    )
    assert PRIVATE not in json.dumps(row)
    assert row["path"]["probes"][0]["stale"] is True


def test_job_completion_and_telegram_failure_can_coexist_without_result_or_prompt():
    row = d.task(
        dict(
            id="job_1",
            channel="telegram",
            status="completed",
            delivery="failed",
            agent=PRIVATE,
            prompt=PRIVATE,
            preview=PRIVATE,
            answer=PRIVATE,
            finished_at=at(12),
        ),
        NOW,
    )
    assert row["execution"] == "completed" and row["delivery"] == "failed"
    assert row["channel"] == "telegram" and row["execution_age_s"] == 12
    assert row["model_availability"] == "unknown"
    assert PRIVATE not in json.dumps(row)
    assert d.task({"id": "x", "status": "running", "delivery": None}, NOW)["delivery"] == "unknown"


@pytest.mark.parametrize("key", ["../private", "acpc_" + "a" * 43, "x\x1b[2J", "id\n", [], 1])
def test_bad_identity_is_not_reflected(key):
    with pytest.raises(ValueError, match="invalid") as exc:
        d.task({"id": key}, NOW)
    assert str(key) not in str(exc.value)


def test_a_recent_check_is_not_the_current_path_if_a_hop_is_hidden():
    obs = route([sample("certificate", via=["visible"])], via=(None,))
    assert obs["path"]["probes"][0]["matches_path"] is None
    assert "visible" not in repr(obs)


def test_unknown_receipt_and_missing_channel_are_different(capsys):
    from acp_gateway.cli.inbox_view import InboxView

    rows = [
        d.task(
            {"id": "a", "delivery": "unknown", "status": "completed", "channel": "telegram"}, NOW
        ),
        d.task({"id": "b", "delivery": None, "status": "running", "needs_approval": True}, NOW),
    ]
    assert [r["receipt_uncertain"] for r in rows] == [True, False]
    with pytest.raises(ValueError, match="cursor"):
        d.page(rows, PRIVATE)
    InboxView("en", False).explain(rows, "b")
    actual = capsys.readouterr().out
    assert actual.count("same ID") == 1 and "Waiting for approval." in actual
    assert "--before b" in actual


def test_all_supported_order_reasons_and_probe_results_have_a_translation():
    from typing import get_args

    from acp_gateway.cli.diagnostic_view import ORDER_HINTS, PROBE_HINTS
    from acp_gateway.connectors.mesh_selection import OrderReason
    from acp_gateway.connectors.protocol import ProbeResult

    assert set(ORDER_HINTS) == set(get_args(OrderReason))
    assert set(PROBE_HINTS) == set(get_args(ProbeResult))


def test_node_summary_snapshot_is_readable_without_debug_fields(capsys, monkeypatch):
    from acp_gateway.cli.inbox_view import InboxView

    monkeypatch.setenv("NO_COLOR", "1")
    obs = route([sample("timeout"), sample("auth-required", via=["mini"])])
    InboxView("ru", False).explain([obs])
    assert capsys.readouterr().out.splitlines() == [
        "Компьютер  ·  home",
        "  Устройство   в сети",
        "  Контакт   сводка связи · 25 сек назад",
        "  Путь   через посредника",
        "    Два успешных результата повысили приоритет пути",
        "    · напрямую / связь / 50 сек назад / 8 мс",
        "      Нет ответа. Проверьте соединение и тайм-ауты прокси.",
        "    · через посредника / ответ / 50 сек назад / тот же путь / 8 мс",
        "      Получен ответ WSS без авторизации ПК",
        "  Агент и модель не проверены. Задача не выбрана.",
    ]


def test_review_permitted_names_that_share_a_prefix_with_credentials():
    home = d.node(visible(id="acpc_home"), NOW)
    assert home["computer"] == "acpc_home"
    job = d.task({"id": "acpgw_d1_job"}, NOW)
    assert d.page([job], "acpgw_d1_job")["next_before"] == "acpgw_d1_job"


@pytest.mark.parametrize(
    "language,missing,unit", [("ru", "нет замера", " мс"), ("en", "no sample", " ms")]
)
def test_unsupported_probe_has_no_displayed_latency(capsys, monkeypatch, language, missing, unit):
    from acp_gateway.cli.inbox_view import InboxView

    monkeypatch.setenv("NO_COLOR", "1")
    view = InboxView(language, False)
    probe = sample("probe-unsupported", via=["mini"])
    obs = route([probe])
    view.explain([obs])
    text = capsys.readouterr().out
    assert missing in text and "8" + unit not in text
    assert PRIVATE not in text and "mini" not in text
    health = {
        "reported_at": at(5),
        "stale": False,
        "capacity": 0,
        "neighbors": [],
        "probes": [probe, sample("timeout")],
        "certificate": at(0),
    }
    view._health({"health": health})
    detail = capsys.readouterr().out
    assert missing in detail.casefold() and detail.count("8" + unit) == 1


def test_webview_and_console_explain_the_same_path_observations_in_both_languages():
    import re
    from pathlib import Path

    from acp_gateway.cli.diagnostic_view import ORDER_HINTS, PROBE_HINTS

    web = Path(__file__).resolve().parents[2] / "src/acp_gateway/webui/app.js"
    messages = {
        key: tuple(json.loads(raw))
        for key, raw in re.findall(
            r'    "((?:order|probe)-[\w-]+)": (\[.*\]),', web.read_text(encoding="utf-8")
        )
    }
    probe = {f"probe-{key.removeprefix('probe-')}": text for key, text in PROBE_HINTS.items()}
    order = {f"order-{key}": text for key, text in ORDER_HINTS.items()}
    assert messages == probe | order
