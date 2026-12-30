"""Bilingual diagnostic text shared by the console and inbox."""

ORDER_HINTS = {
    "faster": ("Lower latency in both checks", "Меньшая задержка в обеих проверках"),
    "available": (
        "Two successes raised a path's priority",
        "Два успешных результата повысили приоритет пути",
    ),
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
        "Configured order kept while trust or protocol is unconfirmed",
        "Доверие или протокол не подтверждены. Сохранён заданный порядок.",
    ),
}

PROBE_HINTS = {
    "probe-unsupported": (
        "Automatic check unavailable. This path may still work.",
        "Автоматическая проверка недоступна. Этот путь может работать.",
    ),
    "auth-required": (
        "WSS responded · no login attempted",
        "Получен ответ WSS без авторизации ПК",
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


_EXTRA = {
    "node": ("Computer", "Компьютер"),
    "task": ("Task", "Задача"),
    "connector": ("Local record", "Запись на ПК"),
    "receipt": ("Dispatcher record", "Запись диспетчера"),
    "registration": ("registration", "регистрация"),
    "health": ("health report", "сводка связи"),
    "direct": ("direct", "напрямую"),
    "relay": ("via relay", "через посредника"),
    "transport": ("transport", "связь"),
    "responded": ("response", "ответ"),
    "refused": ("access or route refused", "отказ в доступе или маршруте"),
    "trust": ("trust or TLS", "доверие или TLS"),
    "protocol": ("protocol", "протокол"),
    "agent-check": ("agent check", "проверка агента"),
    "test-report": ("test report", "отчёт тестов"),
    "prepared": ("prepared", "подготовлено"),
    "queued": ("queued", "в очереди"),
    "succeeded": ("succeeded", "успешно"),
    "reachable": ("responded", "получен ответ"),
    "auth-required": ("authentication required", "нужна авторизация"),
    "unavailable": ("unavailable", "недоступен"),
    "incompatible": ("incompatible", "несовместим"),
    "stored": ("copy stored", "копия сохранена"),
    "not_published": ("no publication", "отправка не выбрана"),
    "unconfirmed": ("unconfirmed", "нет подтверждения"),
    "stopped": ("stopped before sending", "остановлено до отправки"),
    "expired": ("expired", "срок истёк"),
    "stopped_unconfirmed": ("stopped, receipt uncertain", "остановлено, приём не подтверждён"),
    "expired_unconfirmed": ("expired, receipt uncertain", "срок истёк, приём не подтверждён"),
    "conflict": ("ID conflict", "конфликт ID"),
    "telegram": ("Telegram", "Telegram"),
    "web": ("WebView", "WebView"),
    "mcp": ("MCP", "MCP"),
    "cli": ("CLI", "CLI"),
}


def _age(seconds, ru):
    if seconds is None:
        return "давность неизвестна" if ru else "age unknown"
    minutes, s = divmod(seconds, 60)
    hours, m = divmod(minutes, 60)
    if hours:
        return f"{hours} ч {m} мин назад" if ru else f"{hours}h {m}m ago"
    if minutes:
        return f"{minutes} мин {s} сек назад" if ru else f"{minutes}m {s}s ago"
    return f"{s} сек назад" if ru else f"{s}s ago"


def lines(row, *, ru, fallback):
    """Render only the normalized fields. Missing observations stay explicit."""

    def t(en, rus):
        return rus if ru else en

    def word(key):
        return _EXTRA[key][ru] if key in _EXTRA else fallback(key)

    source = row["source"]
    header = [word(source), row["computer"], row["task_id"]]
    if row.get("action") and row["action"] != "unknown":
        header.append(word(row["action"]))
    yield "  ·  ".join(item for item in header if item)
    if source == "receipt" and row["delivery"] == "unknown":
        yield t("  No visible copy. Outcome unknown.", "  Видимой копии нет. Исход неизвестен.")
        return

    device, path = row["device"], row["path"]
    if source == "node":
        yield "  " + t("Device", "Устройство") + "   " + word(device["status"])
        yield (
            "  "
            + t("Contact", "Контакт")
            + "   "
            + word(device["contact"])
            + " · "
            + _age(device["age_s"], ru)
        )
        label = (
            t("Path", "Путь") if device["status"] == "online" else t("Last path", "Прежний путь")
        )
        yield f"  {label}   " + word(path["kind"])
        reason = ORDER_HINTS.get(path["order_reason"])
        if reason:
            yield "    " + reason[ru]
        for probe in path["probes"]:
            missing = probe["result"] == "probe-unsupported"
            category = t("no sample", "нет замера") if missing else word(probe["category"])
            values = [word(probe["kind"]), category, _age(probe["age_s"], ru)]
            if probe["matches_path"]:
                values.append(t("same path", "тот же путь"))
            if not missing and probe["elapsed_ms"]:
                values.append(str(probe["elapsed_ms"]) + t(" ms", " мс"))
            if probe["stale"]:
                values.append(t("stale", "устарело"))
            yield "    · " + " / ".join(values)
            hint = PROBE_HINTS.get(probe["result"])
            if hint:
                yield "      " + hint[ru]
        yield t(
            "  Agent and model unverified. No task selected.",
            "  Агент и модель не проверены. Задача не выбрана.",
        )
        return

    if source in ("connector", "receipt"):
        yield t("  Current link unknown.", "  Текущая связь неизвестна.")
    execution = word(row["execution"])
    if row["execution_age_s"] is not None or source in ("connector", "receipt"):
        execution += " · " + _age(row["execution_age_s"], ru)
    yield "  " + t("Execution", "Выполнение") + "   " + execution
    if row.get("needs_approval"):
        yield t("  Waiting for approval.", "  Ожидается разрешение.")
    if row["model_access"] == "disabled":
        yield "  " + t("Agent", "Агент") + "   " + word(row["endpoint"])
        yield t(
            "  Model   unverified · model access disabled for this check",
            "  Модель   не проверялась · для этой проверки доступ отключён",
        )
    delivery = row["delivery"]
    yield "  " + t("Delivery", "Доставка") + "   " + word(row["channel"]) + " · " + word(delivery)
    if source == "receipt":
        yield "  " + t("Receipt", "Приём") + "   " + _age(row["receipt_age_s"], ru)
        yield t(
            "  The PC may still be missing its receipt.", "  Подтверждение могло не дойти до ПК."
        )
    elif (
        delivery.endswith("unconfirmed")
        or delivery == "conflict"
        or row.get("receipt_uncertain")
        or row["execution"] in ("unknown", "interrupted")
    ):
        yield t("  Check the same ID before any new action.", "  Сначала сверьте тот же ID.")
    elif delivery == "failed":
        yield t(
            "  Check delivery separately. Do not rerun the task.",
            "  Проверьте доставку отдельно, без повторного запуска задачи.",
        )
