# ![ACP Gateway](docs/banner.svg)

[English](README.md) · **Русский** &nbsp; / &nbsp; [Сайт](https://lujker.github.io/acp-gateway/?lang=ru) · [Установка](#установка) · [Документация](docs/README.md) · [Версии](https://github.com/Lujker/acp-gateway/releases) · [Поддержать](https://web.tribute.tg/d/WsB)

**Ставьте задачи агентам на своих компьютерах из Telegram.** Выберите ПК
и агента, проверьте запросы доступа с телефона и вернитесь к сохранённому
ответу в удобное время.

[![Лицензия MIT](https://img.shields.io/badge/license-MIT-78f3cc)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-9ac7ff)](https://pypi.org/project/acp-gateway/)
[![PyPI](https://img.shields.io/pypi/v/acp-gateway?color=9ac7ff)](https://pypi.org/project/acp-gateway/)
[![Поддержать через Tribute](https://img.shields.io/badge/♥_Support-Tribute-ffb5ce)](https://web.tribute.tg/d/WsB)

## Попробуйте на примере

Вы запустили сборку на домашнем ПК и вышли из дома. Выберите этот компьютер
в личном чате с ботом и спросите **«Какой тест упал в последней сборке?»**
Если агент попросит доступ к отчёту, проверьте путь к файлу перед подтверждением.
Пропустили ответ? Найдите номер задачи в `/jobs` и откройте результат
командой `/result JOB_ID`.

[**Открыть интерактивный пример**](https://lujker.github.io/acp-gateway/?lang=ru) · [Скачать для работы без сети](docs/index.html)

Попробуйте разрешить и отклонить запрос, затем откройте сохранённый ответ.
Пример работает в браузере без бота, регистрации и обращения к модели.

## Как это работает

Один пакет выполняет две роли. **Диспетчер** на вашем сервере хранит диалоги,
задачи и результаты. **Коннектор** на каждом ПК сам устанавливает соединение
с диспетчером. Агент работает с локальными файлами и инструментами на этом ПК.

| Интерфейс | Возможности |
| --- | --- |
| [Telegram](docs/setup/telegram.md) | Выбор компьютера, агента, диалога и доступной модели, отправка заданий и проверка запросов доступа |
| [CLI](docs/setup/interactive.md) | Настройка шлюза, просмотр задач и подтверждение действий |
| [MCP](docs/setup/hermes.md) | Отправка задач и получение результатов. Запросы доступа подтверждает человек в Telegram или CLI |

Шлюз рассчитан на **одного владельца**. Сообщения проходят через выбранный
канал и диспетчер. Агент может обращаться к внешней модели. Храните секреты
вне чата и оставьте API владельца на localhost.

## Установка

> **Переходите с 0.2.8?** [Сначала сохраните резервную копию диспетчера](docs/setup/update-0.3.0.ru.md).
> При первом запуске 0.3.0 меняет схему базы с 10 на 12. Для возврата
> понадобятся предыдущая версия программы и соответствующая ей копия данных.

Для первого запуска возьмём сервер Ubuntu, компьютер с Windows и Hermes
Desktop, а также личного бота Telegram. Для новой установки подготовьте
[uv](https://docs.astral.sh/uv/getting-started/installation/) и выполните
команды в терминале **на обеих машинах**.

```sh
uv tool install --python 3.12 "acp-gateway==0.3.0"
uv tool update-shell
```

Откройте новый терминал и проверьте версию командой `acpgw version --json`.

1. **На сервере** запустите `acpgw setup`. Выберите роль сервера, настройте
   WSS для подключений ПК и добавьте свой Telegram ID в список доступа бота.
   Отдельно [создайте владельца](docs/setup/connector-pairing.md#dispatcher-owner-bootstrap)
   и запустите службу диспетчера.
2. **На компьютере** запустите `acpgw connect`. Введите ID владельца и
   [адрес диспетчера](docs/setup/self-install-pypi.ru.md#подключение-по-домену).
   Для стандартного пути на порту 443 достаточно домена, например `gw.example.net`.
   Для другого пути укажите полный адрес, например `wss://gw.example.net/acpgw/connect`.
   Открывать входящий порт на ПК не нужно.
   Сверьте номер запроса, компьютер и проверочное значение из
   `/pairing` с [данными на экране ПК](docs/setup/connector-pairing.md#new-connector).
   Подтвердите подключение, настройте [Hermes](docs/setup/hermes-attach.md#interactive-setup-development)
   под той же учётной записью Windows и запустите коннектор.
3. **В чате с ботом** отправьте `/start`, выберите ПК и агента в `/computers`,
   затем создайте диалог через `/new`. Задайте вопрос и откройте `/jobs`.
   Стоимость обращения к модели зависит от тарифа вашего провайдера.

[Подробная установка](docs/setup/self-install-pypi.ru.md) ·
[Docker на VPS](docs/setup/vps-docker.ru.md) ·
[Службы](docs/setup/service.md) · [Подключение ПК](docs/setup/connector-pairing.md)

## Полезные команды

| Задача | Команда |
| --- | --- |
| Найти активные задачи | `/jobs active` |
| Посмотреть запросы доступа | `/approvals` |
| Проверить доставку ответа | `/delivery JOB_ID` |
| Открыть сохранённый результат | `/result JOB_ID` |
| Вернуться к диалогу | `/switch ID` |

[Все команды Telegram](docs/setup/telegram.md) · [Восстановление ответов](docs/setup/telegram-recovery.md)

## Единый центр задач для Telegram, CLI и MCP

Откройте [центр задач](docs/setup/client-hub.ru.md) на диспетчере.
Здесь можно прочитать сохранённый ответ, найти запросы на подтверждение
и проверить, какие сообщения могли потеряться. Просмотр сохраняет статус
доставки и не запускает задание повторно.

```sh
acpgw inbox -i --lang ru
acpgw inbox --attention
acpgw inbox --watch --json
```

Локальному приложению можно [выдать временный доступ на чтение](docs/setup/client-hub.ru.md).
Запросы и события описаны в [OpenAPI](docs/client-v1.openapi.json).
Команда `acpgw addresses` покажет внешний адрес WSS и имена компьютеров без
обращения к сети.

## Версии и поддержка

[Что нового в 0.3.0](docs/releases/0.3.0.md) · [Обновление и откат](docs/setup/update-0.3.0.ru.md)

Начать проще всего с Hermes Desktop. Управляемые профили
[Codex](docs/setup/codex-managed.md) и [Claude Code](docs/setup/claude-code-managed.md)
пока экспериментальные. Отдельно описаны [интеграция с Goose](docs/setup/goose-attach.md)
и [ограничения проекта](docs/project-status.md).

[Сборка из исходников](docs/development.md) · [План развития](road-map.md) ·
[Сообщить об ошибке](https://github.com/Lujker/acp-gateway/issues) · [Лицензия MIT](LICENSE)

Если ACP Gateway помогает вам работать вдали от компьютера, можно
[**поддержать разработку через Tribute**](https://web.tribute.tg/d/WsB).
