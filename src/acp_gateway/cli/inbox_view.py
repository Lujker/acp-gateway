"""Small responsive views shared by one-shot and interactive terminal clients."""

from __future__ import annotations

import json
import locale
import os
import shutil
import sys
import textwrap
import unicodedata
from datetime import datetime

from acp_gateway.cli.console import print_line
from acp_gateway.log import redact_text, redact_value

_WORDS = {
    "accepted": ("Task accepted", "Задание принято"),
    "relay_queued": ("Prompt queued for the PC", "Запрос ждёт отправки на ПК"),
    "relay_parked": ("Connection lost, waiting to resume", "Связь потеряна, ждём восстановления"),
    "relay_resumed": ("Stream restored", "Поток восстановлен"),
    "approval_requested": ("Permission requested", "Запрошено разрешение"),
    "approval_handoff": ("Decision transferred", "Решение передано другому устройству"),
    "approval_approved": ("Action allowed", "Действие разрешено"),
    "approval_rejected": ("Action declined", "Действие отклонено"),
    "approval_resolved": ("Decision recorded", "Решение сохранено"),
    "approval_unavailable": ("No approver available", "Некому подтвердить действие"),
    "approval_cancelled": ("Permission request cancelled", "Запрос разрешения отменён"),
    "approval_policy_denied": ("Blocked by policy", "Запрещено политикой"),
    "approval_timed_out": ("Decision timed out", "Время на решение истекло"),
    "turn_completed": ("Agent finished the turn", "Агент завершил реплику"),
    "turn_cancelled": ("Turn cancelled", "Реплика отменена"),
    "turn_failed": ("Turn failed", "Ошибка при обработке реплики"),
    "turn_interrupted": ("Turn interrupted, outcome unknown", "Реплика прервана, исход неизвестен"),
    "result_saved": ("Response saved", "Ответ сохранён"),
    "result_recovered": ("Response recovered from PC", "Ответ ПК восстановлен"),
    "delivery_pending": ("Delivery queued", "Сообщение в очереди"),
    "delivery_sending": ("Sending message", "Отправка сообщения"),
    "delivery_delivered": ("Delivery confirmed", "Доставка подтверждена"),
    "delivery_failed": ("Delivery failed", "Ошибка доставки"),
    "delivery_unknown": ("Delivery unconfirmed", "Доставка не подтверждена"),
    "dispatcher": ("Dispatcher", "Диспетчер"),
    "relay": ("Link", "Связь"),
    "approval": ("Permission", "Разрешение"),
    "delivery": ("Delivery", "Доставка"),
    "running": ("running", "в работе"),
    "completed": ("completed", "готово"),
    "failed": ("failed", "ошибка"),
    "interrupted": ("interrupted", "прервано"),
    "cancelled": ("cancelled", "отменено"),
    "unknown": ("unknown", "неизвестно"),
    "waiting": ("waiting", "ожидает"),
    "pending": ("pending", "в очереди"),
    "delivered": ("delivered", "доставлено"),
    "sending": ("sending", "отправка"),
    "online": ("online", "в сети"),
    "offline": ("offline", "не в сети"),
    "disabled": ("disabled", "отключён"),
    "no_nodes": ("No computer inventory permission.", "Нет права на просмотр компьютеров."),
    "invalid": ("Choose an available action.", "Выберите действие из списка."),
    "missing": ("Task no longer visible.", "Задача больше недоступна."),
    "denied": ("This client can only read the list.", "Клиенту доступен только список."),
    "pair_unknown": (
        "Confirmation uncertain. Check acpgw devices list and revoke the device if needed.",
        "Нет подтверждения. Проверьте acpgw devices list и при необходимости отзовите доступ.",
    ),
    "expired": ("List changed. Returning to newest.", "Список изменился. Открываю свежие задачи."),
}


_ORDER_HINTS = {
    "faster": ("Lower latency in both checks", "Меньшая задержка в обеих проверках"),
    "available": ("Reachable paths first", "Доступные пути проверены первыми"),
    "mixed": ("Availability and latency", "Учтены доступность и задержка"),
    "configured": ("Configured order kept", "Сохранён настроенный порядок"),
    "pending": (
        "Configured order while collecting samples",
        "Пока мало замеров, сохранён настроенный порядок",
    ),
    "expired": (
        "Configured order after samples expired",
        "Замеры устарели, сохранён настроенный порядок",
    ),
    "unstable": (
        "Configured order after inconsistent checks",
        "Связь нестабильна, сохранён настроенный порядок",
    ),
    "unverified": (
        "Configured order after an inconclusive trust or protocol check",
        "Проверка доверия или протокола не дала ответа, сохранён настроенный порядок",
    ),
}

