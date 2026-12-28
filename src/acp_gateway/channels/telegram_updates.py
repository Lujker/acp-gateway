"""Human-only update inventory; no agent tool can execute management actions."""

# ruff: noqa: RUF001

import asyncio

from acp_gateway.channels.telegram_pages import panel_part, panel_window
from acp_gateway.core import GatewayError
from acp_gateway.updates import RELEASE_ERRORS, editable_connector

_RESULT_ICONS = {
    "awaiting_confirmation": "🕓",
    "dispatching": "⏳",
    "queued": "⏳",
    "running": "⏳",
    "succeeded": "✅",
    "failed": "❌",
    "unknown": "❔",
    "cancelled": "⏹",
}


def _short(text, limit):
    # PC names often share a long prefix. Keep the distinguishing suffix in buttons.
    if len(text) <= limit:
        return text
    end = limit // 2
    return text[: limit - end - 1] + "…" + text[-end:]


def _history_label(row):
    name = "Диспетчер" if row["role"] == "dispatcher" else f"ПК {_short(row['target'], 31)}"
    icon = _RESULT_ICONS.get(row["status"], "❔")
    return f"{icon} {name} → {_short(row['version'], 18)}"


def _target_text(target):
    is_pc = target["role"] == "connector"
    label = f"ПК {target['target']}" if is_pc else "Диспетчер"
    report = target["report"]
    if report is None:
        state = {
            "offline": "не в сети",
            "unsupported": "старому коннектору требуется локальное обновление",
        }.get(target["state"], "версия временно недоступна, обновите список")
        return f"{label}: {state}"
    git = is_pc and editable_connector(report)
    platform = {"win32": "Windows", "linux": "Linux", "darwin": "macOS", "other": "другая ОС"}
    managers = {"docker": "Docker", "binary": "файл", "unmanaged": "вручную", "uv": "uv"}
    manager = "Git" if git else managers[report.manager]
    lines = [f"{label}: {report.installed_version} ({manager}, {platform[report.platform]})"]
    if git:
        lines.append(
            "Fast-forward до тега версии. Сохраните локальные правки в Git."
            if report.can_update
            else "Разрешите эту копию на ПК через updater --init --git-checkout."
        )
    if report.platform == "darwin":
        lines.append("Для macOS доступно только ручное обновление.")
    elif report.manager == "binary":
        lines.append("Замените исполняемый файл вручную после остановки службы.")
    elif not report.can_update:
        if is_pc:
            lines.append(f"Updater недоступен. Проверьте /diagnostics {target['target']}.")
        elif report.manager == "docker":
            lines.append("Updater недоступен. Проверьте службу обновлений на сервере.")
        else:
            lines.append("Updater недоступен. Проверьте настройки обновлений диспетчера.")
    if target["newer_stable"]:
        lines.append(f"Доступно обновление до {target['available_version']}.")
    if target.get("artifact_state") == "unpublished":
        lines.append(
            "Образ этой версии ещё не опубликован."
            if report.manager == "docker"
            else "Пакет этой версии ещё не опубликован."
        )
    elif target.get("artifact_state") == "unavailable":
        lines.append("Не удалось проверить доступность файлов этой версии.")
    if report.manager == "docker":
        lines.append("За Docker отвечает внешний updater на сервере.")
    return "\n".join(lines)


