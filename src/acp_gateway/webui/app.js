"use strict";

(() => {
  // Clear the one-use fragment before any asynchronous work. It never goes to the server in a URL.
  let ticket = /^#pair=([a-zA-Z0-9_-]{43})$/.exec(location.hash)?.[1];
  const taskFragment = () => /^#task=([a-zA-Z0-9_-]{1,64})$/.exec(location.hash)?.[1];
  let linkedTask = taskFragment();
  if (location.hash || location.search) history.replaceState(null, "", "/");
  const $ = id => document.getElementById(id);
  const all = selector => [...document.querySelectorAll(selector)];
  const svg = document.querySelector(".symbols").namespaceURI;
  const mobile = matchMedia("(max-width: 775px)");
  const messages = {
    lang: ["Switch to Russian", "Switch to English"],
    sections: ["Sections", "Разделы"],
    tasks: ["Tasks", "Задачи"], nodes: ["Computers", "Компьютеры"], session: ["Device", "Устройство"],
    new: ["New task", "Новая задача"], refresh: ["Refresh", "Обновить"],
    all: ["All", "Все"], running: ["Running", "В работе"], attention: ["Attention", "Внимание"],
    next: ["Older tasks", "Старые задачи"], prev: ["Newer tasks", "Свежие задачи"],
    page: ["Page", "Страница"], filters: ["Filters", "Фильтры"], apply: ["Apply", "Применить"],
    reset: ["Reset", "Сбросить"], agent: ["Agent", "Агент"], channel: ["Source", "Канал"],
    close: ["Close", "Закрыть"], back: ["Go back", "Назад"], notify: ["Notifications", "Уведомления"],
    online: ["Online", "В сети"], offline: ["Offline", "Нет связи"], disabled: ["Disabled", "Отключён"],
    live: ["Connected", "На связи"], sync: ["Syncing", "Обновление"], saved: ["Last update", "Обновлено"],
    allPC: ["All computers", "Все компьютеры"], until: ["Until", "До"],
    loading: ["Loading…", "Загрузка…"], retry: ["Try again", "Повторить"],
    enter: ["Connect this device", "Подключить устройство"],
    instructions: ["Run the command on your dispatcher. Scan the QR code using this device, then enter the six digits in your terminal.",
      "Выполните команду на диспетчере. Отсканируйте QR-код этим устройством и введите в терминале шесть цифр с экрана."],
    verify: ["Check the code", "Сверьте код"],
    verifyHint: ["Enter these digits only in the terminal where you started pairing. Check the requested access below.",
      "Введите эти цифры только в терминале, где вы начали подключение. Проверьте права доступа ниже."],
    handshake: ["Waiting for confirmation", "Ожидаем подтверждения"],
    rejected: ["This invitation has expired or was already used. Create a new code on the dispatcher.",
      "Приглашение истекло или уже использовано. Создайте новый код на диспетчере."],
    already: ["This device is already connected. Sign out before scanning another code.",
      "Это устройство уже подключено. Выйдите, прежде чем сканировать другой код."],
    ended: ["Session ended", "Сеанс завершён"],
    renew: ["Access has expired or was revoked. Pair again on the dispatcher to continue.",
      "Срок доступа истёк или устройство отключили. Для входа заново подключите устройство на диспетчере."],
    net: ["Cannot reach the dispatcher. Check the connection.", "Нет связи с диспетчером. Проверьте подключение."],
    limited: ["Too many requests. Wait a minute before refreshing.", "Слишком много запросов. Повторите через минуту."],
    forbidden: ["This device does not have permission for that action.", "Устройство не имеет прав на это действие."],
    missing: ["The task or agent is no longer available.", "Задача или агент уже недоступны."],
    stale: ["The action is no longer available. Check the current task.", "Действие больше недоступно. Проверьте текущее состояние задачи."],
    invalid: ["Check the entered values.", "Проверьте введённые данные."],
    uncertain: ["Confirmation lost. The task may have started. Check the list before sending anything else.",
      "Подтверждение потеряно. Задача могла запуститься. Проверьте список перед новой отправкой."],
    cursor: ["The list has changed. Showing the latest tasks.", "Список изменился. Открыты свежие задачи."],
    empty: ["No tasks here yet", "Здесь пока нет задач"],
    noMatches: ["No matching tasks", "По фильтрам ничего нет"],
    noMatchesHint: ["Change your filters or refresh the list.", "Измените фильтры или обновите список."],
    clear: ["Nothing needs attention", "Всё в порядке"],
    clearHint: ["Requests, errors and unconfirmed deliveries appear here.", "Здесь появятся запросы, ошибки и неподтверждённые доставки."],
    choose: ["Select a task", "Выберите задачу"],
    chooseHint: ["Open a task to see its status and saved response.", "Здесь появятся состояние задачи и сохранённый ответ."],
    first: ["Start a task with one of your available agents.", "Отправьте задачу одному из доступных агентов."],
    readOnlyHint: ["Tasks from the selected channels will appear here.", "Задачи из разрешённых каналов появятся здесь."],
    prompt: ["Request", "Запрос"], answer: ["Response", "Ответ"], copy: ["Copy", "Копировать"],
    copied: ["Copied", "Скопировано"], manualCopy: ["Select the text to copy it.", "Выделите текст, чтобы скопировать его."],
    copyId: ["Copy task ID", "Скопировать ID задачи"], turn: ["Task", "Задача"],
    completed: ["Completed", "Готово"], failed: ["Failed", "Ошибка"], cancelled: ["Cancelled", "Отменено"],
    interrupted: ["Interrupted", "Прервано"], unknown: ["Unconfirmed", "Нет подтверждения"],
    pending: ["Queued", "В очереди"], sending: ["Sending", "Отправляется"], waiting: ["Waiting", "Ожидает"],
    delivered: ["Delivered", "Доставлено"], delivery: ["Delivery", "Доставка"],
    needs: ["Decision needed", "Нужно решение"], inspect: ["Confirm action", "Подтверждение действия"],
    decisionExpiry: ["Decide by", "Решение до"], allow_once: ["Allow once", "Разрешить один раз"],
    reject_once: ["Reject", "Отклонить"],
    hidden: ["Some details are hidden. Review the action in a trusted channel before allowing it.",
      "Часть данных скрыта. Для разрешения проверьте действие в доверенном канале."],
    waitingHint: ["Waiting for a human decision through an authorized channel.",
      "Ожидается решение человека через разрешённый канал."],
    workHint: ["The agent is working. This page will update when the task finishes.",
      "Агент работает. После завершения задачи ответ появится здесь."],
    noResult: ["No saved answer for this turn.", "Для этого запроса нет сохранённого ответа."],
    noRead: ["This device can see task status only. Reading responses requires the results permission.",
      "Виден только статус. Для чтения ответов нужно право results."],
    noReplay: ["The outcome is unconfirmed. This request is never resent automatically.",
      "Исход не подтверждён. Автоматической повторной отправки нет."],
    offlineHint: ["The agent is offline or unavailable for this grant.", "Агент отключён или недоступен этому устройству."],
    send: ["Send", "Отправить"], follow: ["Continue", "Продолжить"], cancel: ["Stop task", "Остановить задачу"],
    cancelHint: ["The agent will be asked to stop. Actions already taken may remain in effect.",
      "Агент получит команду остановиться. Уже выполненные действия могут сохраниться."],
    sendHint: ["Sending starts the selected agent on your computer. It may incur provider charges.",
      "Отправка запускает выбранного агента на вашем компьютере. Провайдер может списать плату за запрос."],
    started: ["Request accepted", "Запрос принят"], settled: ["Decision recorded", "Решение сохранено"],
    cancelledHint: ["Stop request processed", "Запрос остановки обработан"],
    route: ["Connection path", "Маршрут подключения"], lastPath: ["Last known path", "Последний маршрут"],
    dispatcher: ["Dispatcher", "Диспетчер"], sourcePoint: ["Task source", "Источник задач"],
    direct: ["Direct", "Напрямую"],
    health: ["Mesh diagnostics","Диагностика mesh"],
    orderTitle: ["Last fallback order","Порядок путей при подключении"],
    "order-faster": ["Lower latency in both checks","Меньшая задержка в обеих проверках"],
    "order-available": ["Two successes raised a path's priority","Два успешных результата повысили приоритет пути"],
    "order-mixed": ["Availability and latency","Учтены доступность и задержка"],
    "order-configured": ["Configured order kept","Сохранён настроенный порядок"],
    "order-pending": ["Configured order while collecting samples","Пока мало замеров, сохранён настроенный порядок"],
    "order-expired": ["Configured order after samples expired","Замеры устарели, сохранён настроенный порядок"],
    "order-unstable": ["Configured order after inconsistent checks","Связь нестабильна, сохранён настроенный порядок"],
    "order-unverified": ["Configured order kept while trust or protocol is unconfirmed","Доверие или протокол не подтверждены. Сохранён заданный порядок."],
    noReport: ["No mesh report","Нет отчёта mesh"],
    staleReport: ["Stale","Устарело"],
    "check-reachable": ["WSS response","Ответ WSS"],
    "check-blocked": ["Check failed","Сбой проверки"],
    "check-unmeasured": ["No sample","Нет замера"],
    "check-aged": ["Stale","Устарело"],
    usedPath: ["Current path","Текущий путь"],
    "probe-unsupported": ["Automatic check unavailable. This path may still work.", "Автоматическая проверка недоступна. Этот путь может работать."],
    lastBusy: ["Last busy","Был занят"],
    trustFailed: ["Trust or path refused","Отказ доверия или маршрута"],
    inUse: ["Forwarding","Пересылка"],
    certificateUntil: ["Certificates valid until","Срок действия сертификатов"],
    thisNode: ["This node","Этот узел"],
    overflow: ["A stream closed on overflow. Check the task before retrying.","Поток закрыт при переполнении. Проверьте задание перед повтором."],
    backupCheck: ["Transport checks","Проверки связи"],
    testOnly: ["Checks cover the transport path only. Computer login and agent access are separate.","Здесь показана связь с диспетчером. Вход на ПК и доступ к агенту проверяются отдельно."],
    segment: ["Hop","Участок"],
    lastReport: ["Reported","Отчёт получен"],
    "probe-auth-required": ["WSS responded · no login attempted","Получен ответ WSS без авторизации ПК"],
    "probe-relay-busy": ["Relay busy. Wait or check maintenance.","Посредник занят. Подождите или проверьте обслуживание."],
    "probe-relay-denied": ["Trust or route refused. Verify both pins and the full path.","Отказ доверия или маршрута. Сверьте сертификаты и всю цепочку."],
    "probe-exit-down": ["Exit offline. Check access from the last relay to the dispatcher.","Выход недоступен. Проверьте путь от последнего узла до диспетчера."],
    "probe-peer-down": ["Neighbor down. Check its address and listener.","Сосед недоступен. Проверьте адрес и порт."],
    "probe-relay-down": ["Relay unavailable. Check each hop for the cause.","Посредник недоступен. Причина неизвестна, проверьте каждый участок."],
    "probe-wrong-path": ["Check the dispatcher path and reverse proxy.","Проверьте путь к диспетчеру и настройки прокси."],
    "probe-unavailable": ["Check the dispatcher and its proxy.","Проверьте диспетчер и прокси."],
    "probe-wrong-response": ["Unexpected response. Check the URL and proxy.","Неожиданный ответ. Проверьте URL и прокси."],
    "probe-unexpected-accept": ["Anonymous connection accepted. Check access controls.","Вход без ключа принят. Проверьте ограничения доступа."],
    "probe-certificate": ["Check the TLS certificate and clock.","Сверьте сертификат TLS и время."],
    "probe-tls": ["Check the TLS settings and port.","Проверьте TLS и порт."],
    "probe-dns": ["Check the DNS record.","Проверьте запись DNS."],
    "probe-timeout": ["Timed out. Check connectivity and proxy timeouts.","Нет ответа. Проверьте соединение и тайм-ауты прокси."],
    "probe-unreachable": ["Check the network and listener.","Проверьте сеть и доступность порта."],
    hop: ["Relay", "Узел"], hiddenNode: ["Name hidden", "Имя скрыто"],
    pathUnknown: ["No route report", "Маршрут неизвестен"],
    toward: ["Task path from dispatcher to computer", "Путь задания от диспетчера до компьютера"],
    showRoute: ["Show path", "Показать маршрут"],
    connectedAt: ["Connected", "Подключён"], lostAt: ["Disconnected", "Связь потеряна"],
    milliseconds: ["ms", "мс"], snapshot: ["Cached status", "Данные до обрыва"],
    lostDirect: ["Direct link unavailable", "Прямой путь был недоступен"],
    recovering: ["Waiting for the previous session to reconnect. The command will not be sent again.",
      "Ждём восстановления сеанса. Команда не запускается повторно."],
    nodeEmpty: ["No computers available", "Доступных компьютеров нет"],
    nodeHint: ["This view includes only computers in this device’s scope.", "Здесь видны только разрешённые для этого устройства компьютеры."],
    available: ["Available agents", "Доступные агенты"], noAgents: ["No available agents", "Нет доступных агентов"],
    relayOnly: ["Relay only", "Посредник"],
    relayHint: ["Forwards approved routes only. No local agents.", "Пересылает трафик по разрешённым маршрутам. Без локальных агентов."],
    computer: ["Computer", "Компьютер"], name: ["Device", "Устройство"], scopes: ["Access", "Права"],
    deviceId: ["Device ID", "ID устройства"], channels: ["Sources", "Каналы"], expires: ["Access until", "Доступ до"],
    results: ["Read answers", "Чтение ответов"], control: ["Manage own tasks", "Свои задачи"],
    approve: ["One-time decisions", "Разовые решения"], list: ["Task list", "Список задач"],
    handoff: ["Decision handoff","Передача разовых решений"],
    copyTask: ["Copy task link","Ссылка на задачу"],
    linkHint: ["The link only opens this task for an authorized device.",
      "Ссылка открывает задачу только на устройстве с доступом."],
    reviewers: ["Can answer now", "Могут ответить сейчас"],
    nobody: ["No active approvers","Нет активных получателей"],
    sendDecision: ["Transfer decision","Передать решение"],
    sendHint: ["Only this device will be able to answer. Keep both devices online. You can still withdraw the request or stop your task.",
      "Ответить сможет только выбранное устройство. Оставьте оба устройства на связи. Вы сможете отозвать запрос или остановить задачу."],
    onAnother: ["Waiting on another device","Ответ ожидается на другом устройстве"],
    inactiveTarget: ["Recipient unavailable","Получатель недоступен"],
    incoming: ["Decision transferred to you","Решение передано вам"],
    withdraw: ["Withdraw request","Отозвать запрос"],
    withdrawHint: ["This closes the permission request without granting it. The task may continue.",
      "Запрос закроется без разрешения на действие. Задача может продолжиться."],
    withdrawn: ["Request withdrawn","Запрос отозван"],
    noRecipients: ["Open a second device paired for handoff on this computer.",
      "Откройте второе устройство с правом передачи для этого ПК."],
    logout: ["Sign out", "Выйти"], signoutHint: ["This device will need a new QR code to reconnect. Running tasks will continue.",
      "Для следующего входа понадобится новый QR-код. Выполняющиеся задачи продолжат работу."],
    signoutFailed: ["Could not confirm sign-out. Revoke this device on the dispatcher.",
      "Не удалось подтвердить выход. Отзовите доступ на диспетчере."],
    age: ["Duration", "Срок"], min: ["min", "мин"], remaining: ["Remaining", "Осталось"],
    on: ["Notifications on while this page is open", "Уведомления включены, пока страница открыта"],
    off: ["Notifications off", "Уведомления выключены"], inApp: ["Notifications in this tab only", "Уведомления только на странице"],
    changed: ["Task status changed", "Статус задачи изменился"],
    timeline: ["Task history", "История задания"],
    earlier: ["Some earlier events are omitted", "Часть ранних событий скрыта"],
    undated: ["Time unknown", "Время неизвестно"],
    noTimeline: ["Could not load history", "Не удалось загрузить историю"],
    reported: ["Path reported by the connector", "Путь по данным коннектора"],
    relay: ["Link", "Связь"], approval: ["Permission", "Разрешение"],
    accepted: ["Task accepted","Задание принято"],
    relay_queued: ["Prompt queued for the PC","Запрос ждёт отправки на ПК"],
    relay_parked: ["Connection lost, waiting to resume","Связь потеряна, ждём восстановления"],
    relay_resumed: ["Stream restored","Поток восстановлен"],
    approval_requested: ["Permission requested","Запрошено разрешение"],
    approval_handoff: ["Decision transferred","Решение передано другому устройству"],
    approval_approved: ["Action allowed","Действие разрешено"],
    approval_rejected: ["Action declined","Действие отклонено"],
    approval_resolved: ["Decision recorded","Решение сохранено"],
    approval_unavailable: ["No approver available","Некому подтвердить действие"],
    approval_cancelled: ["Permission request cancelled","Запрос разрешения отменён"],
    approval_policy_denied: ["Blocked by policy","Запрещено политикой"],
    approval_timed_out: ["Decision timed out","Время на решение истекло"],
    turn_completed: ["Agent finished the turn","Агент завершил реплику"],
    turn_cancelled: ["Turn cancelled","Реплика отменена"],
    turn_failed: ["Turn failed","Ошибка при обработке реплики"],
    turn_interrupted: ["Turn interrupted, outcome unknown","Реплика прервана, исход неизвестен"],
    result_saved: ["Response saved","Ответ сохранён"],
    result_recovered: ["Response recovered from PC","Ответ восстановлен с ПК"],
    recoveredHint: ["The dispatcher was interrupted. The PC returned the final answer. The request was not repeated.",
      "Связь с диспетчером прервалась. ПК вернул готовый ответ. Повторного запуска не было."],
    delivery_pending: ["Delivery queued","Сообщение в очереди"],
    delivery_sending: ["Sending message","Отправка сообщения"],
    delivery_delivered: ["Delivery confirmed","Доставка подтверждена"],
    delivery_failed: ["Delivery failed","Ошибка доставки"],
    delivery_unknown: ["Delivery unconfirmed","Доставка не подтверждена"],
  };
  let ru = navigator.language.toLowerCase().startsWith("ru");
  const t = key => Object.hasOwn(messages, key) ? messages[key][ru ? 1 : 0] : key;
  const date = (value, short = false) => new Date(value).toLocaleString(ru ? "ru-RU" : "en-GB", {
    day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", ...(short ? {} : {year:"numeric"})
  });
  const source = key => ({web:"WebView", cli:"CLI", mcp:"MCP", telegram:"Telegram"}[key] || key);
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const el = (tag, cls, value) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (value !== undefined) node.textContent = value;
    return node;
  };
  function icon(name) {
    const node = document.createElementNS(svg, "svg");
    const use = document.createElementNS(svg, "use");
    node.setAttribute("aria-hidden", "true");
    use.setAttribute("href", "#i-" + name);
    node.append(use);
    return node;
  }
  function button(key, glyph, click, cls = "") {
    const node = el("button", cls);
    if (glyph) node.append(icon(glyph));
    node.append(el("span", "", t(key)));
    node.onclick = click;
    return node;
  }
  function empty(glyph, head, body) {
    const node = el("div", "empty");
    node.append(icon(glyph), el("h3", "", t(head)));
    if (body) node.append(el("p", "", t(body)));
    return node;
  }
  function status(key) { return el("span", "status " + key, t(key)); }
  function facts(items) {
    const dl = el("dl");
    for (const [label, value, cls] of items) {
      const row = el("div");
      row.append(el("dt", "", t(label)), el("dd", cls, value));
      dl.append(row);
    }
    return dl;
  }
  function stamp(iso, short) {
    const node = el("time", "", date(iso, short));
    node.dateTime = iso;
    return node;
  }
  function translate() {
    document.documentElement.lang = ru ? "ru" : "en";
    $("lang").textContent = ru ? "EN" : "RU";
    all("[data-t]").forEach(node => node.textContent = t(node.dataset.t));
    all("[data-aria]").forEach(node => {
      node.title = t(node.dataset.aria);
      node.setAttribute("aria-label", node.title);
    });
  }

  let me = null, stream = null, pulseTimer, expiryTimer, toastTimer, nextTimer, gateView;
  // Two tabs share 120 requests/minute. Coalesce hints, with a trailing refresh,
  // and leave a reserve for decisions even if a selected task falls off the page.
  const snapshotInterval = 6200, inventoryInterval = 18000;
  let nextSnapshot = 0, nextInventory = 0;
  let generation = 0, updateId = 0, detailId = 0, pendingAction = false, notify = false;
  let tab = "tasks", filter = "all", pages = [null], criteria = {}, page = null;
  let selected = null, detail = null, controls = null, fleet = [], roster = null, activeNode = null;
  let online = false, lastSync = null, retryAt = 0, opened = false, listY = 0;
  let draft = null, confirmFn = null, previous = null, backingOff = false;
  const has = key => me?.permissions.includes(key);
  const writable = () => has("control") && online && !pendingAction;
  const openDetail = () => tab === "tasks" && (!mobile.matches || opened);
  const errorKey = err => ({403:"forbidden",404:"missing",409:"stale",413:"invalid",
    422:"invalid",429:"limited"}[err.status] || "net");
  function toast(key) {
    clearTimeout(toastTimer);
    $("toast").textContent = t(key);
    $("toast").hidden = false;
    toastTimer = setTimeout(() => $("toast").hidden = true, 4300);
  }
  function notice(key, retry = false) {
    const area = $("notice");
    area.hidden = !key;
    area.replaceChildren();
    if (key) area.append(el("span", "", t(key)));
    if (retry) area.append(button("retry", "refresh", () => refresh(true)));
  }
  function state(kind) {
    $("state").dataset.kind = kind;
    $("state").textContent = t(kind);
    $("state").title = t(kind) + (lastSync ? " · " + t("saved") + " " + date(lastSync, true) : "");
  }
  function header(signedIn) {
    for (const id of ["nav","state","refresh","notify"]) $(id).hidden = !signedIn;
    $("gate").hidden = signedIn;
  }
  function gate(title, hint, retry = false, claim = null) {
    gateView = [title, hint, retry, claim];
    header(false);
    $("gate-title").textContent = t(title);
    $("gate-hint").textContent = hint ? t(hint) : "";
    $("retry").hidden = !retry;
    $("gate-code").hidden = !claim;
    $("gate-code").textContent = claim?.code || "";
    $("gate-meta").replaceChildren();
    $("gate-meta").hidden = true;
    if (claim) {
      const g = claim.grant;
      $("gate-meta").append(facts([...grantInfo(g), ["age",g.ttl_minutes + " " + t("min")]]));
      $("gate-meta").hidden = false;
    } else if (hint === "instructions" || hint === "renew" || hint === "rejected") {
      $("gate-meta").append(el("pre", "", "acpgw devices pair Phone"));
      $("gate-meta").hidden = false;
    }
  }
  function grantInfo(g) {
    return [["name",g.name],["computer",g.computer || t("allPC")],
      ["channels",g.channels.map(source).join(", ")],
      ["scopes",["list", ...g.permissions].map(t).join(" · ")]];
  }
  function clearPrivate(hint = "renew") {
    linkedTask = null;
    generation++; updateId++; detailId++;
    nextSnapshot = nextInventory = 0;
    clearInterval(pulseTimer); clearTimeout(nextTimer); clearTimeout(expiryTimer);
    stream?.close(); stream = null;
    me = selected = detail = controls = roster = page = previous = draft = confirmFn = null;
    lastSync = null; pendingAction = opened = online = notify = backingOff = false;
    activeNode = null; fleet = []; pages = [null]; tab = "tasks"; filter = "all"; criteria = {}; retryAt = 0;
    for (const dialog of all("dialog[open]")) dialog.close();
    for (const id of ["work","computers","settings","toast","filters"]) $(id).hidden = true;
    for (const id of ["turn","rows","fleet","map","device","target","channel","confirm-data",
      "reply-target","confirm-hint","scope","node-summary","notice"]) $(id).replaceChildren();
    $("agent").value = $("prompt").value = "";
    $("notify").setAttribute("aria-pressed", "false");
    $("tune").setAttribute("aria-expanded", "false");
    $("work").classList.remove("opened");
    document.title = "ACP Gateway";
    notice(null);
    history.replaceState(null, "", "/");
    gate("ended", hint, hint === "signoutFailed");
  }
  class Failure extends Error {
    constructor(status, detail) { super(detail); this.status = status; }
  }
  async function request(path, body) {
    const epoch = generation;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), body ? 24000 : 10000);
    try {
      const options = {signal:controller.signal, mode:"same-origin", credentials:"same-origin",
        cache:"no-store", redirect:"error"};
      if (body !== undefined) Object.assign(options, {method:"POST",
        headers:{"Content-Type":"application/json","X-ACP-Client":"1"}, body:JSON.stringify(body)});
      if (me) options.headers = {...options.headers, "X-ACP-Device":me.id};
      const response = await fetch(path, options);
      const data = response.status === 204 ? {} : await response.json().catch(() => null);
      if (epoch !== generation) throw new Failure(401);
      if (response.status === 401 && me) clearPrivate();
      if (!response.ok || !data) throw new Failure(response.status, data?.detail);
      return data;
    } finally { clearTimeout(timer); }
  }
  async function connect(token) {
    const epoch = generation;
    let pending = false;
    gate("loading");
    try {
      if (token) {
        linkedTask = null;
        const claim = await request("/pair/claim", {ticket:token});
        token = null;
        pending = true;
        gate("verify","verifyHint", false, claim);
        const until = Date.now()+120000;
        while (generation === epoch && Date.now()<until) {
          await wait(1400);
          if (generation !== epoch) return;
          const answer = await request("/pair/finish", {});
          if (answer.paired) { pending = false; break; }
        }
        if (pending) throw new Failure(401);
      }
      const account = await request("/api/v1/me");
      if (generation !== epoch) return;
      me = account;
      gateView = null;
      $("gate-code").replaceChildren();
      $("gate-meta").replaceChildren();
      header(true);
      $("nodes-tab").hidden = !has("nodes");
      $("new").hidden = !has("control");
      $("channel").replaceChildren(new Option(t("all"),""),
        ...me.channels.map(k => new Option(source(k),k)));
      sections();
      drawRows();
      drawDetail();
      expiryTimer = setTimeout(() => clearPrivate(), Math.max(0,Date.parse(me.expires_at)-Date.now()));
      await refresh(true);
      if (!me || epoch !== generation) return;
      subscribe();
      pulseTimer = setInterval(() => {
        if (!me) return;
        if (Date.now() >= Date.parse(me.expires_at)) { clearPrivate(); return; }
        refresh();
      }, 20000);
    } catch (err) {
      if (epoch !== generation) return;
      if (err.status === 409 && token) {
        await connect();
        if (me) notice("already");
      } else if (pending || token) gate("enter", "rejected");
      else if (err.status === 401) gate("enter", "instructions");
      else gate("enter", errorKey(err), true);
    }
  }
  function subscribe() {
    if (!window.EventSource || !me || stream) return;
    const source = new EventSource("/api/v1/events");
    stream = source;
    source.addEventListener("refresh", event => {
      if (source !== stream) return;
      if (event.data.includes("snapshot") && online && Date.now()-lastSync < 3000) return;
      scheduleRefresh();
    });
    source.onerror = () => {
      if (source !== stream) return;
      // Fall back to the scheduled snapshot instead of opening a connection loop.
      source.close(); stream = null;
      if (me) refresh();
    };
  }
  async function notifications() {
    notify = !notify;
    $("notify").setAttribute("aria-pressed", String(notify));
    if (!notify) { toast("off"); return; }
    try {
      if (typeof Notification !== "undefined" && await Notification.requestPermission()==="granted") {
        if (me) toast("on");
        return;
      }
    } catch {}
    if (me) toast("inApp");
  }
  function updateNotifications(rows) {
    const snapshot = new Map(rows.map(row => [row.id, row.needs_approval ? "needs" : row.recovered_at || row.status]));
    let change;
    if (notify && previous && pages.length === 1) {
      for (const [id, value] of snapshot) {
        if (previous.get(id) !== value && (previous.has(id) || value === "needs")) {
          change = value === "needs" ? "needs" : "changed";
          break;
        }
      }
    }
    previous = snapshot;
    if (!change) return;
    toast(change);
    if (document.hidden && typeof Notification !== "undefined" && Notification.permission === "granted") {
      try { new Notification("ACP Gateway", {body:t(change),tag:"acpgw-task"}); } catch {}
    }
  }
  function query() {
    const params = new URLSearchParams({limit: "15", ...criteria});
    if (has("results")) params.set("preview","true");
    if (filter === "attention") params.set("attention","true");
    if (filter === "running") params.set("status","running");
    if (pages.at(-1)) params.set("before", pages.at(-1));
    return "/api/v1/tasks?" + params;
  }
  function scheduleRefresh() {
    if (!me) return;
    clearTimeout(nextTimer);
    const delay = Math.max(100, nextSnapshot-Date.now(), retryAt-Date.now());
    nextTimer = setTimeout(() => refresh(), delay);
  }
  async function refresh(force = false) {
    if (!me) return;
    if (Date.now() < retryAt || (!force && (backingOff || Date.now() < nextSnapshot))) {
      scheduleRefresh();
      return;
    }
    clearTimeout(nextTimer);
    nextSnapshot = Date.now() + snapshotInterval;
    const inventory = force || Date.now() >= nextInventory;
    const round = ++updateId;
    backingOff = true;
    if (force) state("sync");
    try {
      const [data, agents, nodes] = await Promise.all([
        request(query()),
        has("control") && inventory ? request("/control/v1/agents") : roster,
        has("nodes") && inventory && tab === "nodes" ? request("/api/v1/nodes") : null
      ]);
      if (round !== updateId || !me) return;
      online = true; lastSync = Date.now(); state("live");
      if ($("notice").dataset.network) { notice(null); delete $("notice").dataset.network; }
      if (inventory) nextInventory = Date.now()+inventoryInterval;
      page = data; roster = agents;
      if (nodes) fleet = nodes.nodes;
      updateNotifications(page.tasks);
      const fromLink = linkedTask;
      linkedTask = null;
      if (fromLink) selectTask(fromLink);
      else if (!selected && !mobile.matches) selected = page.tasks[0]?.id;
      paint();
      if (openDetail() && selected) await loadDetail(selected, force, !!fromLink);
    } catch (err) {
      if (!me || round !== updateId) return;
      if (err.status===404 && pages.at(-1)) {
        pages = [null]; selected = null; previous = null;
        toast("cursor");
        return refresh(true);
      }
      problem(err);
    } finally {
      if (round === updateId) backingOff = false;
    }
  }
  function problem(err) {
    if (!me) return;
    if (err.status === 429) retryAt = Date.now() + 60000;
    if (!err.status || err.status >= 500 || err.status === 429) {
      online = false; state("offline");
      $("notice").dataset.network = "1";
      paint();
    }
    notice(errorKey(err), true);
  }

  function sections() {
    $("work").hidden = tab !== "tasks";
    $("computers").hidden = tab !== "nodes";
    $("settings").hidden = tab !== "session";
    $("work").classList.toggle("opened", opened);
    all("[data-tab]").forEach(node => {
      if (node.dataset.tab === tab) node.setAttribute("aria-current","page");
      else node.removeAttribute("aria-current");
    });
    document.title = t(tab) + " · ACP Gateway";
  }
  function paint() {
    if (!me) return;
    $("new").disabled = !writable() || !roster?.can_launch;
    $("scope").textContent = (me.computer || t("allPC")) + "  ·  " + me.channels.map(source).join(", ");
    $("tune").classList.toggle("filtered", Boolean(Object.keys(criteria).length));
    if (tab === "tasks") { drawRows(); drawDetail(); }
    else if (tab === "nodes") drawFleet();
    else drawSession();
    updateSubmit();
  }
  function drawRows() {
    all("[data-filter]").forEach(node =>
      node.setAttribute("aria-pressed", String(node.dataset.filter === filter)));
    const region = $("rows");
    const focus = region.contains(document.activeElement) && document.activeElement.dataset.id;
    const pager = document.querySelector(".pager");
    pager.hidden = !page || (pages.length === 1 && !page.next_before);
    if (!page) { region.replaceChildren(empty("clock","loading")); return; }
    $("prev").disabled = pages.length === 1;
    $("next").disabled = !page.next_before;
    $("page").textContent = t("page") + " " + pages.length;
    if (!page.tasks.length) {
      const blank = filter === "attention" ? empty("check","clear","clearHint")
        : filter !== "all" || Object.keys(criteria).length ? empty("inbox","noMatches","noMatchesHint")
        : empty("inbox","empty",has("control") ? "first" : "readOnlyHint");
      region.replaceChildren(blank);
      return;
    }
    const rows = page.tasks.map(row => {
      const item = el("button", "row");
      item.dataset.id = row.id;
      item.setAttribute("aria-current",String(row.id === selected));
      const head = el("span","row-head");
      head.append(status(row.needs_approval ? "needs" : row.status), stamp(row.created_at,true));
      const title = row.preview || row.agent;
      const foot = el("span","row-foot");
      foot.append(el("span","agent mono",row.preview ? row.agent : row.id),
        el("span", "source", source(row.channel)));
      item.append(head,el("span","row-title",title),foot);
      if (row.recovered_at) item.append(el("span","recovered",t("result_recovered")));
      if (["failed","unknown"].includes(row.delivery))
        item.append(el("span","attention",t("delivery") + " · " + t(row.delivery)));
      item.onclick = () => openTask(row.id);
      return item;
    });
    region.replaceChildren(...rows);
    if (focus) rows.find(node => node.dataset.id === focus)?.focus({preventScroll:true});
  }
  function switchTab(key) {
    if (!me || (key === "nodes" && !has("nodes"))) return;
    if (opened) history.replaceState(null, "", "/");
    tab = key; opened = false;
    sections(); paint(); scrollTo(0,0);
    if (key !== "session") refresh(true);
  }
  function browse(reset = false) {
    if (reset) pages = [null];
    detailId++; page = previous = selected = detail = controls = null;
    drawRows(); drawDetail(); notice(null);
    refresh(true);
    scrollTo(0,0);
  }
  function selectTask(id) {
    if (mobile.matches && !opened) {
      listY = scrollY;
      history.pushState({detail:true}, "", "/");
      opened = true;
    }
    selected = id; detail = controls = null; tab = "tasks";
    sections(); drawRows(); drawDetail();
    $("detail").scrollTop = 0;
    if (opened) scrollTo(0,0);
    $("turn").focus({preventScroll:true});
  }
  function openTask(id, fromLink = false) {
    selectTask(id);
    loadDetail(id, false, fromLink);
  }
  function backToQueue() {
    if (!me) return;
    opened = false; detailId++;
    sections(); drawRows();
    scrollTo(0, listY);
    all(".row").find(row => row.dataset.id===selected)?.focus({preventScroll:true});
  }
  async function loadDetail(id, forceTrail = false, fromLink = false) {
    const round = ++detailId;
    try {
      const row = (!fromLink && page?.tasks.find(task => task.id===id)) ||
        await request("/api/v1/tasks/"+id);
      const access = has("control") && row.channel === "web";
      const cached = detail?.row.id === id && detail.row.status === row.status &&
        detail.row.recovered_at === row.recovered_at ? detail.result : null;
      const [result, rights] = await Promise.all([
        has("results") && row.status !== "running" ? cached || request("/api/v1/tasks/"+id+"/result") : null,
        access ? request("/control/v1/tasks/"+id).catch(err => {
          if (err.status !== 404) throw err;
          return null;
        }) : null
      ]);
      if (!me || id!==selected || round!==detailId) return;
      const trail = detail?.row.id === id ? detail.trail : null;
      detail = {row, result, trail}; controls = rights; drawDetail();
      const active = row.status === "running" || ["pending","sending","waiting"].includes(row.delivery);
      if (trail?.open && !trail.loading && (forceTrail || (!trail.error &&
          (trail.key !== trailKey(row) || (active && Date.now() >= trail.next)))))
        loadTimeline(trail, row);
    } catch (err) {
      if (round !== detailId || !me) return;
      if (err.status===404) {
        controls = detail = selected = null; drawRows(); drawDetail();
        toast("missing");
      } else problem(err);
    }
  }
  async function copy(value) {
    try { await navigator.clipboard.writeText(value); toast("copied"); }
    catch { toast("manualCopy"); }
  }
  function block(cls,key,value,glyph) {
    const section = el("section",cls);
    const label = el("div","data-label");
    label.append(icon(glyph),el("span","",t(key)));
    if (key === "answer") label.append(button("copy","copy", () => copy(value)));
    section.append(label,el("pre","prose",value));
    return section;
  }
  const trailKey = row => [row.status, row.delivery, row.needs_approval,row.recovered_at].join("/");
  async function loadTimeline(trail, row) {
    trail.loading = true;
    trail.error = false;
    trail.key = trailKey(row);
    drawDetail();
    try {
      const data = await request("/api/v1/tasks/"+row.id+"/timeline");
      if (detail?.trail !== trail || row.id !== selected || !me) return;
      if (data.id !== row.id || !Array.isArray(data.events)) throw new Failure(404);
      trail.data = data;
      trail.next = Date.now()+inventoryInterval;
    } catch (err) {
      if (detail?.trail !== trail || row.id !== selected || !me) return;
      trail.error = true;
      trail.data = null;
      if (err.status === 429) problem(err);
    } finally {
      trail.loading = false;
      if (detail?.trail === trail && row.id === selected && me) drawDetail();
    }
  }
  function timeline(row) {
    const trail = detail.trail ||= {open:false};
    const section = el("section","timeline");
    const toggle = button("timeline","clock",() => {
      if (detail?.trail !== trail) return;
      trail.open = !trail.open;
      if (trail.open && !trail.loading && (!trail.data || trail.key !== trailKey(row) ||
          Date.now() >= trail.next)) loadTimeline(trail, row);
      else drawDetail();
    });
    toggle.setAttribute("aria-expanded", String(trail.open));
    toggle.setAttribute("aria-controls","task-events");
    const area = el("div","events");
    area.id = "task-events";
    area.hidden = !trail.open;
    area.setAttribute("aria-busy", String(!!trail.loading));
    section.append(toggle,area);
    if (!trail.open) return section;
    if (trail.error) {
      area.append(el("p","hint",t("noTimeline")),button("retry",null,() => loadTimeline(trail,row),"border"));
      return section;
    }
    if (!trail.data) {
      area.append(el("p","hint",t("loading")));
      return section;
    }
    const list = el("ol");
    if (trail.data.truncated) area.append(el("p","hint",t("earlier")));
    for (const event of trail.data.events) {
      const item = el("li");
      const warning = ["delivery_unknown","turn_interrupted","relay_parked","approval_unavailable",
        "approval_timed_out","approval_rejected","approval_policy_denied"].includes(event.kind);
      const failed = ["turn_failed","delivery_failed"].includes(event.kind);
      const good = ["delivery_delivered","relay_resumed","result_saved","result_recovered"].includes(event.kind);
      item.className = failed ? "bad" : warning ? "warn" : good ? "good" : "";
      const when = el("time","",event.at ? new Date(event.at).toLocaleString(ru ? "ru-RU" : "en-GB",{
        day:"2-digit", month:"short", hour:"2-digit", minute:"2-digit", second:"2-digit"
      }) : t("undated"));
      if (event.at) { when.dateTime = event.at; when.title = date(event.at); }
      const info = el("div","event-info");
      info.append(when,el("span","",t(event.source)));
      item.append(info,el("span","",t(event.kind)));
      if (Number.isInteger(event.hops)) {
        const path = event.hops === 0 ? t("direct") : ru
          ? event.hops + (event.hops === 1 ? " посредник" : " посредника")
          : event.hops + (event.hops === 1 ? " relay" : " relays");
        const badge = el("span","event-path",path);
        badge.title = t("reported");
        item.append(badge);
      }
      list.append(item);
    }
    area.append(list);
    return section;
  }
  function drawDetail() {
    const area = $("turn");
    if (!selected) { area.replaceChildren(empty("inbox","choose","chooseHint")); return; }
    if (!detail || detail.row.id !== selected) { area.replaceChildren(empty("clock","loading")); return; }
    const {row, result} = detail;
    const head = el("div","turn-head");
    head.append(el("h2","",row.agent),status(row.needs_approval ? "needs" : row.status));
    const meta = el("div","meta");
    const id = button(row.id,"copy",() => copy(row.id),"mono");
    id.title = t("copyId");
    meta.append(el("span","source",source(row.channel)),stamp(row.created_at),id);
    if (/^[A-Za-z0-9_-]{1,64}$/.test(row.id)) {
      const url = location.origin + "/#task=" + row.id;
      const link = button("copyTask","branch",async () => {
        try {
          await navigator.clipboard.writeText(url);
          if (!link.isConnected) return;
          link.setAttribute("aria-live","polite");
          link.replaceChildren(icon("check"), el("span","",t("copied")));
          setTimeout(() => {
            if (link.isConnected) link.replaceChildren(icon("branch"), el("span","",t("copyTask")));
          }, 2400);
        }
        catch {
          if (!me || selected !== row.id || !link.isConnected) return;
          const field = el("input","link-text");
          field.readOnly = true; field.value = url;
          field.setAttribute("aria-label",t("copyTask"));
          link.replaceWith(field); field.select();
        }
      },"task-link");
      link.title = t("linkHint");
      meta.append(link);
    }
    if (row.delivery) meta.append(el("span",row.delivery,t("delivery")+" · "+t(row.delivery)));
    const items = [head,meta,timeline(row)];
    if (row.recovered_at) {
      const recorded = el("p","hint recovered",t("recoveredHint")+" ");
      recorded.append(stamp(row.recovered_at));
      items.push(recorded);
    }
    if (result?.prompt) items.push(block("question","prompt",result.prompt,"enter"));
    if (result?.answer) items.push(block("answer","answer",result.answer,"reply"));
    else {
      const hint = row.status === "running" ? (row.needs_approval ? "waitingHint" : "workHint")
        : has("results") ? "noResult" : "noRead";
      if (!controls?.approvals?.length) items.push(el("p","hint",t(hint)));
    }
    if ((row.status === "interrupted" && !row.recovered_at) || row.delivery === "unknown") {
      items.push(el("p","hint attention",t("noReplay")));
    }
    for (const window of row.approval_windows || []) {
      const note = el("div","audience");
      const names = window.channels.map(source).join(" · ");
      note.append(el("span","",names ? t("reviewers") : t("nobody")));
      if (names) note.append(el("strong","",names));
      if (row.approval_windows.length !== 1 || !(controls?.approvals?.length || controls?.handoffs?.length))
        note.append(el("span","",deadline(window.expires_at)));
      items.push(note);
    }
    for (const decision of controls?.approvals || []) items.push(review(row,decision));
    for (const transfer of controls?.handoffs || []) {
      const section = el("section","handoff");
      const target = "…" + transfer.target_id.slice(-6);
      section.append(el("h3","",t(transfer.active ? "onAnother" : "inactiveTarget")),
        el("p","",target + " · " + deadline(transfer.expires_at)));
      const withdraw = button("withdraw","close",() => confirm("withdraw","withdrawHint",
        row.agent+" · "+row.id+" → "+target,
        () => perform("/tasks/"+row.id+"/withdraw",{approval_id:transfer.id},"withdrawn")),"border");
      withdraw.disabled = !writable();
      section.append(withdraw);
      items.push(section);
    }
    const buttons = el("div","buttons");
    if (controls?.can_continue)
      buttons.append(button("follow","reply",() => compose(row),"border"));
    if (controls?.can_cancel)
      buttons.append(button("cancel","stop",() => confirm("cancel", "cancelHint", row.agent+" · "+row.id,
        () => perform("/tasks/"+row.id+"/cancel",{}, "cancelledHint")),"danger"));
    if (buttons.childElementCount) {
      for (const child of buttons.children) child.disabled = !writable();
      items.push(buttons);
    }
    const focused = area.contains(document.activeElement) && document.activeElement;
    const index = focused ? [...area.querySelectorAll("button")].indexOf(focused) : -1;
    const old = area.querySelectorAll("button")[index];
    area.replaceChildren(...items);
    const replacement = area.querySelectorAll("button")[index];
    if (replacement && replacement.textContent === old?.textContent)
      replacement.focus({preventScroll:true});
  }
  function deadline(value) {
    return t("decisionExpiry")+" "+new Date(value).toLocaleString(ru ? "ru-RU" : "en-GB",
      {day:"2-digit",month:"short",hour:"2-digit",minute:"2-digit",second:"2-digit"});
  }
  function review(row, decision) {
    const section = el("section","decision");
    const data = decision.input_text;
    const action = [decision.kind, decision.title].filter(Boolean).join(" · ");
    const caption = deadline(decision.expires_at);
    section.append(el("h3","",t(decision.delegated ? "incoming" : "inspect")),el("div","",action),
      el("pre","",data),el("small","",caption));
    if (decision.restricted) section.append(el("p","hint",t("hidden")));
    const buttons = el("div","buttons");
    for (const choice of ["reject_once","allow_once"]) {
      if (!decision.choices.includes(choice)) continue;
      const yes = choice==="allow_once";
      const node = button(choice, yes ? "check" : "close",() => {
        confirm(choice, row.agent+" · "+row.id+" · "+caption,action+"\n"+data,
          () => perform("/tasks/"+row.id+"/decide",{approval_id:decision.id,decision:choice},"settled"));
      },yes ? "primary" : "border");
      node.disabled = !writable() || Date.parse(decision.expires_at)<Date.now();
      buttons.append(node);
    }
    section.append(buttons);
    if (!decision.delegated && decision.choices.length && has("handoff") && controls.handoff_targets) {
      const targets = el("div","targets");
      targets.append(el("strong","",t("sendDecision")));
      if (!controls.handoff_targets.length) targets.append(el("p","hint",t("noRecipients")));
      for (const target of controls.handoff_targets) {
        const label = target.name + " · …" + target.id.slice(-6);
        const send = button(label,"phone",() => confirm("sendDecision","sendHint",
          target.name+" · "+target.id+"\n"+row.agent+" · "+row.id+"\n"+action+"\n"+data,
          () => perform("/tasks/"+row.id+"/handoff",{
            approval_id:decision.id, target_id:target.id, presence:target.presence
          },"approval_handoff")),"border");
        send.disabled = !writable() || Date.parse(decision.expires_at)<=Date.now();
        targets.append(send);
      }
      section.append(targets);
    }
    return section;
  }
  function drawSession() {
    const summary = el("div","node-name");
    summary.append(icon("phone"),el("h2","",me.name));
    const actions = el("div","buttons");
    actions.append(button("logout","logout",() => {
      confirm("logout","signoutHint",me.name+" · "+me.id,logout);
    },"danger"));
    $("device").replaceChildren(summary,facts([["deviceId",me.id,"mono"],...grantInfo(me).slice(1),
      ["expires",date(me.expires_at)]]),actions);
  }
  function routeSummary(node) {
    const via = node.link?.via;
    if (!Array.isArray(via)) return t("pathUnknown");
    if (!via.length) return t("direct");
    return ru ? (via.length === 1 ? "Через один узел" : "Через "+via.length+" узла")
      : (via.length === 1 ? "Via one relay" : "Via "+via.length+" relays");
  }

  function drawHealth(node, live) {
    const box = $("mesh-health"), link = node.link, data = link?.health;
    const key = JSON.stringify([node.id, ru, live, data, link?.last_overflow_at, link?.order_reason, link?.via]);
    if (box.dataset.last === key) return;
    box.dataset.last = key;
    const refocus = box.contains(document.activeElement);
    const open = box.dataset.node === node.id && box.querySelector("details")?.open;
    box.dataset.node = node.id;
    box.replaceChildren();
    box.hidden = !link;
    if (!link) return;
    if (link.order_reason && Object.hasOwn(messages, "order-"+link.order_reason)) {
      const order = el("div","mesh-order");
      order.append(el("span","",t("orderTitle")),el("strong","",t("order-"+link.order_reason)));
      box.append(order);
    }
    if (link.last_overflow_at) {
      box.append(el("p","mesh-warning",t("overflow")+" · "+date(link.last_overflow_at,true)));
    }
    if (!data) {
      box.append(el("p","mesh-empty",t("noReport"))); return;
    }
    const stale = !live || data.stale;
    const group = el("details","");
    group.open = !!open;
    const header = el("summary","");
    header.append(el("strong","",t("health")));
    const info = [t("lastReport")+" "+date(data.reported_at,true)];
    if (data.capacity) info.push(t("inUse")+" "+data.active+"/"+data.capacity);
    if (stale) info.unshift(t("staleReport"));
    header.append(el("span",stale ? "aged" : "",info.join(" · ")));
    group.append(header);
    const body = el("div","mesh-data");
    for (const [at,title] of [[data.busy_at,"lastBusy"],[data.refused_at,"trustFailed"]]) {
      if (at) body.append(el("p","mesh-alert",t(title)+" · "+date(at,true)));
    }
    if (data.probes.length) {
      body.append(el("h3","",t("backupCheck")),el("p","hint",t("testOnly")));
      const list = el("ul","mesh-checks");
      for (const p of data.probes) {
        const old = stale || p.stale;
        const missing = p.result === "probe-unsupported";
        const outcome = old ? "aged" : missing ? "unmeasured"
          : p.result === "auth-required" ? "reachable" : "blocked";
        const item = el("li",outcome);
        const path = p.via.length ? p.via.join(" → ") : t("direct");
        const name = p.hop ? path+" · "+t("segment")+" "+p.hop : path;
        const title = el("div","mesh-check-heading");
        title.append(el("strong","",name),el("span","mesh-state",t("check-"+outcome)));
        const facts = [date(p.checked_at,true)];
        if (!missing) facts.push(p.elapsed_ms+" "+t("milliseconds"));
        if (!old && Array.isArray(link.via) && link.via.length === p.via.length &&
          p.via.every((id,i) => id && id === link.via[i])) {
          item.classList.add("current-path");
          facts.unshift(t("usedPath"));
        }
        item.append(title,el("small","",facts.join(" · ")),el("p","",t(missing ? "probe-unsupported" : "probe-"+p.result)));
        list.append(item);
      }
      body.append(list);
    }
    body.append(el("h3","",t("certificateUntil")));
    const certs = el("dl","mesh-certs");
    for (const item of [{node:t("thisNode"),certificate:data.certificate}, ...data.neighbors]) {
      certs.append(el("dt","",item.node),el("dd","",date(item.certificate)));
    }
    body.append(certs);
    group.append(body); box.append(group);
    if (refocus) header.focus({preventScroll:true});
  }

  function drawMap() {
    const map = $("map");
    if (!fleet.length) { map.replaceChildren(); activeNode = null; return; }
    const byId = new Map(fleet.map(n => [n.id,n]));
    const target = byId.get(activeNode) || fleet.find(n => n.status === "online" && n.link?.via?.length)
      || fleet.find(n => n.status === "online") || fleet[0];
    activeNode = target.id;
    const link = target.link, via = link?.via;
    const connected = target.status === "online", live = online && connected;
    const known = Array.isArray(via);
    // Keep the combobox and its keyboard selection through background snapshots.
    if (!$("route-target")) {
      const header = el("div", "route-header");
      const heading = el("h2",""); heading.id = "route-heading";
      const field = el("select",""); field.id = "route-target";
      field.onchange = () => { activeNode = field.value; drawMap(); };
      header.append(heading,field);
      const path = el("ol",""); path.id = "route-path";
      const note = el("div",""); note.id = "route-note";
      const facts = el("div",""); facts.id = "route-facts";
      facts.setAttribute("aria-live","polite");
      const diagnostics = el("div",""); diagnostics.id = "mesh-health";
      map.replaceChildren(header,path,note,facts,diagnostics);
    }
    const field = $("route-target");
    field.setAttribute("aria-label",t("computer"));
    const heading = $("route-heading");
    heading.textContent = t(live || !known ? "route" : "lastPath");
    const options = fleet.map(n => n.name === n.id ? n.name : n.name+" · "+n.id);
    if (field.options.length !== fleet.length || fleet.some((node,i) =>
      field.options[i].value !== node.id || field.options[i].textContent !== options[i])) {
      field.replaceChildren(...fleet.map((node,i) => {
        const option = el("option","",options[i]);
        option.value = node.id;
        return option;
      }));
    }
    field.value = target.id;
    field.hidden = fleet.length < 2;
    const path = $("route-path"), note = $("route-note"), facts = $("route-facts");
    path.setAttribute("aria-label",t("toward"));
    path.replaceChildren(); note.replaceChildren();
    map.classList.toggle("inactive",!live);
    path.hidden = !known;
    if (known) {
      path.className = via.length ? "relayed" : "direct";
      function station(glyph, name, label, cls) {
        const item = el("li",cls);
        const mark = el("div","route-icon"); mark.append(icon(glyph));
        const text = el("div","route-text");
        text.append(el("strong","",name),el("small","",label));
        item.append(mark,text); path.append(item);
      }
      station("server",t("dispatcher"),t("sourcePoint"),"origin");
      [...via].reverse().forEach((id,index) => {
        const relay = id && byId.get(id);
        station("relay",relay?.name || (t("hop")+" "+(index+1)),relay?.id || t("hiddenNode"),
          relay ? "relay" : "relay anonymous");
      });
      station(target.role === "relay" ? "relay" : "monitor",target.name,target.id,"destination");
    } else {
      const info = el("div","route-unknown");
      info.append(icon("monitor"),el("strong","",target.name),el("span","",t(
        target.status === "disabled" ? "disabled" : "pathUnknown"
      )));
      note.append(info);
    }
    if (link?.recovering) {
      const warning = el("div","route-recovery");
      warning.append(icon("clock"),el("span","",t("recovering")));
      note.append(warning);
    }
    const details = [];
    if (!online) details.push(t("snapshot"));
    else details.push(t(target.status));
    if (target.role === "relay") details.push(t("relayOnly"));
    if (known) details.push(routeSummary(target));
    if (live && link?.latency_ms) details.push("RTT "+link.latency_ms+" "+t("milliseconds"));
    if (link?.unavailable === 1) details.push(t("lostDirect"));
    else if (link?.unavailable > 1) {
      const n = link.unavailable;
      details.push(ru ? "При подключении "+n+(n < 5 ? " пути" : " путей")+" не отвечали"
        : n+" paths were unavailable at connection time");
    }
    if (link?.since) details.push(t(connected ? "connectedAt" : "lostAt")+" "+date(link.since,true));
    const key = JSON.stringify([target.id,details]);
    drawHealth(target,live);
    if (facts.dataset.last !== key) {
      facts.dataset.last = key;
      facts.replaceChildren(...details.map(value => el("span","",value)));
    }
    for (const button of all("#fleet [data-route]")) {
      button.setAttribute("aria-pressed",String(button.dataset.route===activeNode));
    }
  }

  function drawFleet() {
    const count = fleet.filter(node => node.status==="online").length;
    const focus = document.activeElement?.dataset.route;
    $("node-summary").textContent = (online ? t("online") : t("snapshot"))+" · "+count+" / "+fleet.length;
    const cards = fleet.map(node => {
      const card = el("section","surface node");
      const head = el("div","node-name");
      const relayOnly = node.role === "relay";
      head.append(icon(relayOnly ? "relay" : "monitor"),el("h2","",node.name),online ? status(node.status) : status("snapshot"));
      card.append(head,el("p","mono",[node.id,...node.aliases].join(" · ")));
      if (fleet.length > 1 && node.status !== "disabled") {
        const path = button(routeSummary(node), "branch", () => {
          activeNode = node.id; drawMap();
          $("route-target").focus({preventScroll:true});
          $("map").scrollIntoView({block:"nearest"});
        },"path-button");
        path.dataset.route = node.id;
        path.setAttribute("aria-label",t("showRoute")+" · "+node.name);
        path.setAttribute("aria-controls","map");
        card.append(path);
      }
      const tags = el("div","tags");
      if (relayOnly) tags.append(el("span","tag",t("relayOnly")),el("p","hint",t("relayHint")));
      for (const alias of relayOnly ? [] : node.agents) {
        const address = node.id+"/"+alias;
        if (writable() && roster?.can_launch && roster.agents.includes(address)) {
          const start = button("new","new",() => compose(null,address),"tag");
          start.querySelector("span").textContent = alias;
          start.title = t("new");
          start.setAttribute("aria-label",t("new")+" · "+address);
          tags.append(start);
        } else tags.append(el("span","tag",alias));
      }
      if (!tags.childElementCount) tags.append(el("p","hint",t("noAgents")));
      card.append(tags);
      return card;
    });
    $("fleet").replaceChildren(...(cards.length ? cards : [empty("monitor","nodeEmpty","nodeHint")]));
    drawMap();
    if (focus) all("#fleet [data-route]").find(b => b.dataset.route === focus)?.focus({preventScroll:true});
  }

  function updateSubmit() {
    const ready = draft || ($("target").value && roster?.can_launch && roster.agents.includes($("target").value));
    $("submit").disabled = !(writable() && ready && $("prompt").value.trim());
  }
  function compose(row = null, address) {
    if (!writable()) return;
    if (!row && !roster?.agents.length) { notice("offlineHint",true); return; }
    draft = row;
    $("compose-title").textContent = t(row ? "follow" : "new");
    $("reply-target").hidden = !row;
    $("target-label").hidden = Boolean(row);
    $("reply-target").textContent = row ? row.agent + " · " + row.id : "";
    $("target").replaceChildren(...(roster?.agents || []).map(k => new Option(k,k)));
    if (address) $("target").value = address;
    $("prompt").value = "";
    updateSubmit();
    $("compose").showModal();
    $("prompt").focus();
  }
  function confirm(key, hint, data, action) {
    if (!me || pendingAction) return;
    confirmFn = action;
    $("confirm-title").textContent = t(key);
    $("confirm-hint").textContent = t(hint);
    $("confirm-data").textContent = data;
    $("accept").textContent = t(key);
    $("accept").className = key==="allow_once" ? "primary" : "danger";
    $("confirm").showModal();
  }
  async function logout() {
    if (!me) return;
    const id = me.id;
    try {
      await request("/logout",{});
      clearPrivate();
      gate("ended","instructions");
    } catch (err) {
      if (err.status !== 401) {
        clearPrivate("signoutFailed");
        $("gate-meta").hidden = false;
        $("gate-meta").append(el("pre","", "acpgw devices revoke "+id));
      }
    }
  }
  async function perform(path, body, success) {
    if (!writable()) return;
    pendingAction = true;
    paint(); notice(null);
    const epoch = generation;
    const requestId = crypto.randomUUID().replaceAll("-","");
    let accepted;
    try {
      let result;
      let reconcile = false;
      try {
        result = await request("/control/v1"+path,{request_id:requestId,...body});
        reconcile = result.state === "pending";
      } catch (err) {
        if (err.status && err.status < 500 && err.status !== 408) throw err;
        reconcile = true;
      }
      // A missing reply only triggers a read. Never resubmit the user's action.
      if (reconcile) {
        result = null;
        for (let attempt=0;attempt<6 && epoch===generation;attempt++) {
          await wait(900);
          if (!me || epoch!==generation) return;
          try {
            const receipt = await request("/control/v1/operations/"+requestId);
            if (receipt.job_id) { result = receipt; break; }
          } catch (err) {
            if (err.status===401) return;
          }
        }
      }
      if (!result?.job_id) throw new Failure(409,"outcome unknown");
      accepted = result.job_id;
    } catch (err) {
      if (me && epoch===generation) {
        const unknown = !err.status || err.message.includes("outcome unknown");
        notice(unknown ? "uncertain" : errorKey(err),true);
        scrollTo(0,0);
      }
    } finally {
      if (epoch===generation) {
        pendingAction = false;
        paint();
      }
    }
    if (!me || epoch !== generation) return;
    if (accepted) {
      toast(success);
      if (success === "started") {
        pages = [null]; page = previous = null; filter = "all"; criteria = {};
        $("channel").value = $("agent").value = "";
        $("filters").hidden = true; $("tune").setAttribute("aria-expanded","false");
        openTask(accepted);
      }
    }
    await refresh(true);
  }

  $("submit").onclick = () => {
    if (!writable() || $("submit").disabled) return;
    const row = draft, agent = $("target").value, prompt = $("prompt").value.trim();
    $("compose").close();
    $("prompt").value = "";
    perform(row ? "/tasks/"+row.id+"/continue" : "/tasks", row ? {prompt} : {agent,prompt},"started");
  };
  $("accept").onclick = () => {
    const action = confirmFn;
    confirmFn = null;
    $("confirm").close();
    action?.();
  };
  $("prompt").oninput = $("target").onchange = updateSubmit;
  $("compose").onclose = () => { draft = null; $("prompt").value = ""; };
  $("confirm").onclose = () => {
    confirmFn = null;
    $("confirm-data").replaceChildren();
    $("confirm-hint").replaceChildren();
  };
  all(".dismiss").forEach(node => node.onclick = () => node.closest("dialog").close());
  $("new").onclick = () => compose();
  $("retry").onclick = () => connect();
  $("notify").onclick = notifications;
  $("refresh").onclick = () => refresh(true);
  $("back").onclick = () => history.state?.detail ? history.back() : backToQueue();
  $("lang").onclick = () => {
    ru = !ru; translate();
    if (me) {
      $("channel").options[0].text = t("all");
      sections(); paint(); state(online ? "live" : "offline");
    } else if (gateView) gate(...gateView);
  };
  $("tune").onclick = () => {
    $("filters").hidden = !$("filters").hidden;
    $("tune").setAttribute("aria-expanded",String(!$("filters").hidden));
  };
  $("apply").onclick = () => {
    criteria = {};
    for (const id of ["channel","agent"]) {
      const value = $(id).value.trim();
      if (value) criteria[id] = value;
    }
    browse(true);
  };
  $("agent").onkeydown = event => { if (event.key==="Enter") $("apply").click(); };
  $("reset").onclick = () => {
    $("channel").value = $("agent").value = "";
    criteria = {}; filter = "all"; browse(true);
  };
  $("prev").onclick = () => { if (pages.length>1) { pages.pop(); browse(); } };
  $("next").onclick = () => { if (page?.next_before) { pages.push(page.next_before); browse(); } };
  all("[data-tab]").forEach(node => node.onclick = () => switchTab(node.dataset.tab));
  all("[data-filter]").forEach(node => node.onclick = () => {
    filter = node.dataset.filter; browse(true);
  });
  window.addEventListener("hashchange", () => {
    const next = /^#pair=([a-zA-Z0-9_-]{43})$/.exec(location.hash)?.[1];
    const task = taskFragment();
    if (location.hash) history.replaceState(null, "", "/");
    if (task && me && !pendingAction && !document.querySelector("dialog[open]")) {
      openTask(task, true);
      return;
    }
    if (!next) return;
    if (me) { notice("already"); return; }
    generation++;
    connect(next);
  });
  window.addEventListener("popstate", () => { if (opened) backToQueue(); });
  window.addEventListener("offline", () => { if (me) problem(new Failure(0)); });
  window.addEventListener("online", () => { if (me) { refresh(true); subscribe(); } });
  window.addEventListener("pagehide", () => { if (me) clearPrivate(); });
  window.addEventListener("pageshow", event => { if (event.persisted) connect(); });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && me) { refresh(true); subscribe(); }
  });
  mobile.addEventListener("change", () => {
    if (!me) return;
    if (!mobile.matches && !selected && page?.tasks.length) {
      selected = page.tasks[0].id; loadDetail(selected);
    }
    if (!mobile.matches) opened = false;
    sections(); paint();
  });
  translate(); connect(ticket); ticket = null;
})();
