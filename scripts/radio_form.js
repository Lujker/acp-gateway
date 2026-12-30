/* This file is embedded by record_radio.py. No server, remote resources or saved browser state. */
(() => {
  "use strict";
  const config = JSON.parse(document.getElementById("settings").textContent);
  const study = config.study;
  const ru = document.documentElement.lang === "ru";
  const t = (a, b) => (ru ? a : b);
  const ms = t("мс", "ms");
  const day = 86400000;
  const labels = Object.assign(config.labels, {
    synthetic: t("Учебный пример", "Synthetic example"),
    hardware: t("Физические устройства", "Hardware"),
    "android-android": "Android ↔ Android",
    "android-windows": "Android ↔ Windows",
    "android-linux": "Android ↔ Linux",
    none: t("Без остановки", "No stop"),
    manual: t("Остановлено вручную", "Stopped manually"),
    matched: t("Условия совпадают", "Matched conditions"),
    changed: t("Условия изменились", "Changed conditions"),
    charging: t("Подключена зарядка", "Charging"),
    "clock-reset": t("Сброс часов", "Clock reset"),
  });
  const units = { nWh: t("нВт·ч", "nWh"), uWh: t("мкВт·ч", "µWh"), mWh: t("мВт·ч", "mWh") };
  for (const id of config.meters) {
    const [kind, unit] = id.split("-");
    const mode = kind === "remaining" ? t("Остаток", "Remaining") : t("Расход", "Used");
    labels[id] = mode + " · " + units[unit];
  }

  const root = document.getElementById("book");
  function el(tag, attrs, ...items) {
    const result = Object.assign(document.createElement(tag), attrs);
    result.append(...items);
    return result;
  }
  const box = (className, ...items) => el("div", { className }, ...items);
  const note = (text) => el("p", { className: "fine" }, text);
  const heading = (text) => el("h2", { tabIndex: -1 }, text);
  const label = (name, control) => el("label", {}, el("span", {}, name), control);
  function button(id, text, action, primary = false) {
    const b = el("button", { type: "button", id, className: primary ? "primary" : "" }, text);
    b.addEventListener("click", action);
    return b;
  }
  function options(control, choices, value) {
    control.replaceChildren(...choices.map((k) => new Option(labels[k], k)));
    control.value = choices.includes(value) ? value : choices[0];
  }
  function choice(parent, id, name, choices, value) {
    const s = el("select", { id, autocomplete: "off" });
    options(s, choices, value);
    parent.append(label(name, s));
    return s;
  }
  function input(parent, id, name, value) {
    const ctrl = el("input", {
      id,
      type: "text",
      inputMode: "numeric",
      autocomplete: "off",
      spellcheck: false,
      value: value ?? "",
      placeholder: "—",
    });
    parent.append(label(name, ctrl));
    return ctrl;
  }
  const invalid = Symbol();
  function fail(ctrl, text) {
    const details = ctrl.closest("details");
    if (details) details.open = true;
    message(text, true);
    ctrl.setCustomValidity(text);
    ctrl.focus();
    ctrl.reportValidity();
    throw invalid;
  }
  function number(ctrl, max = config.maxCount, low = 0, required = false) {
    ctrl.setCustomValidity("");
    const s = ctrl.value.trim();
    if (!required && s === "") return null;
    const digits = s.replace(/^0+(?=[0-9])/, "");
    const limit = String(max);
    if (
      !/^[0-9]+$/.test(digits) ||
      digits.length > limit.length ||
      (digits.length === limit.length && digits > limit) ||
      Number(digits) < low
    ) {
      fail(ctrl, t("Введите целое число от ", "Enter an integer from ") + low + t(" до ", " to ") + limit);
    }
    // Preserve long decimal strings, including those from a previous run.
    return digits.length > 15 ? digits : Number(digits);
  }
  function guarded(action) {
    return () => {
      try {
        action();
      } catch (error) {
        if (error !== invalid) throw error;
      }
    };
  }
  let dirty = false;
  function changed() {
    dirty = true;
    saved.hidden = true;
    preview.value = "";
  }
  root.addEventListener("input", (e) => {
    if (e.target.id === "run") return;
    if (e.target.setCustomValidity) e.target.setCustomValidity("");
    changed();
  });
  window.addEventListener("beforeunload", (e) => {
    if (dirty) {
      e.preventDefault();
      e.returnValue = true;
    }
  });
  const banner = el("strong", { className: "source", id: "origin" });
  const alert = el("p", { id: "notice", role: "status", ariaLive: "polite" });
  function message(text, warning = false) {
    if (alert.textContent === text) return;
    alert.textContent = text;
    alert.className = warning ? "incomplete" : "recorded";
  }
  root.append(
    box("line", box("brand", el("i", { ariaHidden: "true" }), "ACP Gateway"), banner),
    el("h1", {}, t("Журнал наблюдений", "Field notebook")),
    el(
      "p",
      {},
      t(
        "Заполняйте на одном устройстве. Страница работает без сети. Сохраните JSON перед закрытием.",
        "Use one device to record the trial. Works offline. Save the JSON before closing.",
      ),
    ),
  );

  const planTitle = el("summary", {}, t("План серии", "Series plan"));
  const plan = el("details", { open: !study.runs.length }, planTitle);
  const fields = el("fieldset", {});
  const identity = box("grid"),
    meters = box("grid"),
    goals = box("grid four"),
    caps = box("grid");
  const source = choice(
    identity,
    "evidence",
    t("Источник данных", "Evidence"),
    study.evidence === "jvm-loopback" ? [study.evidence] : ["synthetic", "emulator", "hardware"],
    study.evidence,
  );
  source.disabled = config.imported;
  const pair = choice(
    identity,
    "pair",
    t("Пара устройств", "Device pair"),
    ["android-windows", "android-linux", "android-android"],
    study.pair,
  );
  const state = choice(
    identity,
    "state",
    t("Состояние телефона", "Phone state"),
    ["foreground", "screen-off", "saver", "doze", "process-loss", ...config.blocked],
    study.state,
  );
  const link = choice(identity, "link", t("Канал", "Link"), Object.keys(config.roles), study.link);
  const role = choice(
    identity,
    "role",
    t("Роль телефона", "Phone role"),
    config.roles[link.value],
    study.role,
  );
  link.addEventListener("change", () => options(role, config.roles[link.value], null));
  const lan = choice(
    identity,
    "lan",
    t("Общая сеть", "LAN"),
    ["shared", "phone-hotspot", "peer-hotspot", "absent"],
    study.lan,
  );
  const phone = choice(meters, "phone", labels.phone_mw, ["unknown", ...config.meters], study.meters.phone);
  const peer = choice(meters, "peer", labels.peer_mw, ["unknown", ...config.meters], study.meters.peer);
  const traffic = choice(
    meters,
    "traffic",
    labels.bytes_per_second,
    ["unknown", "app", "interface"],
    study.meters.traffic,
  );
  const count = input(goals, "runs", t("Замеров", "Paired runs"), study.plan.runs);
  const windows = input(goals, "windows", t("Окон за замер", "Windows per run"), study.plan.windows);
  const span = input(goals, "window_ms", t("Длина окна, мс", "Window, ms"), study.plan.window_ms);
  const slack = input(goals, "slack_ms", t("Допуск, мс", "Tolerance, ms"), study.plan.slack_ms);
  const limits = {};
  for (const key of ["phone_mw", "peer_mw", "bytes_per_second"]) {
    const unit = key === "bytes_per_second" ? t("Б/с", "B/s") : t("мВт", "mW");
    limits[key] = input(caps, key, labels[key] + ", " + unit, study.plan[key]);
  }
  fields.append(
    el("legend", {}, t("Условия и приборы", "Conditions and meters")),
    identity,
    meters,
    goals,
    el("h3", {}, t("Предел прироста относительно простоя", "Increase limits over idle")),
    caps,
    note(
      t(
        "Числа в начальном плане приведены для примера. Задайте пределы до испытания. Пустое поле означает, что данные неизвестны.",
        "The initial numbers are examples. Set limits before testing. Leave unknown values blank.",
      ),
    ),
  );
  plan.append(fields);
  root.append(plan);
  function showOrigin() {
    banner.textContent = labels[source.value] + " · " + labels[link.value];
    banner.dataset.mode = source.value;
  }
  showOrigin();
  source.addEventListener("change", showOrigin);
  link.addEventListener("change", showOrigin);
  function readPlan() {
    if (fields.disabled) return;
    const runs = number(count, 128, 1, true);
    const per = number(windows, config.maxWindows, 1, true);
    const duration = number(span, day, 1, true);
    if (runs * per > config.maxWindows)
      fail(windows, t("Превышено число окон в серии.", "Too many windows in the series."));
    if (duration * per > day) fail(span, t("Окна занимают больше суток.", "Windows exceed one day."));
    const data = { runs, windows: per, window_ms: duration, slack_ms: number(slack, day, 0, true) };
    for (const key of Object.keys(limits)) data[key] = number(limits[key]);
    Object.assign(study, {
      plan: data,
      pair: pair.value,
      evidence: source.value,
      state: state.value,
      link: link.value,
      role: role.value,
      lan: lan.value,
      meters: { phone: phone.value, peer: peer.value, traffic: traffic.value },
    });
  }

  function clockPanel(phase, row) {
    const data = row[phase];
    const group = el("fieldset", { className: "panel" }, el("legend", {}, labels[phase]));
    const observer = input(
      group,
      phase + "-ms",
      t("Время наблюдения, мс", "Observed duration, ms"),
      data?.ms,
    );
    const parts = {};
    for (const key of ["phone", "peer", "traffic"]) {
      const meter = study.meters[key];
      const volume = key === "traffic";
      const prefix = phase + "-" + key;
      const reading = box("grid " + (volume ? "two" : ""));
      const item = key === "traffic" ? labels.bytes_per_second : labels[key + "_mw"];
      // A lost counter can still have a known observation duration.
      if (meter === "unknown") {
        if (data?.meter_ms[key] != null) {
          const duration = input(
            group,
            prefix + "-ms",
            item + " · " + t("только время, мс", "duration only, ms"),
            data.meter_ms[key],
          );
          parts[key] = { duration };
        }
        continue;
      }
      group.append(el("h3", {}, item + " · " + labels[meter]), reading);
      const start = input(
        reading,
        prefix + "-start",
        volume ? t("Байты", "Bytes") : t("Начало", "Start"),
        volume ? data?.bytes : data?.[key]?.[0],
      );
      const end = volume ? null : input(reading, prefix + "-end", t("Конец", "End"), data?.[key]?.[1]);
      const duration = input(reading, prefix + "-ms", t("Время, мс", "Time, ms"), data?.meter_ms[key]);
      parts[key] = { start, end, duration };
    }
    function read() {
      const result = {
        ms: number(observer, day, 1),
        phone: null,
        peer: null,
        bytes: null,
        meter_ms: { phone: null, peer: null, traffic: null },
      };
      for (const [key, x] of Object.entries(parts)) {
        result.meter_ms[key] = number(x.duration, day, 1);
        if (!x.start) continue;
        const first = number(x.start);
        if (!x.end) result.bytes = first;
        else {
          const last = number(x.end);
          if ((first === null) !== (last === null))
            fail(
              first === null ? x.start : x.end,
              t(
                "Нужны оба показания. Если пары нет, оставьте оба поля пустыми.",
                "Both readings are required. Leave both blank if unavailable.",
              ),
            );
          if (first !== null) result[key] = [first, last];
        }
      }
      const partsKnown = Object.values(result.meter_ms).some((x) => x !== null);
      return result.ms !== null ||
        result.phone ||
        result.peer ||
        result.bytes !== null ||
        partsKnown ||
        data?.ms === null
        ? result
        : null;
    }
    return { group, read };
  }

  function windowsPanel(row) {
    const max = study.plan.windows;
    const end = study.plan.window_ms - 1;
    const events = row.events;
    const size = 6;
    let edit = -1;
    let page = Math.max(0, Math.ceil(events.length / size) - 1);
    const title = heading(t("Окна связи", "Contact windows"));
    const total = el("strong", { id: "progress", ariaLive: "polite" });
    const editor = box("grid");
    const inputs = ["contact", "connection", "reply"].map((k) =>
      input(editor, k, labels[k] + ", " + ms, null),
    );
    function noDraft() {
      if (edit >= 0 || inputs.some((x) => x.value.trim() !== ""))
        fail(inputs[0], t("Запишите окно или очистите поля.", "Record the window or clear the fields."));
    }
    function push(values) {
      if (edit < 0) events.push(values);
      else events[edit] = values;
      page = Math.floor((edit < 0 ? events.length - 1 : edit) / size);
      changed();
      clear();
    }
    function record() {
      if (edit < 0 && events.length >= max) return;
      const first = number(inputs[0], end, 0, true);
      const connected = number(inputs[1], end, first);
      const reply = number(inputs[2], end, connected ?? 0);
      if (reply !== null && connected === null)
        fail(inputs[1], t("Укажите время соединения.", "Enter connection time."));
      push([first, connected, reply].filter((x) => x !== null));
    }
    function clear() {
      edit = -1;
      for (const x of inputs) {
        x.value = "";
        x.setCustomValidity("");
      }
      display();
      checkStop();
    }
    const add = button("record", t("Записать окно", "Record window"), guarded(record), true);
    const miss = button(
      "miss",
      t("Встречи не было", "No contact"),
      guarded(() => {
        if (inputs.some((x) => x.value.trim() !== ""))
          fail(inputs[0], t("Сначала очистите время встречи.", "Clear the timing fields first."));
        if (edit >= 0 || events.length < max) push([]);
      }),
    );
    const reset = button("clear", t("Очистить поля", "Clear fields"), clear);
    const undo = button(
      "undo",
      t("Убрать последнее окно", "Remove last window"),
      guarded(() => {
        noDraft();
        if (events.length && confirm(t("Удалить последнее наблюдение?", "Remove the last observation?"))) {
          events.pop();
          page = Math.max(0, Math.ceil(events.length / size) - 1);
          changed();
          display();
          checkStop();
        }
      }),
    );
    const prev = button("older", t("Раньше", "Earlier"), () => {
      page--;
      display();
    });
    const next = button("newer", t("Позже", "Later"), () => {
      page++;
      display();
    });
    const history = el("ol", { id: "history" });
    const pages = box("actions", prev, next);
    const hint = note(
      t("От начала одного окна, от 0 до ", "From one window start, from 0 to ") +
        end +
        " " +
        ms +
        t(
          ". Пропущен замер? Оставьте его незаписанным. Кнопка «Встречи не было» учитывает полное окно.",
          ". Leave unobserved windows unrecorded. “No contact” counts a fully observed window.",
        ),
    );
    function display() {
      total.textContent = events.length + " / " + max;
      const full = edit < 0 && events.length >= max;
      add.disabled = miss.disabled = full;
      undo.disabled = !events.length;
      for (const x of inputs) x.disabled = full;
      add.textContent =
        edit < 0 ? t("Записать окно", "Record window") : t("Заменить окно ", "Replace window ") + (edit + 1);
      pages.hidden = events.length <= size;
      prev.disabled = page <= 0;
      next.disabled = (page + 1) * size >= events.length;
      history.replaceChildren();
      history.start = page * size + 1;
      for (let i = page * size; i < Math.min((page + 1) * size, events.length); i++) {
        const a = events[i];
        const action = button(
          "edit-" + i,
          t("Изменить", "Edit"),
          guarded(() => {
            noDraft();
            edit = i;
            inputs.forEach((ctrl, j) => {
              ctrl.value = a[j] ?? "";
            });
            display();
            inputs[0].focus();
          }),
        );
        action.setAttribute("aria-label", t("Изменить окно ", "Edit window ") + (i + 1));
        const values = a.length ? a.join(" → ") + " " + ms : t("Без встречи", "No contact");
        history.append(el("li", {}, box("line", el("span", {}, values), action)));
      }
    }
    display();
    const group = el(
      "section",
      { className: "panel" },
      box("line", title, total),
      hint,
      editor,
      box("actions", add, miss, reset),
      history,
      box("line", pages, undo),
    );
    return { group, noDraft };
  }

  const current = el("section", { id: "current" });
  let index = study.runs.length - 1,
    active = null;
  function flush() {
    readPlan();
    if (!active) return;
    active.events.noDraft();
    const latest = active.read();
    study.runs[index] = latest;
  }
  function stopReason() {
    const blocked = config.blocked.includes(study.state);
    for (let i = 0; i < study.runs.length; i++) {
      const row = study.runs[i],
        editing = i === index && active;
      const cause = editing ? active.reason.value : row.reason;
      const recovery = editing ? active.recovery.value : row.recovery;
      if (config.stop.includes(cause)) return { i, text: labels[cause] };
      if (["different-id", "replayed"].includes(recovery)) return { i, text: labels[recovery] };
      if (blocked) {
        const bytes = ["idle", "trial"].some((phase) => {
          const val = editing ? document.getElementById(phase + "-traffic-start")?.value : row[phase]?.bytes;
          return study.meters.traffic === "app" && /[1-9]/.test(String(val));
        });
        if (row.events.some((x) => x.length) || recovery === "same-id" || bytes)
          return { i, text: t("Есть активность при запрете", "Activity while blocked") };
      }
    }
    return "";
  }
  const jump = el("select", { id: "run", autocomplete: "off" });
  jump.addEventListener(
    "change",
    guarded(() => {
      const next = Number(jump.value);
      jump.value = String(index);
      flush();
      index = next;
      draw();
    }),
  );
  const newRun = button(
    "new-run",
    t("Добавить замер", "Add run"),
    guarded(() => {
      flush();
      if (study.runs.length >= study.plan.runs || stopReason()) return;
      const prev = study.runs.at(-1);
      const order = prev?.order === "idle-first" ? "trial-first" : "idle-first";
      study.runs.push({
        number: study.runs.length + 1,
        order,
        setup: "unknown",
        idle: null,
        trial: null,
        events: [],
        reason: "none",
        recovery: "not-tried",
      });
      index = study.runs.length - 1;
      plan.open = false;
      changed();
      draw();
      current.querySelector("h2").focus();
    }),
    true,
  );
  const remove = button(
    "remove-run",
    t("Убрать последний замер", "Remove last run"),
    guarded(() => {
      if (index !== study.runs.length - 1 || index < 0) return;
      if (
        !confirm(t("Удалить весь последний замер и его окна?", "Remove the entire last run and its windows?"))
      )
        return;
      study.runs.pop();
      index--;
      changed();
      draw();
    }),
  );
  function checkStop() {
    const cause = stopReason();
    newRun.disabled = Boolean(cause) || (index >= 0 && study.runs.length >= study.plan.runs);
    if (cause) {
      const reason =
        t("Остановите опыт. Замер ", "Stop the trial. Run ") + (cause.i + 1) + " · " + cause.text + ".";
      const other = cause.i !== index;
      if (
        alert.className === "stop" &&
        alert.firstChild?.textContent === reason &&
        Boolean(alert.querySelector("button")) === other
      )
        return;
      alert.className = "stop";
      alert.textContent = reason;
      if (other) {
        const go = button(
          "go-stop",
          t("Перейти к замеру", "Go to run"),
          guarded(() => {
            flush();
            index = cause.i;
            draw();
            current.querySelector("h2").focus();
          }),
        );
        alert.append(go);
      }
      return;
    }
    if (index >= 0 && config.blocked.includes(study.state)) {
      message(
        t(
          "Ожидается тишина. При активности приложения прекратите опыт.",
          "Expect silence. Stop if the app shows activity.",
        ),
        true,
      );
      return;
    }
    message(
      t(
        "Форма только сохраняет показания. Следите за пределами во время опыта. Для расчёта используйте study_radio.py.",
        "This form only records data. Monitor limits during the trial. Use study_radio.py for analysis.",
      ),
    );
  }
  function draw() {
    active = null;
    fields.disabled = index >= 0 || study.evidence === "jvm-loopback";
    planTitle.textContent =
      index < 0
        ? t("План серии", "Series plan")
        : t("Условия серии · ", "Series settings · ") + labels[study.pair] + " · " + labels[study.role];
    jump.parentElement.hidden = index < 0;
    jump.replaceChildren(
      ...study.runs.map((r, i) => new Option(t("Замер ", "Run ") + r.number + " / " + study.plan.runs, i)),
    );
    jump.value = String(index);
    remove.hidden = index < 0 || index !== study.runs.length - 1;
    current.replaceChildren();
    if (index >= 0) {
      const row = study.runs[index];
      const settings = box("grid two");
      const order = choice(
        settings,
        "order",
        t("Порядок", "Order"),
        ["idle-first", "trial-first"],
        row.order,
      );
      const setup = choice(
        settings,
        "setup",
        t("Сопоставимость", "Comparison"),
        ["unknown", "matched", "changed", "charging", "clock-reset", "interrupted"],
        row.setup,
      );
      const reason = choice(
        settings,
        "reason",
        t("Причина остановки", "Stop reason"),
        ["none", "interrupted", "manual", ...config.stop],
        row.reason,
      );
      const recovery = choice(
        settings,
        "recovery",
        t("Сверка по LAN", "LAN check"),
        ["not-tried", "same-id", "unavailable", "different-id", "replayed"],
        row.recovery,
      );
      const idle = clockPanel("idle", row);
      const trial = clockPanel("trial", row);
      const times = box("samples");
      function sort() {
        times.replaceChildren(
          ...(order.value === "idle-first" ? [idle.group, trial.group] : [trial.group, idle.group]),
        );
      }
      order.addEventListener("change", sort);
      sort();
      const events = windowsPanel(row);
      const read = () => ({
        ...row,
        order: order.value,
        setup: setup.value,
        reason: reason.value,
        recovery: recovery.value,
        idle: idle.read(),
        trial: trial.read(),
      });
      active = { events, read, reason, recovery };
      current.append(
        el(
          "section",
          { className: "panel" },
          heading(t("Замер ", "Run ") + row.number),
          note(
            t(
              "Сверяйте исходный ID без повтора действия. При отзыве или истечении прав остановитесь.",
              "Check the original ID without repeating an action. Stop on revocation or expiry.",
            ),
          ),
          settings,
        ),
        events.group,
        note(
          t(
            "Для каждого прибора укажите его время. Нет показания — оставьте поле пустым.",
            "Enter each meter’s own elapsed time. Leave missing readings blank.",
          ),
        ),
        times,
        remove,
      );
    } else plan.open = true;
    checkStop();
  }
  current.addEventListener("input", checkStop);
  root.append(box("line nav", label(t("Открыть", "Select"), jump), newRun), alert, current);

  const preview = el("textarea", {
    id: "json",
    readOnly: true,
    spellcheck: false,
    rows: 6,
    autocomplete: "off",
  });
  const saved = box(
    "copy",
    note(
      t(
        "Скачивание запрошено. Проверьте файл в загрузках. Если он не появился, сохраните текст ниже в UTF-8.",
        "Download requested. Check your downloads. If the file is missing, save the text below as UTF-8.",
      ),
    ),
    label(t("Исходная запись", "Trial input"), preview),
  );
  saved.hidden = true;
  const save = button(
    "save",
    t("Сохранить JSON", "Save JSON"),
    guarded(() => {
      flush();
      checkStop();
      // Only long decimal counters use digit-only strings in this closed schema.
      const raw = JSON.stringify(study).replace(/"([0-9]{16,19})"/g, "$1") + "\n";
      preview.value = raw;
      saved.hidden = false;
      const url = URL.createObjectURL(new Blob([raw], { type: "application/json" }));
      const a = el("a", { href: url, download: "radio-" + study.evidence + "-" + Date.now() + ".json" });
      document.body.append(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
      dirty = false;
    }),
    true,
  );
  root.append(
    box(
      "panel bottom",
      save,
      note(
        t(
          "Для продолжения перенесите файл на ПК и выполните record_radio.py с параметром --resume.",
          "To resume, transfer the file to your computer and use record_radio.py with --resume.",
        ),
      ),
      saved,
    ),
  );
  draw();
})();
