# Установка ACP Gateway через uv

[Главная](../../README.ru.md) · [Инструкции](../README.md) · [Обновление](update-0.3.0.ru.md)

## Первая установка 0.3.0

Этот вариант рассчитан на одного владельца, сервер Ubuntu и компьютер
с Windows и Hermes Desktop. Понадобятся свой бот Telegram, адрес сервера
с доверенным TLS-сертификатом и [uv](https://docs.astral.sh/uv/getting-started/installation/).
Для существующей установки используйте [порядок обновления](update-0.3.0.ru.md).

Выполните на обеих машинах, на Windows — в PowerShell от имени пользователя
коннектора.

```sh
uv tool install --python 3.12 "acp-gateway==0.3.0"
uv tool update-shell
```

В новом терминале запустите `acpgw version --json`. Для установки через
uv ожидаются версия `0.3.0`, менеджер `uv` и источник `registry`.

### Сервер Ubuntu

1. Откройте `acpgw setup` и выберите в `base` роль сервера. Настройте
   вход коннекторов и Telegram. Оставьте API владельца на localhost.
   Сохраните токен бота в приватном файле окружения.
2. Если TLS завершается на обратном прокси, направьте **оба** пути WebSocket
   на один вход коннекторов, сохранив полный путь и заголовки переключения
   протокола. Например, для `wss://gateway.example.com/acpgw/connect`
   нужны `/acpgw/connect` и `/acpgw/connect/pair`. При другом пути
   добавляйте `/pair` к нему. Проверьте второй путь отдельно при 404
   во время подключения. [Правила адресации](connector-pairing.md#transport-and-endpoint-discovery).
3. Добавьте свой числовой Telegram ID в список разрешённых пользователей
   бота. Отдельно создайте владельца через мастер или
   `acpgw owner bootstrap --telegram-id ID`, подставив свой ID.
   Проверьте `acpgw owner show`. Для подключения ПК понадобится ID владельца.
   [Как устроены права](connector-pairing.md#dispatcher-owner-bootstrap).
4. Настройте и запустите службу в разделе `service`. Если вы выбрали
   нестандартные пути, сохраняйте те же `--config` и `--env-file` для
   последующих команд. Проверьте `acpgw status`.

### Подключение по домену

В поле **Server connection URL** укажите адрес диспетчера. Замените
`gw.example.net` на своё доменное имя. Проверьте с ПК, что имя указывает на
нужный сервер, а сертификат выдан для этого имени.

| Как настроен сервер | Что ввести на ПК |
| --- | --- |
| Стандартный путь `/connect` и порт 443 | `gw.example.net` |
| [Docker за nginx](vps-docker.ru.md) | `wss://gw.example.net/acpgw/connect` |
| Другой порт и путь с TLS | Например, `wss://gw.example.net:8766/team/connect` |

Мастер по умолчанию использует WSS. Для нестандартного пути введите полный
адрес без окончания `/pair`. Сам ПК может находиться за домашним роутером.
Для исходящего подключения ему не нужны публичное доменное имя и открытый
входящий порт. Имя ПК помогает найти его в списке. При привязке сверяйте
номер и проверочное значение запроса даже при знакомом имени.

Чтобы проверить адрес и псевдонимы компьютеров без обращения к сети,
выполните `acpgw addresses` на сервере. [Настройка имён](client-hub.ru.md#диспетчер-и-имена-компьютеров).

### Компьютер с Windows

1. Запустите `acpgw connect`, укажите WSS-адрес, ID владельца и имя ПК.
   Путь `/pair` мастер добавит сам. Для нового ПК оставьте старый ID компьютера
   пустым.
2. В чате владельца откройте `/pairing`. Сверьте номер запроса, проверочное
   значение, имя и назначение операции с экраном компьютера. Подтвердите
   только свой запрос и завершите мастер на ПК. [Подробно о привязке](connector-pairing.md#new-connector).
3. Для Hermes Desktop запустите `acpgw agents probe hermes` под той же
   учётной записью Windows. В `acpgw agents configure` выберите локальный
   профиль, псевдоним и рабочий каталог. [Настройка Hermes](hermes-attach.md#interactive-setup-development).
   Управляемые профили Codex и Claude Code экспериментальные.
   [Другие профили](telegram-agent-profiles.md).
4. Запустите коннектор и при необходимости настройте
   [автозапуск](service.md). На сервере откройте `acpgw computers status` и проверьте
   подключение ПК и доступность агента.

### Первая задача

Отправьте боту `/start`, выберите компьютер и агента в `/computers`,
затем создайте диалог через `/new`. Отправка запроса агенту может быть
платной. Если ответ задержался, найдите задачу в `/jobs`, проверьте
`/delivery JOB_ID` и запросите `/result JOB_ID`. Повторная отправка
исходного сообщения может запустить ещё одну задачу.

[Команды версии 0.3.0](https://github.com/Lujker/acp-gateway/blob/v0.3.0/docs/setup/telegram.md) ·
[Центр задач](client-hub.ru.md) · [Восстановление](maintenance.md)

---

<details>
<summary>Архив для старых установок 0.2.0</summary>

## Историческая инструкция 0.2.0

Для обновления существующей установки до **0.2.1** используйте
[точный порядок Docker + uv](update-0.2.1.ru.md).

Версия исходной инструкции — **0.2.0**. Один пакет `acp-gateway` устанавливается на
VPS и ПК; роль выбирается в базовой настройке. Git checkout, Docker и скачивание
wheel/lock файлов для обычной установки не нужны.

## 1. Установка на Ubuntu

Под обычным SSH-пользователем (в текущей установке `gatewayuser`, Ubuntu 22.04.5):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv tool install --python 3.12 "acp-gateway==0.2.0"
uv tool update-shell
export PATH="$(uv tool dir --bin):$PATH"
acpgw version --json
```

Ожидается version `0.2.0`, manager `uv`, source `registry`.
Python и зависимости предоставляет uv. Существующую установку обновляем по
разделу ниже; повторная установка не означает повторную настройку.

## 2. Меню setup

```bash
acpgw setup
```

Меню показывает разделы для выбранной роли. На чистой установке доступны `base` и `exit`.
Выбрать номер или название раздела. Изменения сохраняются только после
подтверждения выбранного раздела. После завершения или отмены вернётся меню.
Открытие меню и `exit` сами по себе ничего не создают.

| Раздел | Что настраивается |
| --- | --- |
| base | Первичная настройка роли и сети; не требует агентов или Telegram |
| gateway | API/connector listener; без повторной настройки других разделов |
| agents | Профили на ПК агента; диспетчеру передаются автоматически |
| connection | Исходящее подключение ПК к диспетчеру |
| telegram | Bot token, разрешённые user IDs и progress status |
| hermes | Подключение gateway MCP к локальному Hermes Agent |
| computers | Выпуск/ротация/отзыв отдельных ключей компьютеров |
| agent-tools | Отдельные команды установки/provider/службы локального Goose |
| service | Установка, запуск и автозапуск службы или Windows task |
| policy | Разрешённые действия и лимиты prompt/response/approval |
| rate-limits | Ограничение числа запросов |
| retention | Сроки хранения истории и audit |
| logging | Уровень, формат, файл и ротация логов |
| check | Проверка конфигурации; live probes запускаются только по выбору |

Раздел можно открыть напрямую:

```bash
acpgw setup --section base --role server
acpgw setup --section telegram
acpgw setup --section agents
```

`--role` применяется в базовой настройке. Для конкретной конфигурации:

```bash
acpgw --config "$HOME/.config/acp-gateway/config.yaml" --env-file "$HOME/.config/acp-gateway/.env" setup
```

`--config-dir` у setup выбирает другой каталог. Все действия меню сохраняют
выбранные YAML/env пути. `setup --non-interactive` сохраняет прежний режим
создания templates для автоматизации. `--section all` — явный совместимый
общий мастер старых workflows, для обычной настройки он не требуется.

## 3. Первичная настройка VPS

В меню выбрать `base`, роль `server`:

| Вопрос | Ответ для текущего IP-теста |
| --- | --- |
| Local API/MCP port | 8765 |
| Connector listen address | **0.0.0.0**, ввести явно |
| Connector port / URL path | 18766 / /acpgw/connect |
| TLS certificate path | пусто |
| Allow unencrypted public test ingress? | yes |
| Save these settings? | yes |

Этот шаг завершится без вопросов о Windows, агенте, Telegram или автозапуске.
Можно выбрать `exit` и вернуться к остальным настройкам позже.
Текущий временный маршрут — `ws://SERVER_IP:18766/acpgw/connect`; TCP 18766
открыт для всех по решению владельца из-за динамических IP домашних ПК.
Owner API 8765 остаётся на loopback. Для постоянного WSS/переноса будет другой этап.

## 4. Отдельные шаги на VPS

- `telegram`: включить бот, скрыто ввести token, указать числовой ID владельца.
  Один бот обслуживается одним polling process; старый polling остановить отдельно.
- `computers` → `enroll`: ID первого ПК `home`, display name по желанию.
  Default ключ — `~/.config/acp-gateway/enrollment/home.key`; файл создаётся
  приватно, в чат его не присылать. Для второго ПК отдельный ID и ключ.
- `service` → `install`, затем `enable`. Это отдельное действие, настройка
  Telegram/агентов сама по себе автозапуск не устанавливает.
- `check`: проверить конфигурацию и по желанию подключения.

Можно запустить сервер без агентов. После подключения коннектора rc4 маршрут
`home/hermes` появится автоматически, включая Telegram, CLI и MCP. Профиль и
Windows cwd вводятся только на ПК. Каталог сохраняется после отключения ПК
и перезапуска диспетчера; это не означает доступность отключённого агента.

Регистрация компьютера по ключу остаётся отдельной операцией. Автоматический
pairing и user/workspace ownership относятся к следующему этапу.

Для systemd user после выхода из SSH/reboot:

```bash
sudo loginctl enable-linger "$USER"
loginctl show-user "$USER" -p Linger
```

Ожидается `Linger=yes`. Если нет user bus, сначала разбираем ошибку.
Работающую службу не дублируем foreground `start/serve`.

## 5. Windows/Hermes

Обычная PowerShell под пользователем Hermes, не WSL:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

В новом окне проверить `uv --version`. Для фонового Windows запуска нужен
uv не ниже 0.12.4; при старой версии сначала `uv self update`. В старом uv
виртуальный `pythonw.exe` мог открывать консоль; исправление описано в
[официальном changelog](https://github.com/astral-sh/uv/blob/main/changelogs/0.12.x.md).

```powershell
uv tool install --python 3.12 --managed-python 'acp-gateway==0.2.0'
uv tool update-shell
$Acpgw = Join-Path ((uv tool dir --bin).Trim()) 'acpgw.exe'
& $Acpgw version --json
& $Acpgw agents probe hermes --role desktop-serve --json
$Cfg = Join-Path $env:LOCALAPPDATA 'acpgw-connector'
& $Acpgw setup --config-dir $Cfg --role connector
```

В rc5 Windows logging и фоновый запуск задачи исправлены; дополнительные
зависимости через `--with` не нужны.

Hermes Desktop должен быть открыт как приложение, provider/model настроены;
probe ожидает `ready`. Автозапуск Desktop настраивается отдельно: ярлык
`Hermes Desktop.lnk` в пользовательской папке `shell:startup` должен запускать
GUI `Hermes.exe`. Запуск `hermes gateway run` не открывает Desktop. Коннектор
запускается после входа этого же пользователя в Windows и ожидает Hermes.

Служба использует `pythonw.exe`, пишет приватный журнал и не открывает консоль.
Для среды, созданной старым uv до 0.12.4, обновить uv до обновления пакета.
После обновления с rc4 один раз переустановить задачу (`service install`) перед
`service enable`, чтобы заменить прежний запуск `python.exe` на `pythonw.exe`.

В меню сначала `base`: создаст приватную конфигурацию без обязательного соединения.
Затем выйти, приватно скопировать ключ с VPS (SSH_USER/SERVER_IP заменить):

```powershell
scp SSH_USER@SERVER_IP:.config/acp-gateway/enrollment/home.key (Join-Path $Cfg 'home.key')
& $Acpgw setup --config-dir $Cfg
```

- `agents`: тип Hermes, alias `hermes`, реальная существующая папка проекта на этом ПК,
  discovery directory из probe,
  existing instance `desktop-serve`, фактический profile.
- `connection`: `ws://SERVER_IP:18766/acpgw/connect`, test yes, ID `home`,
  key file — полный `$Cfg\home.key`. Эти два раздела можно проходить в любом порядке.
- `service`: install, затем enable, когда оба раздела готовы.

Telegram на connector отключён. Входящие порты на Windows не нужны.
Входящий TCP 18766 нужен только на диспетчере. Запуск незавершённого connector
откажет с указанием недостающей настройки, не зарегистрирует пустой manifest.

На VPS: `acpgw computers status`. Затем в Telegram `/start`, `/agent`,
`/agent home/hermes`, `/new` и текст «Ответь одним словом PONG».
Это реальный вызов модели. Второй ПК подключаем после первого, с отдельным
computer ID/key. Маршрут создаётся автоматически. Reboot/logon/sleep/network, model/approvals и перенос/WSS
проверяются отдельными этапами.

## 6. Обновление до 0.2.0 через uv

Сначала обновить диспетчер, затем коннекторы. Коннектор rc4 объявляет metadata
через hello v2; старый диспетчер его не примет. Диспетчер rc4 принимает старые
коннекторы через hello v1 с прежними ручными маршрутами. Адреса агентов и
история сохраняются; повторно выпускать ключ `home` не нужно.

Для установки без работающей службы:

```bash
uv tool install --upgrade --python 3.12 "acp-gateway==0.2.0"
acpgw version --json
acpgw config check
```

Сначала выйти из старого мастера через Ctrl+C. Настройка хранится вне uv tool,
повторный setup не требуется для самого обновления. Команда выше намеренно
заменяет исходное ограничение версии, включая `==0.2.0rc4`: `uv tool upgrade acp-gateway` сохраняет прежнее
ограничение и может оставить прежнюю версию.

Для уже работающих служб/активных jobs сначала завершить работу и штатно
остановить процессы. Управляемое обновление/rollback с сохранением состояния
службы — `acpgw update --version 0.2.0 --with-services`; подробности в
[distribution.md](distribution.md). Прямые uv-команды не выполняют lifecycle
проверки приложения. Не обновлять tool environment во время работы connector.


Если служба уже работает, сначала завершить jobs. Для прямого обновления через uv
на Linux: `acpgw service stop`, команда uv выше, затем `acpgw service start`.
На Windows: `acpgw --config "$Cfg\config.yaml" service --role connector disable`,
`uv tool install --upgrade --python 3.12 --managed-python 'acp-gateway==0.2.0'`,
затем `acpgw --config "$Cfg\config.yaml" service --role connector install` и
`acpgw --config "$Cfg\config.yaml" service --role connector enable`.
Указывать фактические config/env пути при нестандартной установке. Не запускать
второй процесс вручную поверх службы. После обновления: `version --json`,
`config check`, `service status`; на VPS — `computers status` и `agents list`.

Рабочая папка является cwd новых сессий, а не песочницей файлового доступа.
Перед её изменением завершить активную работу. Существующие диалоги хранят
свой cwd: после смены папки создавать новый диалог, старый не переносится автоматически.
Смена alias или computer ID создаёт другой адрес; для сохранения привязки истории
оставлять прежние `home` и `hermes`.

`doctor` проверяет сохранённую настройку без сети. `doctor --live` дополнительно
проверяет API, Telegram getMe, TCP/TLS диспетчера и observer/initialize агента;
не создаёт диалоги, не отправляет prompts и не подтверждает действия. TCP/TLS
доступность сама по себе не подтверждает регистрацию: смотреть `computers status`.
Для изменения работающего Windows connector сначала выполнить `service disable`,
изменить нужный раздел setup, затем `service enable`.


В rc6 для штатного обновления работающей установки предусмотрен
`acpgw update --version 0.2.0 --with-services` с фактическими config/env путями.
Сначала dispatcher, затем каждый connector. На Windows сохраняется роль connector;
при необходимости указать `--service-role connector`. После операции проверить
`update --status`, `version --json` и `service status`.
`update --stable --with-services` ищет только более новую стабильную PyPI версию;
RC нужно выбирать через --version. При отсутствии новой stable пакет/службы не
меняются. Telegram панель rc6 — `/menu`; cold resume после connector restart
остаётся вне MVP, следующий prompt отправлять из нового `/new` диалога.

</details>