class Updates:
    async def _update_notifications(self):
        while True:
            try:
                await self._update_notifications_once()
            except Exception as exc:
                self._log.warning(
                    "Telegram update notification unavailable", error_type=type(exc).__name__
                )
            await asyncio.sleep(3)

    async def _update_notifications_once(self):
        service = self.update_service
        for chat in sorted(self._chats & set(self.settings.allowed_user_ids)):
            actor = f"{self.namespace}:{chat}"
            for candidate in service.journal.notification_candidates(actor):
                row = await service.status(actor, candidate["id"])
                status = row["status"]
                if status not in {"succeeded", "failed", "unknown"}:
                    continue
                if service.journal.notice(row["id"], status) is not None:
                    continue
                # An interrupted or ambiguous Telegram send must not generate automatic duplicates.
                service.journal.notice(row["id"], status, "unknown")
                label = "диспетчера" if row["role"] == "dispatcher" else f"ПК {row['target']}"
                state = {
                    "succeeded": "завершено",
                    "failed": "не завершено",
                    "unknown": "исход неизвестен. Не запускайте установку повторно",
                }[status]
                await self._send(
                    chat,
                    f"Обновление {label} до {row['version']}: {state}.\n"
                    f"Проверить: /update_status {row['id']}",
                )
                service.journal.notice(row["id"], status, "delivered")

    async def _updates(self, chat, command, argument):
        if command in {
            "/update_prepare",
            "/update_confirm",
            "/update_cancel",
            "/update_status",
            "/update_history",
        }:
            await self._update_action(chat, command, argument)
            return True
        if command not in {"/updates", "/updates_check"}:
            return False
        if self.update_inventory is None:
            raise GatewayError("Панель обновлений недоступна в этой конфигурации.")
        try:
            parts = (argument or "0").split()
            if (
                len(parts) not in {1, 2}
                or len(parts[0]) > 3
                or not parts[0].isascii()
                or not parts[0].isdigit()
                or int(parts[0]) > 100
            ):
                raise ValueError
            page = int(parts[0])
            part = panel_part(parts[1]) if len(parts) == 2 else 1
        except ValueError:
            raise GatewayError("Откройте /updates для просмотра обновлений.") from None
        failed = False
        if command == "/updates_check":
            try:
                await self.update_inventory.check_release()
            except RELEASE_ERRORS:
                failed = True
        try:
            inventory = await self.update_inventory.targets(page=page)
        except (OSError, ValueError):
            raise GatewayError("Не удалось прочитать версии. Повторите /updates позже.") from None
        targets = inventory["targets"]
        latest = inventory["latest"]
        blocks = [_target_text(target) for target in targets]
        destination = self._destination_text(chat)
        window, section, nav = panel_window(
            [len(block) for block in blocks],
            part,
            f"/updates {page}",
            destination=destination,
            reserved=400,
            previous=f"/updates {page - 1}" if page else None,
            following=f"/updates {page + 1}" if inventory["more"] and page < 100 else None,
        )
        group = f" · стр. {page + 1}" if page or inventory["more"] else ""
        lines = [f"Обновления диспетчера и компьютеров{group}{section}"]
        if failed:
            lines.append("Не удалось проверить версию. Предыдущие данные сброшены.")
        elif latest:
            lines.append(f"Последняя проверенная стабильная версия: {latest}")
        else:
            lines.append("Нажмите «Проверить версии», чтобы узнать о новых выпусках.")
        lines.extend(blocks[window])
        if (
            command == "/updates_check"
            and latest
            and (
                not any(target.get("newer_stable") for target in targets)
                or any(t.get("artifact_state") == "unpublished" for t in targets[window])
            )
        ):
            lines.append(
                "PyPI может обновиться с задержкой. Если выпуск свежий, повторите проверку позже."
            )
        lines.append("Установка не запускается автоматически. Выберите цель и подтвердите версию.")
        position = f"{page} {part or 'last'}"
        rows = [
            [
                ("🔎 Проверить версии", f"/updates_check {position}"),
                ("↻ Обновить список", f"/updates {position}"),
            ]
        ]
        if self.update_service is not None:
            for target in targets[window]:
                report = target["report"]
                if not failed and report and report.can_update and target["newer_stable"]:
                    label = "диспетчер" if target["role"] == "dispatcher" else target["target"]
                    rows.append(
                        [
                            (
                                f"⬆ Обновить {_short(label, 45)}",
                                f"/update_prepare {target['role']} {target['target']}",
                            )
                        ]
                    )
            rows.append([("📋 История обновлений", "/update_history")])
        if nav:
            rows.append(nav)
        await self._panel(
            chat, "\n\n".join(lines), rows + self._back_rows(), destination=destination
        )
        return True

    async def _update_action(self, chat, command, argument):
        service = self.update_service
        if service is None:
            raise GatewayError("Управление обновлениями недоступно в этой конфигурации.")
        actor = f"{self.namespace}:{chat}"
        if command == "/update_history":
            rows = service.journal.recent(actor=actor)
            await self._panel(
                chat,
                "История обновлений вашего чата" + ("" if rows else " пуста."),
                [
                    [
                        (
                            _history_label(row),
                            f"/update_status {row['id']}",
                        )
                    ]
                    for row in rows
                ]
                + self._back_rows(),
            )
            return
        if command == "/update_prepare":
            parts = argument.split()
            if len(parts) != 2:
                raise GatewayError("Выберите компьютер в /updates.")
            row = await service.prepare(actor, *parts)
        elif command == "/update_confirm":
            row = await service.confirm(actor, argument)
        elif command == "/update_cancel":
            row = service.cancel(actor, argument)
        else:
            row = await service.status(actor, argument)
        await self._update_operation_panel(chat, row)

    async def _update_operation_panel(self, chat, row):
        labels = {
            "awaiting_confirmation": "Ожидает вашего подтверждения",
            "dispatching": "Запрос передаётся службе обновлений",
            "queued": "Запрос в очереди на обновление",
            "running": "Обновление выполняется",
            "succeeded": "Обновление завершено",
            "failed": "Обновление не завершено",
            "unknown": "Исход пока неизвестен",
            "cancelled": "Подтверждение закрыто",
        }
        reasons = {
            "disabled": "Обновление отключено локально.",
            "unsupported": "Способ установки не поддерживается.",
            "busy": (
                "Компьютер занят. После завершения работы нужна новая явная команда; "
                "отложенной установки нет."
            ),
            "expired": "Срок подтверждения истёк.",
            "stale": "Компьютер, подключение или версия изменились.",
            "conflict": "Параметры операции не совпали.",
            "version_not_allowed": "Версия не разрешена локальной политикой updater.",
            "failed": "Проверьте локальное состояние updater и службы.",
            "unknown": (
                "Не запускайте установку повторно. Обновление статуса не повторяет установку."
            ),
            "rolled_back": "Восстановлены предыдущий образ и база данных.",
            "worker_stopped": "Служба обновлений не запущена или недоступна.",
            "activity_unknown": (
                "Состояние активности не удалось подтвердить; проверьте коннектор на ПК."
            ),
            "activity_uncertain": "Есть работа с неизвестным исходом; проверьте её на ПК.",
            "maintenance_reserved": "Коннектор зарезервирован для обслуживания.",
            "agent_unsupported": "Один из агентов не поддерживает безопасную проверку активности.",
            "connector_stopped": "Служба коннектора не запущена.",
        }
        target = "Диспетчер" if row["role"] == "dispatcher" else f"Компьютер {row['target']}"
        text = (
            f"Обновление: {target}\n{row['current_version']} → {row['version']}\n"
            f"{labels[row['status']]}\nОперация: {row['id']}"
        )
        if row["reason"]:
            text += "\n" + reasons[row["reason"]]
        if row["role"] == "connector" and row["reason"] in {
            "busy",
            "activity_uncertain",
            "maintenance_reserved",
            "agent_unsupported",
        }:
            try:
                dispatcher = self.connector_dispatcher
                computer = (
                    next(
                        (
                            item
                            for item in dispatcher.status()
                            if item["computer_id"] == row["target"]
                        ),
                        None,
                    )
                    if dispatcher
                    else None
                )
                if computer and computer.get("connected") and computer.get("runtime_diagnostics"):
                    result = await asyncio.wait_for(
                        dispatcher.runtime(row["target"], 1, action="diagnostics"), 2
                    )
                    if result.status == "ok" and result.diagnostics is not None:
                        diag = result.diagnostics
                        states = {
                            "idle": "свободен",
                            "busy": "занят",
                            "uncertain": "исход работы неизвестен",
                            "reserved": "зарезервирован",
                            "unsupported": "есть неподдерживаемый агент",
                            "unknown": "не подтверждено",
                        }
                        text += (
                            f"\nТекущее состояние: {states[diag.maintenance]}; "
                            f"задач {diag.running}, запросов {diag.requests}, "
                            f"подтверждений {diag.approvals}, запусков/очисток {diag.opening}."
                        )
            except Exception as exc:
                # A diagnostic is advisory and must not change the durable outcome.
                self._log.warning("update activity unavailable", error_type=type(exc).__name__)
        rows = []
        if row["role"] == "connector" and row["status"] in {"failed", "unknown"}:
            rows.append([("🔎 Диагностика ПК", f"/diagnostics {row['target']}")])
        if row["status"] == "awaiting_confirmation":
            destination = (
                "диспетчера" if row["role"] == "dispatcher" else f"компьютера {row['target']}"
            )
            text += (
                f"\n\nПодтвердите обновление {destination} до версии {row['version']}. "
                "Если есть активные задачи, установка не начнётся. "
                "Когда они завершатся, потребуется новая явная команда.\n\n"
                "После перезапуска продолжение диалога может быть недоступно. "
                "При необходимости выберите агента заново или создайте новый диалог. "
                "Результат останется в истории обновлений."
            )
            rows += [
                [
                    ("✅ Подтвердить", f"/update_confirm {row['id']}"),
                    ("Отмена", f"/update_cancel {row['id']}"),
                ]
            ]
        rows += [
            [
                ("↻ Обновить статус", f"/update_status {row['id']}"),
                ("📋 История", "/update_history"),
            ]
        ]
        await self._panel(chat, text, rows + self._back_rows())