_PROBE_HINTS = {
    "probe-unsupported": (
        "This relay only supports work traffic.",
        "Посредник не поддерживает проверку.",
    ),
    "auth-required": (
        "WSS responded · no login attempted",
        "Вход WSS доступен · проверка без входа",
    ),
    "relay-busy": (
        "Relay busy. Wait or check maintenance.",
        "Посредник занят. Подождите или проверьте обслуживание.",
    ),
    "relay-denied": (
        "Trust or route refused. Verify both pins and the full path.",
        "Отказ доверия или маршрута. Сверьте сертификаты и всю цепочку.",
    ),
    "exit-down": (
        "Exit offline. Check access from the last relay to the dispatcher.",
        "Выход недоступен. Проверьте путь от последнего узла до диспетчера.",
    ),
    "peer-down": (
        "Neighbor down. Check its address and listener.",
        "Сосед недоступен. Проверьте адрес и порт.",
    ),
    "relay-down": (
        "Relay unavailable. Check each hop for the cause.",
        "Посредник недоступен. Причина неизвестна, проверьте каждый участок.",
    ),
    "wrong-path": (
        "Check the dispatcher path and reverse proxy.",
        "Проверьте путь к диспетчеру и настройки прокси.",
    ),
    "unavailable": (
        "Check the dispatcher and its proxy.",
        "Проверьте диспетчер и прокси.",
    ),
    "wrong-response": (
        "Unexpected response. Check the URL and proxy.",
        "Неожиданный ответ. Проверьте URL и прокси.",
    ),
    "unexpected-accept": (
        "Anonymous connection accepted. Check access controls.",
        "Вход без ключа принят. Проверьте ограничения доступа.",
    ),
    "certificate": (
        "Check the TLS certificate and clock.",
        "Сверьте сертификат TLS и время.",
    ),
    "tls": (
        "Check the TLS settings and port.",
        "Проверьте TLS и порт.",
    ),
    "dns": (
        "Check the DNS record.",
        "Проверьте запись DNS.",
    ),
    "timeout": (
        "Timed out. Check connectivity and proxy timeouts.",
        "Нет ответа. Проверьте соединение и тайм-ауты прокси.",
    ),
    "unreachable": (
        "Check the network and listener.",
        "Проверьте сеть и доступность порта.",
    ),
}


def _safe(value, *, block=False):
    """Treat all server text, including agent answers, as data, never terminal actions."""
    text = redact_text(str(value)).replace("\r\n", "\n")
    return "".join(char if char.isprintable() or (block and char == "\n") else " " for char in text)


def _width(text):
    return sum(
        2 if unicodedata.east_asian_width(c) in {"W", "F"} else 1
        for c in text
        if not unicodedata.combining(c)
    )


def _column(text, width):
    used = _width(text)
    if used <= width:
        return text + " " * (width - used)
    chars = []
    remaining = width - 1
    for char in text:
        size = _width(char)
        if size > remaining:
            break
        remaining -= size
        chars.append(char)
    return "".join(chars) + "…" + " " * remaining


def _local(timestamp):
    return datetime.fromisoformat(timestamp).astimezone().strftime("%Y-%m-%d %H:%M")


