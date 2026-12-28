# ruff: noqa: RUF001
"""Error recovery is explicit navigation; failures never retry agent work."""

import secrets

import pytest
from test_telegram import OWNER, feed
from test_telegram import telegram as telegram
from test_telegram_controls import button

from acp_gateway.agents import (
    AgentUnavailable,
    AuthenticationFailed,
    SessionBusy,
    SessionNotFound,
    TLSFingerprintMismatch,
    TransportDisconnected,
)
from acp_gateway.core import (
    JobNotFound,
    MaintenanceBlocked,
    RateLimited,
    SelectionChanged,
    UnknownAgent,
    UnknownSession,
)
from acp_gateway.log import register_secret
from acp_gateway.storage import Conversation


@pytest.mark.parametrize(
    "error,explanation,action",
    [
        (AgentUnavailable("offline"), "Агент недоступен", "Компьютеры"),
        (TransportDisconnected("lost"), "Не отправляйте запрос повторно", "История задач"),
        (AuthenticationFailed("access"), "Подключение отклонено", "Компьютеры"),
        (TLSFingerprintMismatch("pin"), "Подключение отклонено", "Компьютеры"),
        (SessionNotFound("lost dialogue"), "Диалог не выбран или недоступен", "Диалоги"),
        (UnknownSession("no dialogue"), "Диалог не выбран или недоступен", "Диалоги"),
        (SessionBusy("unknown operation"), "требует проверки", "Активные задачи"),
        (UnknownAgent("retired route"), "Агент не выбран", "Выбрать агента"),
        (JobNotFound("foreign job"), "Задача недоступна этому чату", "История задач"),
        (RateLimited(12), "Подождите 12 с", "Активные задачи"),
        (MaintenanceBlocked("paused"), "временно не принимает", "Статус"),
        (SelectionChanged("changed"), "Выбор агента или диалога изменился", "Обновить панель"),
    ],
)
async def test_error_card_has_a_next_action_without_replaying_work(
    telegram, monkeypatch, error, explanation, action
):
    core, channel, session, server = telegram
    core.store.add_session(Conversation("telegram", str(OWNER), "work"), "error", "/work")
    calls = []

    async def rejected(*args, **kwargs):
        calls.append(args)
        raise error

    monkeypatch.setattr(core, "submit_selected", rejected)
    await feed(channel, 1, "do not replay")
    card = session.sent[-1]
    assert explanation in card.text and str(error) in card.text
    assert button(card, action)
    assert len(calls) == 1 and not server.log
    assert not core.job_history("telegram", str(OWNER))["jobs"]


async def test_error_diagnostics_are_redacted_and_html_escaped(telegram, monkeypatch):
    core, channel, session, _ = telegram
    core.store.add_session(Conversation("telegram", str(OWNER), "work"), "redact", "/work")
    secret = secrets.token_hex(32)
    register_secret(secret)

    async def rejected(*args, **kwargs):
        raise AgentUnavailable("<address> " + secret)

    monkeypatch.setattr(core, "submit_selected", rejected)
    await feed(channel, 1, "do not replay")
    assert secret not in session.sent[-1].text
    assert "&lt;address&gt;" in session.sent[-1].text


async def test_help_explains_plain_text_rename_cancel_and_saved_result(telegram):
    _, channel, session, server = telegram
    await feed(channel, 1, "/help")
    text = session.sent[-1].text
    assert "/cancel" in text
    assert "затем отправьте название" in text and "без запуска агента" in text
    assert "Обычные сообщения идут в выбранный диалог" in text
    assert not server.log


@pytest.mark.parametrize(
    "topic,commands",
    [
        ("Компьютеры", ["/computers", "/pairing", "/diagnostics", "/runtimes"]),
        ("Диалоги", ["/sessions", "/switch", "/model state", "/mode"]),
        ("Задачи", ["/jobs active", "/delivery", "/result", "/approvals"]),
        ("Обновления", ["/updates_check", "/update_status", "/update_history"]),
        ("Команды на ПК", ["!команда", "safe", "work", "/shells"]),
    ],
)
async def test_help_topics_edit_one_card_and_never_trigger_actions(telegram, topic, commands):
    from test_telegram import click

    core, channel, session, server = telegram
    await feed(channel, 1, "/help")
    assert len(session.sent) == 1
    home = session.sent[0]
    await click(channel, 2, home, button(home, topic).callback_data)
    assert len(session.sent) == 1
    page = session.sent[0]
    assert all(value in page.text for value in commands)
    assert "Выбор на момент обновления панели" in page.text
    await click(channel, 3, page, button(page, "К справке").callback_data)
    assert len(session.sent) == 1 and session.sent[0].text == home.text
    assert not core.store.recent_sessions("telegram", str(OWNER), 5)
    assert not server.log


async def test_help_ignores_free_text_and_does_not_echo_it(telegram):
    _, channel, session, server = telegram
    await feed(channel, 1, "/help do-not-echo-this")
    page = session.sent[-1]
    assert "do-not-echo-this" not in page.text
    assert button(page, "Компьютеры") and not server.log
