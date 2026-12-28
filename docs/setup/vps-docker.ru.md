# Диспетчер на VPS в Docker

Как поднять диспетчер ACP Gateway в Docker на своём VPS и как перенести туда
уже работающий нативный диспетчер (`uv tool` + служба systemd) без повторной
регистрации компьютеров. Коннекторы на ПК остаются как есть: меняется только
адрес диспетчера.

Пошаговая первая приёмка с двумя компьютерами и Telegram —
[VPS runbook](vps-acceptance.ru.md); здесь — постоянное развёртывание.

## 1. Какой вариант выбрать

| Вариант | Когда | Compose-файлы | Адрес для коннекторов |
| --- | --- | --- | --- |
| **За reverse proxy хоста** | На VPS уже работает nginx (или другой прокси) в Docker со своим доменом и сертификатом | `compose.yaml` + `compose.proxy.yaml` | `wss://ВАШ_ДОМЕН/acpgw/connect` |
| Свой nginx с TLS | Порт 443 свободен, сертификат кладёте сами | `compose.yaml` + `compose.nginx.yaml` | `wss://ВАШ_ДОМЕН/acpgw/connect` |
| Прямой порт | Только проверка: соединение **не шифруется** | `compose.yaml` + `compose.direct.yaml` | `ws://IP:18766/acpgw/connect` |

Во всех вариантах owner API и MCP остаются на `127.0.0.1` внутри
контейнера, наружу выходит только вход коннекторов. Контейнер работает без
root, с файловой системой только на чтение, без capabilities и с лимитами
512 МБ памяти и одного CPU.

Свой nginx и прямой порт описаны в [VPS runbook](vps-acceptance.ru.md),
разделы 2 и 5. Ниже — вариант за reverse proxy и перенос.

## 2. Подготовка

Нужны Linux, Docker Engine с Compose v2, Git и Python 3. Для обновлений из
Telegram на хосте также нужны `uv`, работающий пользовательский systemd и
доступ владельца развёртывания к Docker. Запускайте подготовку от обычного
пользователя, которому будут принадлежать файлы и служба.