class InboxView:
    def __init__(self, language, as_json):
        detected = (locale.getlocale()[0] or "en").lower()
        self.ru = (language or detected).startswith("ru")
        self.as_json = as_json
        self.color = (
            sys.stdout.isatty()
            and "NO_COLOR" not in os.environ
            and os.environ.get("TERM") != "dumb"
            and (os.name != "nt" or "WT_SESSION" in os.environ)
        )

    def _t(self, english, russian):
        return russian if self.ru else english

    def _word(self, name):
        return _WORDS[name][int(self.ru)] if name in _WORDS else _safe(name)

    def _style(self, text, code="1;36"):
        return f"\x1b[{code}m{text}\x1b[0m" if self.color else text

    def _status(self, status, width=None):
        value = self._word(status)
        color = {
            "completed": "32",
            "online": "32",
            "delivered": "32",
            "failed": "31",
            "interrupted": "33",
            "unknown": "33",
            "running": "36",
        }.get(status, "0")
        return self._style(_column(value, width) if width else value, color)

    def _json(self, data):
        if self.as_json:
            print(json.dumps(redact_value(data), indent=2, ensure_ascii=True))
        return self.as_json

    def _title(self, title):
        print_line(self._style(f"ACP  /  {title}"))

    def snapshot(self, data):
        if self.as_json:
            print(json.dumps(redact_value(data), ensure_ascii=True), flush=True)
            return
        clock = datetime.now().astimezone().strftime("%H:%M:%S")
        print_line("\n" + clock + self._t("   Ctrl+C to exit", "   Ctrl+C для выхода"))
        self.page(data)
        sys.stdout.flush()

    def page(self, data, *, number=None):
        if self._json(data):
            return
        rows = data["tasks"]
        title = self._t("Tasks", "Задачи")
        if number is not None:
            title += self._t(f"  ·  page {number}", f"  ·  стр. {number}")
        self._title(title)
        if not rows:
            print_line(self._t("No matching tasks.", "По этим фильтрам задач нет."))
            return
        width = min(shutil.get_terminal_size().columns, 120)
        id_width = max(4, *(_width(_safe(r["id"])) for r in rows))
        wide = width >= 63 + id_width
        agent_width = width - 49 - id_width
        if wide:
            labels = self._t(
                ("Created", "Source", "Agent", "Status"), ("Создано", "Канал", "Агент", "Статус")
            )
            print_line(
                self._style(
                    " #  "
                    + "  ".join(
                        _column(t, w) for t, w in zip(labels, (16, 8, agent_width, 11), strict=True)
                    )
                    + "  ID",
                    "2",
                )
            )
        for i, row in enumerate(rows, 1):
            created = _local(row["created_at"])
            agent, channel, job = (_safe(row[k]) for k in ("agent", "channel", "id"))
            if wide:
                print_line(
                    f"{i:2}  {created}  {_column(channel, 8)}  {_column(agent, agent_width)}"
                    f"  {self._status(row['status'], 11)}  {job}"
                )
            else:
                print_line(f"{i:2}  {self._status(row['status'])}  {job}")
                print_line(f"    {_column(channel + ' / ' + agent, max(10, width - 4)).rstrip()}")
                print_line("    " + self._style(created, "2"))
            if row.get("preview"):
                print_line("    " + _column(_safe(row["preview"]), max(10, width - 4)).rstrip())
            if row.get("recovered_at"):
                print_line("    " + self._style(self._word("result_recovered"), "32"))
            if row.get("needs_approval"):
                label = self._t("Waiting for human approval", "Ожидает подтверждения")
                print_line("    " + self._style(label, "33"))
                for window in row.get("approval_windows") or []:
                    names = ", ".join(window["channels"]) or self._t(
                        "No approvers online", "Некому ответить"
                    )
                    until = datetime.fromisoformat(window["expires_at"]).astimezone()
                    stamp = self._t("until ", "до ") + until.strftime("%Y-%m-%d %H:%M:%S")
                    line = "    " + _safe(names) + "  ·  " + stamp
                    if _width(line) <= width:
                        print_line(line)
                    else:
                        print_line("    " + _safe(names))
                        print_line("    " + stamp)
            if row["delivery"]:
                label = self._t("Delivery", "Доставка")
                print_line(f"    {label}  {self._status(row['delivery'])}")
        if number is None and data["next_before"]:
            cursor = _safe(data["next_before"])
            print_line(self._t("Next page", "Далее") + f"  ·  --before {cursor}")

    def timeline(self, data):
        if self._json(data):
            return
        self._title(self._t("Task history", "История задания") + "  " + _safe(data["id"]))
        width = max(28, shutil.get_terminal_size().columns)

        def lines(value, indent=""):
            for line in textwrap.wrap(
                value, width, initial_indent=indent, subsequent_indent=indent
            ):
                print_line(line)

        if data["truncated"]:
            lines(self._t("Some older events are omitted.", "Часть ранних событий скрыта."))
        for event in data["events"]:
            at = event["at"]
            stamp = (
                datetime.fromisoformat(at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
                if at
                else self._t("time unknown", "время неизвестно")
            )
            lines(stamp + "  ·  " + self._word(event["source"]))
            label = self._word(event["kind"])
            hops = event.get("hops")
            if type(hops) is int:
                path = (
                    self._t("direct", "напрямую")
                    if not hops
                    else self._t("1 relay", "1 посредник")
                    if hops == 1
                    else self._t(f"{hops} relays", f"{hops} посредника")
                )
                label += "  ·  " + path
            lines(label, "  ")
        seen = {e["kind"] for e in data["events"]}
        if "delivery_unknown" in seen or (
            "turn_interrupted" in seen and "result_recovered" not in seen
        ):
            lines(
                self._t(
                    "Check the original task. Do not resend.",
                    "Запрос не повторяйте. Сверьте итог на ПК.",
                )
            )

    def result(self, data):
        if self._json(data):
            return
        self._title(self._t("Task ", "Задача ") + _safe(data["id"]))
        print_line(self._status(data["status"]))
        if data.get("recovered_at"):
            print_line(self._word("result_recovered") + "  " + _local(data["recovered_at"]))
        for key, label in [
            ("prompt", self._t("Question", "Запрос")),
            ("answer", self._t("Saved answer", "Сохранённый ответ")),
        ]:
            value = data[key]
            if value is not None:
                print_line("\n" + self._style(label, "1"))
                print_line(_safe(value, block=True))
            elif key == "answer":
                print_line(self._t("No saved answer.", "Сохранённого ответа нет."))

    def nodes(self, data):
        if self._json(data):
            return
        self._title(self._t("Computers", "Компьютеры"))
        if not data["nodes"]:
            print_line(self._t("No visible computers.", "Нет доступных компьютеров."))
        for node in data["nodes"]:
            print_line(
                f"{self._status(node['status'], 11)}  {_safe(node['id'])}  {_safe(node['name'])}"
            )
            if node.get("link"):
                self._link(node)
            if node.get("role") == "relay":
                print_line("    " + self._t("Relay only · no agents", "Посредник · без агентов"))
            if node.get("aliases"):
                print_line("    " + _safe(", ".join(node["aliases"])))
            if node["agents"]:
                print_line("    " + _safe(", ".join(node["agents"])))

    def _link(self, node):
        link = node["link"]
        current = node["status"] == "online"
        path = link["via"]
        if path is not None:
            label = self._t("Dispatcher", "Диспетчер")
            stops = [label] + [n or self._t("relay", "узел") for n in reversed(path)] + [node["id"]]
            caption = "" if current else self._t("Last path · ", "Последний путь · ")
            print_line(
                "    " + self._style(_safe(caption + " → ".join(stops)), "36" if current else "2")
            )
        facts = []
        if link.get("since"):
            title = (
                self._t("Online since ", "Подключён · ")
                if current
                else self._t("Lost ", "Связь потеряна · ")
            )
            facts.append(title + _local(link["since"]))
        if current and link.get("latency_ms"):
            facts.append(f"RTT {link['latency_ms']}" + self._t(" ms", " мс"))
        if link.get("unavailable"):
            facts.append(
                self._t("Paths unavailable ", "Недоступно путей ") + str(link["unavailable"])
            )
        if facts:
            print_line("    " + _safe("  ·  ".join(facts)))
        if link.get("recovering"):
            print_line(
                self._style(
                    "    "
                    + self._t(
                        "Waiting for stream recovery. Do not resend.",
                        "Ждём восстановления потока без повторной отправки.",
                    ),
                    "33",
                )
            )

        self._health(link)

    def _health(self, link):
        t = self._t
        if reason := _ORDER_HINTS.get(link.get("order_reason")):
            title = t("Last fallback order", "Порядок путей при подключении")
            print_line("    " + title + " · " + t(*reason))
        if at := link.get("last_overflow_at"):
            print_line(
                "    "
                + t(
                    "Stream closed on overflow. Check the task before retrying.",
                    "Поток закрыт при переполнении. Проверьте задание перед повтором.",
                )
                + " · "
                + _local(at)
            )
        health = link.get("health")
        if not health:
            print_line("    " + t("Mesh · no report", "Mesh · нет отчёта"))
            return
        stale = t("Stale", "Устарел")
        facts = [t("Mesh report", "Отчёт mesh"), _local(health["reported_at"])]
        if health["stale"]:
            facts.append(stale)
        if health["capacity"]:
            facts.append(t("Relayed ", "Пересылка ") + f"{health['active']}/{health['capacity']}")
        print_line("    " + " · ".join(facts))
        for field, label in (
            ("busy_at", t("Last busy", "Был занят")),
            ("refused_at", t("Trust or path refused", "Отказ доверия или пути")),
        ):
            if at := health.get(field):
                print_line("      " + label + " · " + _local(at))
        print_line(
            "      " + t("Certificate until ", "Сертификат до ") + _local(health["certificate"])
        )
        for neighbor in health["neighbors"]:
            print_line(
                "        " + _safe(neighbor["node"]) + " · " + _local(neighbor["certificate"])
            )
        for check in health["probes"]:
            via = check["via"]
            path = " → ".join(via) if via else t("Direct", "Напрямую")
            if check.get("hop"):
                path += t(" · hop ", " · участок ") + str(check["hop"])
            values = [
                _safe(path),
                _local(check["checked_at"]),
                str(check["elapsed_ms"]) + t(" ms", " мс"),
            ]
            if check["stale"] or health["stale"]:
                values.append(stale)
            print_line("      " + " · ".join(values))
            hint = _PROBE_HINTS.get(check["result"], ("Unknown", "Нет данных"))
            print_line("        " + t(*hint))

    def pair(self, url, grant, *, link):
        import re

        if not isinstance(url, str) or not re.fullmatch(
            r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/#pair=[A-Za-z0-9_-]{43}", url
        ):
            raise ValueError("invalid HTTPS invitation")
        self._title(self._t("Pair a device", "Подключить устройство"))
        print_line(_safe(grant["name"]) + "  ·  " + url.split("/#")[0])
        scope = grant["computer"] or self._t("all computers", "все компьютеры")
        permissions = ", ".join(grant["permissions"]) or self._t("list only", "только список")
        print_line(_safe(f"{scope}  ·  {', '.join(grant['channels'])}  ·  {permissions}"))
        print_line(
            self._t(
                "Open privately on your device within 2 minutes.",
                "Откройте на своём устройстве в течение 2 минут.",
            )
        )
        if link:
            print_line(url)
        else:
            import segno

            segno.make_qr(url).terminal(out=sys.stdout, compact=True)
        return input(
            self._t(
                "Enter the 6 digits shown on your device or Enter to cancel > ",
                "Введите показанные на устройстве 6 цифр или нажмите Enter для отмены > ",
            )
        ).strip()

    def devices(self, data):
        if self._json(data):
            return
        self._title(self._t("Devices", "Устройства"))
        devices = data.get("devices", [data])
        if not devices:
            print_line(self._t("No active sessions.", "Активных сеансов нет."))
        for device in devices:
            print_line(_safe(device["id"]) + "  " + _safe(device["name"]))
            scope = ", ".join(device["channels"])
            computer = device["computer"] or self._t("all computers", "все компьютеры")
            extra = ", ".join(device["permissions"]) or self._t("list only", "только список")
            print_line("    " + _safe(f"{computer}  ·  {scope}  ·  {extra}"))
            print_line("    " + self._t("Expires ", "До ") + _local(device["expires_at"]))

    def revoked(self, device_id):
        print_line(self._t("Revoked ", "Доступ отозван ") + device_id)

    def notice(self, name):
        print_line(self._word(name))

    def filter_bar(self, options):
        labels = []
        if options.get("attention"):
            labels.append(self._t("Attention only", "Требуют внимания"))
        if options.get("status"):
            labels.append(
                self._t("Running only", "Только в работе")
                if options["status"] == "running"
                else self._word(options["status"])
            )
        if options.get("preview"):
            labels.append(self._t("Previews", "Заголовки"))
        if labels:
            print_line(self._style("  ·  ".join(labels), "33"))

    def action(self, *, count, next_page, previous):
        actions = []
        if count:
            choices = "1" if count == 1 else f"1-{count}"
            actions.append(self._t(f"{choices} open", f"{choices} открыть"))
            actions.append(self._t("t N history", "t N история"))
        if previous:
            actions.append(self._t("p back", "p назад"))
        if next_page:
            actions.append(self._t("n next", "n далее"))
        print_line(
            self._style(
                self._t(
                    "a attention  ·  w running  ·  v previews  ·  m map  ·  i device",
                    "a внимание  ·  w выполняются  ·  v заголовки  ·  m карта  ·  i доступ",
                ),
                "2",
            )
        )
        actions.extend(self._t(("r refresh", "q quit"), ("r обновить", "q выход")))
        print_line(self._style("  ·  ".join(actions), "2"))
        return input("> ").strip().lower()

    def back(self):
        print_line(self._t("\nEnter to return", "\nEnter к списку"))
        input("> ")