В примере используется [релиз 0.2.8](https://github.com/Lujker/acp-gateway/releases/tag/v0.2.8)
и сеть уже работающего прокси. Для другого варианта выберите его файл из
таблицы. Имя в `--compose-file` задаётся относительно `deploy/docker/`.

```bash
git clone --branch v0.2.8 https://github.com/Lujker/acp-gateway.git ~/projects/acp-gateway
cd ~/projects/acp-gateway
python3 deploy/docker/prepare.py --compose-file compose.proxy.yaml
cd deploy/docker
docker compose build
```

Скрипт сохраняет существующие файлы. В `runtime/` лежат настройки и токены,
в `state/` база и очередь обновлений, в `.env` UID/GID и параметры Compose.
На хосте создаётся `private-updater/` с политикой, помощником и резервными
копиями. Не копируйте его в контейнер и не добавляйте в Git. У старых тегов
проверьте исключения перед `git add`. Сборка использует только файлы проекта.

Состояние `prepared` до запуска контейнера ожидаемо. Помощник сможет
проверить версию после настройки сети прокси и запуска диспетчера. Если
обновления с хоста не нужны, передайте `--no-updater` при подготовке.
Этот флаг пропускает установку помощника и сохраняет уже существующие службы.
Для отключения обновлений в самом Gateway задайте `updates.enabled: false`.

## 3. За reverse proxy хоста

### 3.1 Сеть прокси

Узнайте Docker-сеть, в которой работает контейнер прокси, и допишите её имя
в `deploy/docker/.env`:

```bash
docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' ИМЯ_КОНТЕЙНЕРА_ПРОКСИ
echo 'ACPGW_PROXY_NETWORK=имя_сети' >> .env
```

`compose.proxy.yaml` подключает диспетчер к этой сети под именем
`acpgw-dispatcher` и не публикует портов на хосте. Сеть должна существовать
заранее: Compose диспетчера её не создаёт и не удаляет.

Диспетчер окажется в одной сети с остальными контейнерами прокси. Если там
есть сервисы, которых он не должен видеть, заведите отдельную сеть только для
прокси и диспетчера и подключите к ней контейнер прокси.

### 3.2 Путь в прокси

Укажите в HTTPS-сервере прокси два точных пути на один вход коннекторов.
Основное соединение использует `/acpgw/connect`. Мастер подключения нового
компьютера добавляет к нему `/pair`. **В образце из тега v0.2.8 второго пути
нет.** При установке из него дополните файл на хосте по примеру ниже.
Это также относится к файлу, смонтированному в собственный nginx из Compose.

В контейнере nginx для переменного адреса нужен `resolver 127.0.0.11`
в блоке `http {}` или выбранном `server {}`. В
[образце](../../deploy/docker/nginx-location.conf.example) для заголовка
`Connection` используется [map](../../deploy/docker/nginx.conf.example).
В примере ниже для обоих путей явно указано
[переключение на WebSocket](https://nginx.org/en/docs/http/websocket.html).
Если диспетчер не запущен, прокси может стартовать и вернуть 502 на запрос.

```nginx
location = /acpgw/connect {
    set $acpgw_ingress acpgw-dispatcher:8766;
    proxy_pass http://$acpgw_ingress;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Authorization $http_authorization;
    proxy_set_header X-ACP-Computer $http_x_acp_computer;
    proxy_buffering off;
    proxy_read_timeout 120s;
    proxy_send_timeout 120s;
    proxy_connect_timeout 5s;
}

location = /acpgw/connect/pair {
    set $acpgw_ingress acpgw-dispatcher:8766;
    proxy_pass http://$acpgw_ingress;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_buffering off;
    proxy_read_timeout 120s;
    proxy_send_timeout 120s;
    proxy_connect_timeout 5s;
}
```

Проверьте `connector.connect_path` в `runtime/gateway.yaml`. Если он отличается,
измените оба пути, сохранив суффикс `/pair` у второго. При 404 во время привязки
сначала проверьте вторую секцию. Оставьте оба пути только в HTTPS-сервере.
Коннектор шлёт пульс
каждые 20 секунд, поэтому таймаута 120 секунд хватает; если перед прокси
стоит ещё один L4-прокси, его таймаут должен быть не меньше.

### 3.3 Настройка и запуск

В `runtime/gateway.yaml`:

```yaml
data_dir: /data
connector:
  enabled: true
  host: 0.0.0.0        # внутри контейнера; наружу порт не публикуется
  port: 8766
  connect_path: /acpgw/connect
```

TLS на самом диспетчере не нужен (`tls_cert`/`tls_key` не задавайте): его
снимает прокси. В `runtime/gateway.env` — токен Telegram-бота и токены
owner API и MCP. Затем:

```bash
docker compose -f compose.yaml -f compose.proxy.yaml config --quiet
docker compose -f compose.yaml -f compose.proxy.yaml run --rm --no-deps gateway config check
docker compose -f compose.yaml -f compose.proxy.yaml up -d
docker compose -f compose.yaml -f compose.proxy.yaml ps
```

Проверка снаружи без ключа — ответ диспетчера, а не 404 или 502 прокси:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' https://ВАШ_ДОМЕН/acpgw/connect
```

## 4. Перенос нативного диспетчера в Docker

Компьютеры хранятся в `gateway.db` только хешами ключей, поэтому после
переноса базы ключи на ПК остаются действительными. Новый диспетчер должен
быть **той же версии или новее** — базу старой версией не открывать.

1. Подготовьте Docker-развёртывание по разделам 2–3, но **не запускайте**.
2. На старом сервере остановите службу: `systemctl --user stop acp-gateway`.
   Telegram-бот может опрашивать только один процесс, и база не должна
   меняться во время копирования.
3. Перенесите три вещи (пути старой установки показывает `acpgw paths`):
   - `config.yaml` → `runtime/gateway.yaml`, и в нём: добавить
     `data_dir: /data`; у `connector` поставить `host: 0.0.0.0`,
     `port: 8766`, убрать `tls_cert`/`tls_key`, оставить `connect_path`;
     у `gateway` оставить только `port` (host внутри контейнера — loopback);
   - `.env` → `runtime/gateway.env` (права `0600`);
   - `gateway.db` → `state/gateway.db` согласованной копией вместе с
     журналом WAL:

     ```bash
     python3 -c 'import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()' \
       ~/.local/share/acp-gateway/gateway.db /tmp/gateway.db
     ```

     Файл скопировать в `state/`, владельцем сделать пользователя из `.env`
     (`ACPGW_UID`), права `0600`.
4. Запустите диспетчер в Docker (раздел 3.3) и проверьте, что компьютеры на
   месте: `acpgw computers list` (команды — раздел 5).
5. На каждом ПК смените адрес диспетчера. Адрес вшит в аргументы
   установленной задачи (службы), поэтому после правки раздела `connection`
   задачу нужно **переустановить** — `disable`/`enable` её не переписывают.
   На Windows (`$Cfg` — каталог настроек коннектора):

   ```powershell
   $G = @("--config", "$Cfg\config.yaml", "--env-file", "$Cfg\.env")
   & $Acpgw @G service --role connector disable
   & $Acpgw setup --config-dir $Cfg     # connection: wss://ВАШ_ДОМЕН/acpgw/connect, тот же ID и ключ
   & $Acpgw @G service --role connector install
   & $Acpgw @G service --role connector enable
   ```

   `install` без `--env-file` откажет («a persistent .env file is required»).
   Проверка: в аргументах задачи (`Get-ScheduledTask`) — новый адрес, в
   журнале коннектора — `computer connected`.
6. Проверьте `computers status` (оба online) и Telegram: `/start`, `/agent`,
   короткий запрос. **Начните новый диалог** (`/new`) на каждом агенте Hermes:
   живой диалог, открытый до переноса, перезапущенный коннектор не отдаёт —
   запрос в нём упадёт за пару секунд с «The live Hermes dialogue is
   unavailable…», и сообщение до Hermes не дойдёт. Диалоги, созданные после
   переноса, переживают и простой связи, и перезапуск диспетчера.
7. **Откат**, пока старую установку не удалили: остановить Docker-диспетчер
   (`docker compose ... stop gateway`), запустить старую службу, вернуть ПК
   прежний адрес. Работа, сделанная после переноса, останется только в
   Docker-копии базы.
8. После приёмки на старом сервере: `systemctl --user disable acp-gateway`,
   закрыть порт прямого входа в firewall, удалить установку, когда она точно
   не нужна для отката.

## 5. Эксплуатация

Команды диспетчера выполняются внутри контейнера:

```bash
alias acpgw-docker='docker compose -f compose.yaml -f compose.proxy.yaml exec gateway acpgw --config /config/gateway.yaml --env-file /config/gateway.env'
acpgw-docker status
acpgw-docker computers status
acpgw-docker computers enroll laptop --token-file /data/enrollment/laptop.key
docker compose -f compose.yaml -f compose.proxy.yaml logs --tail 100 gateway
```

Новый ключ из `/data/enrollment/` лежит на хосте в `state/enrollment/`;
перенесите его на ПК приватно и удалите с сервера.

### Обновление из Telegram или CLI

1. Убедитесь, что выбран именно этот диспетчер и активные задания завершены.
   Откройте `/updates_check` в личном чате владельца. При недоступном
   помощнике или отсутствии подходящего образа установка недоступна.
2. Выберите **Обновить диспетчер**, проверьте версии и подтвердите один раз.
   В Telegram используйте `/update_status <ID>` для проверки конкретной операции.
   Если статус неизвестен, проверьте хост до любой повторной попытки.
3. При успешном обновлении сравните версию и проверьте подключение компьютеров.
   При подтверждённом откате сохранены прежний образ и база. Ошибка таймаута
   не доказывает, что откат состоялся.

Альтернативный путь через CLI использует тот же помощник. Команды ниже только
показывают доступность, план и результат последней операции.

```bash
acpgw-docker update --check
acpgw-docker update --stable --dry-run
acpgw-docker update --status
```

Для установки из CLI выполните `acpgw-docker update --stable` один раз.
Если уже отправили команду в Telegram, используйте только проверку статуса.
Помощник получает образ по digest, создаёт снимок SQLite и пересоздаёт только
`gateway`. Выбранный образ сохраняется в `ACPGW_IMAGE` в `.env` и в приватном
файле Compose. У контейнера нет доступа к сокету Docker.

Для диагностики на хосте из каталога `deploy/docker` исходной установки
выполните следующую команду. Вывод содержит локальные пути и сведения об
операциях. Не публикуйте его целиком.

```bash
uv run --project ../.. --frozen acpgw updater --policy "$PWD/private-updater/updater.json" diagnose
```

В поле `worker` проверьте тип `docker`, цель `dispatcher` и свежесть
`published`. В исходниках P4.19.5 поле `worker_ready` показывает готовность
помощника. Поле `health` относится к приложению. Для обновления нужен новый
помощник на хосте и целевой образ с меткой `io.acp-gateway.startup-hold=1`.
Со старым целевым образом помощник откажется от замены до остановки.

Помощник сверяет настройки Compose и подключённые каталоги, резервирует
свободный диспетчер и проверяет оба файла выбора образа. Снимок SQLite
создаётся под блокировкой после подтверждённой остановки исходного процесса.
Новый контейнер сначала отвечает только на авторизованные запросы состояния.
Пока существует `state/update-spool/docker-startup.hold`, приём задач закрыт.
Помощник сверяет образ, версию, процесс и номер операции, затем разрешает
запуск каналов связи и повторно проверяет готовность.

При `unknown`, `startup_hold: true` или затянувшемся `health: checking`
проверьте на хосте ход операции, процесс Compose, текущий образ, время старта
контейнера, номер операции и наличие резервной копии. Удаление файла ожидания
может немедленно открыть приём задач. До выбора безопасной версии сохраняйте
файл и копию. Автоматический откат базы возможен только для нового контейнера
с подтверждённой блокировкой приёма. Если он уже мог принять задачи, возврат
старого снимка приведёт к потере данных. Для закрытия операции через `resolve`
требуются ожидаемая версия и готовый диспетчер с открытым приёмом задач.

При смене прокси или томов сверьте список файлов Compose в политике.
Повторная подготовка с другим набором файлов не заменяет политику автоматически.
Подробнее в [руководстве по обновлениям](updates-out-of-box.md#standard-linux-docker-deployment).

Для неопубликованных Telegram-изменений подготовлен отдельный
[Docker preview без релиза](telegram-preview-docker.ru.md): исходный архив,
временный image, backup, проверка и откат. Обычный `git pull` эту локальную
рабочую копию не переносит.

**Бэкап** — копия `state/gateway.db` (тем же способом, что в разделе 4) и
`runtime/`. Без бэкапа при потере сервера компьютеры регистрируются заново
новыми ключами.

## 6. Как это прошло на практике (2026-10-15)

Перенос, после которого написан этот документ: диспетчер 0.2.0rc8 работал
нативно (`uv tool`, служба systemd user, вход `ws://IP:18766` без TLS) на
одном VPS и переехал на другой VPS, где в Docker уже работал nginx со своим
доменом, сертификатом и Docker-сетью, в которой жили соседние сервисы. Два
компьютера с Windows и Hermes Desktop, коннекторы — задачи Планировщика.

| Шаг | Что сделано | Время |
| --- | --- | --- |
| Подготовка | Клон ветки на новом VPS в `~/projects/acp-gateway`, `prepare.py`, `ACPGW_PROXY_NETWORK=<сеть nginx>` в `.env`, `compose ... config --quiet`, `build` — образ 271 МБ | ~3 мин |
| Конфиг | `runtime/gateway.yaml` — конфиг старого сервера + `data_dir: /data`, вход `0.0.0.0:8766`; `config check` | минута |
| Прокси | `location = /acpgw/connect` из раздела 3.2 в HTTPS-сервер nginx хоста, `nginx -t` во временном контейнере с тем же образом и смонтированным новым файлом, затем reload | минута |
| Проверка до запуска | `curl https://ДОМЕН/acpgw/connect` → 502 (прокси есть, диспетчера нет) | — |
| Переключение | старая служба остановлена; `.env` и согласованная копия `gateway.db` переданы трубой `ssh старый 'cat …' \| ssh новый 'cat > …'`, без промежуточной копии; `PRAGMA integrity_check` — ok | ~1 мин |
| Запуск | `up -d`; через ~40 с `healthy`; `computers list` — оба компьютера; канал Telegram подключён; `curl` → 401 (до диспетчера доходит, он требует ключ) | ~1 мин |
| Коннекторы | на каждом ПК — раздел 4, шаг 5, с переустановкой задачи; в журнале `computer connected` через секунду | по 2 мин |
| Приёмка | `/new` и короткий запрос на обоих агентах | — |

Простой бота — от остановки старой службы до запуска нового контейнера,
около двух минут; компьютеры офлайн, пока на них не сменили адрес.

Грабли, на которые наступили, — все учтены в разделах выше:

- **Задача коннектора помнит старый адрес.** После правки `connection`
  и `disable`/`enable` коннектор продолжал ходить на старый `ws://`, а в
  журнале была только «verify reachability and computer access». Признак:
  в ошибке нет слов «TLS pin» — так коннектор пишет лишь про `ws://`.
  Решение — переустановка задачи с `--env-file` (раздел 4, шаг 5).
- **Старый живой диалог Hermes не продолжается** после перезапуска
  коннектора — `/new` (раздел 4, шаг 6).
- **Конфиг прокси одним смонтированным файлом.** Если `nginx.conf` прокси
  смонтирован в контейнер файлом, а не каталогом, и его обновляет git или
  редактор с заменой файла, контейнер может продолжать видеть старое
  содержимое — `nginx -s reload` его не подхватит. Сверьте
  `md5sum` файла на хосте и `docker exec <nginx> md5sum /etc/nginx/nginx.conf`;
  при расхождении пересоздайте контейнер прокси.
- **Один процесс на Telegram-бота.** Старую службу остановить до запуска
  контейнера, иначе два процесса будут отбирать друг у друга обновления.

Старая установка оставлена остановленной на несколько дней как путь отката
(раздел 4, шаг 7), затем удаляется (шаг 8).
