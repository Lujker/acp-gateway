"""Write a standalone radio study report for private, offline viewing."""

import argparse
from pathlib import Path

import study_radio as lab

STYLE = Path(__file__).with_name("radio_report.css")

LABELS = {
    "synthetic": ("Синтетический пример", "Synthetic example"),
    "jvm-loopback": ("Локальный стенд JVM · заданные отказы", "JVM loopback · injected failures"),
    "emulator": ("Данные эмулятора", "Emulator data"),
    "hardware": ("Оборудование по записи наблюдателя", "Hardware as reported by observer"),
    "recorded": ("Запись заполнена", "Record complete"),
    "incomplete": ("Данных недостаточно", "Incomplete record"),
    "stop": ("Остановите опыт", "Stop the trial"),
    "foreground": ("Приложение открыто", "Foreground"),
    "screen-off": ("Экран погашен", "Screen off"),
    "saver": ("Экономия энергии", "Power saver"),
    "doze": ("Режим Doze", "Doze"),
    "process-loss": ("Потеря процесса", "Process lost"),
    "permission-denied": ("Отказ в разрешении", "Permission denied"),
    "force-stopped": ("Принудительная остановка", "Force stopped"),
    "shared": ("Общая сеть", "Shared LAN"),
    "phone-hotspot": ("Точка доступа телефона", "Phone hotspot"),
    "peer-hotspot": ("Точка доступа второго устройства", "Peer hotspot"),
    "absent": ("Нет общей сети", "No LAN"),
    "lan": ("Локальная сеть", "LAN"),
    "ble": ("Bluetooth LE", "Bluetooth LE"),
    "direct": ("Wi-Fi Direct", "Wi-Fi Direct"),
    "aware": ("Wi-Fi Aware", "Wi-Fi Aware"),
    "client": ("Клиент", "Client"),
    "central-client": ("Инициатор и клиент GATT", "Central and GATT client"),
    "central-server": ("Инициатор и сервер GATT", "Central and GATT server"),
    "peripheral-server": ("Объявление и сервер GATT", "Advertiser and GATT server"),
    "peripheral-client": ("Объявление и клиент GATT", "Advertiser and GATT client"),
    "group-owner": ("Владелец группы", "Group owner"),
    "group-client": ("Участник группы", "Group client"),
    "publisher": ("Публикация", "Publisher"),
    "subscriber": ("Подписка", "Subscriber"),
    "contact": ("Встреча", "Contact"),
    "connection": ("Соединение", "Connection"),
    "reply": ("Проверенный ответ", "Verified reply"),
    "phone_mw": ("Телефон", "Phone"),
    "peer_mw": ("Второе устройство", "Peer"),
    "bytes_per_second": ("Трафик", "Traffic"),
    "idle-first": ("Сначала простой", "Idle first"),
    "trial-first": ("Сначала обмен", "Trial first"),
    "same-id": ("Проверен прежний ID", "Same ID verified"),
    "not-tried": ("Без проверки", "Not checked"),
    "unavailable": ("Сеть недоступна", "Unavailable"),
    "app": ("Приложение", "App"),
    "interface": ("Интерфейс", "Interface"),
    "unknown": ("Неизвестно", "Unknown"),
    "idle": ("Простой", "Idle"),
    "trial": ("Обмен", "Trial"),
    "added": ("Разница", "Change"),
    "limit": ("Предел", "Limit"),
}
REASONS = {
    "lan-absent": ("Для проверки LAN нужна общая сеть.", "A LAN trial needs a shared network."),
    "windows-hotspot-conflict": (
        "Точка доступа Windows мешает проверке Direct.",
        "A Windows hotspot conflicts with Direct.",
    ),
    "missing-runs": ("Записаны не все замеры.", "Some runs are missing."),
    "manual": ("Остановлено вручную.", "Stopped manually."),
    "interrupted": ("Замер прерван.", "Run interrupted."),
    "setup.changed": ("Условия изменились.", "Conditions changed."),
    "setup.unknown": ("Условия не подтверждены.", "Unverified conditions."),
    "setup.charging": ("Подключена зарядка.", "Device charging."),
    "setup.clock-reset": ("Часы сбросились.", "Clock reset."),
    "setup.interrupted": ("Условия нарушены.", "Conditions interrupted."),
    "idle-unavailable": ("Нет замера простоя.", "No idle interval."),
    "trial-unavailable": ("Нет замера обмена.", "No trial interval."),
    "duration-mismatch": (
        "Разница длительностей выше допуска.",
        "Durations differ beyond tolerance.",
    ),
    "observer-time-unavailable": ("Нет времени наблюдения.", "Observer duration unavailable."),
    "meter-drift": ("Отклонение времени выше допуска.", "Meter times differ beyond tolerance."),
    "meter-time-unavailable": ("Нет длительности замера.", "Meter duration unavailable."),
    "missing-windows": ("Часть окон не наблюдали.", "Some windows were not observed."),
    "short-trial": ("Окна длиннее замера.", "Windows exceed the trial duration."),
    "unverified-silence": ("Нет подтверждения тишины приложения.", "App silence unverified."),
    "no-verified-reply": ("Нет проверенного ответа.", "No verified reply."),
    "reply-without-traffic": ("Есть ответ при нулевом трафике.", "Reply with zero traffic."),
    "order-not-alternated": ("Порядок интервалов не менялся.", "Interval order did not alternate."),
    "unavailable": ("Нет показания.", "Reading unavailable."),
    "missing-level": ("Нет достоверного остатка.", "Battery level unavailable."),
    "counter-direction": ("Счётчик изменился в обратную сторону.", "Counter moved in reverse."),
    "below-resolution": ("Нет различимого изменения.", "No measurable change."),
    "no-budget": ("Предел не задан.", "No limit set."),
    "over-budget": ("Предел превышен до округления.", "Limit exceeded before rounding."),
    "identity-mismatch": ("Устройства не совпали при сверке.", "Identity mismatch."),
    "revoked": ("Доступ отозван.", "Permission revoked."),
    "expired": ("Разрешение истекло.", "Permission expired."),
    "budget": ("Бюджет исчерпан.", "Budget exhausted."),
    "unexpected-traffic": ("Обнаружен неожиданный трафик.", "Unexpected traffic."),
    "different-id": ("ID изменился.", "ID changed."),
    "replayed": ("Действие повторилось.", "Action repeated."),
    "activity-while-blocked": ("Есть активность при запрете.", "Activity while blocked."),
    "after-stop": ("После остановки. Исключено из итогов.", "After stop. Excluded from totals."),
}


def reason_text(code, lang):
    """Use the same explanations for individual records and the multi-file index."""
    index = 0 if lang == "ru" else 1
    if code in REASONS:
        return REASONS[code][index]
    *parts, reason = code.split(".")
    return " · ".join([*(LABELS[k][index] for k in parts), REASONS[reason][index]])


class Report:
    def __init__(self, study, lang):
        self.data = lab.analyze(study)
        self.ru = lang == "ru"
        if lang not in ("ru", "en"):
            raise ValueError("Invalid report language")
        self.lang = lang
        self.ms = self.t("мс", "ms")

    def t(self, ru, en):
        return ru if self.ru else en

    def label(self, name):
        return self.t(*LABELS[name])

    def number(self, value, *, signed=False):
        if value is None:
            return "—"
        if isinstance(value, int):
            text = f"{value:,}".replace(",", "\u2009")
        else:
            text = format(value, ".7g")
        if signed and value > 0:
            text = "+" + text
        return text.replace(".", ",") if self.ru else text

    def reason(self, code):
        return reason_text(code, self.lang)

    def flags(self, codes, *, stop=False):
        if not codes:
            return ""
        title = self.t("Стоп", "Stop") if stop else self.t("Проверьте", "Review")
        items = "".join(f"<li>{self.reason(c)}</li>" for c in codes)
        level = "stop" if stop else "incomplete"
        return f'<div class="flags {level}"><strong>{title}</strong><ul>{items}</ul></div>'

    def overview(self):
        d = self.data
        peer = {
            "android-android": "Android",
            "android-windows": "Windows",
            "android-linux": "Linux",
        }[d["pair"]]
        client = (
            self.t("Клиент JVM", "JVM client") if d["evidence"] == "jvm-loopback" else "Android"
        )
        context = "  ·  ".join(self.label(d[k]) for k in ("link", "role", "state", "lan"))
        message = self.t(
            "Пригодность канала оценивают отдельно.", "Assess link suitability separately."
        )
        if d["status"] == "stop":
            # Keep the first cause visible even if a large report is printed.
            first = next(row for row in d["runs"] if row["stop"])
            message = (
                self.t("Замер", "Run") + f" {first['number']} · " + self.reason(first["stop"][0])
            )
        return f"""
<header>
<div class="line"><div class="brand"><i aria-hidden="true"></i>ACP Gateway</div>
<strong class="source">{self.label(d["evidence"])}</strong></div>
<h1>{client} <span>↔</span> {peer}</h1>
<p>{context}</p>
<div class="banner {d["status"]}"><strong>{self.label(d["status"])}</strong>
<span>{message}</span></div>
{self.flags(d["issues"])}
</header>"""

    def stages(self):
        d = self.data
        total = d["observed"]
        plan = d["plan"]
        percent = self.number(d["reply_percent"])
        if d["reply_percent"] is not None:
            percent += "\u2009%"
        caption = self.t("Доля ответов", "Reply rate")
        if d["state"] in lab.BLOCKED:
            caption = self.t("Ожидается тишина", "Expect silence")
        hint = self.t(
            "Задержка учтена только для достигнутых этапов.",
            "Only reached stages contribute times.",
        )
        rows = []
        columns = (self.t("Окон", "Count"), "p50", "p95")
        heads = "".join(f'<th scope="col">{item}</th>' for item in columns)
        for name, stage in d["stages"].items():
            count = stage["count"]
            track = (
                f'<progress aria-hidden="true" value="{count}" max="{total}"></progress>'
                if total
                else ""
            )
            values = (count, stage["p50_ms"], stage["p95_ms"])
            cells = "".join(
                f'<td><span aria-hidden="true">{label}</span>{self.number(value)}</td>'
                for label, value in zip(columns, values, strict=True)
            )
            rows.append(f'<tr><th scope="row">{self.label(name)}{track}</th>{cells}</tr>')
        return f"""
<section class="totals">
<div class="hero">
<div><h2>{self.t("Окна связи", "Contact windows")}</h2>
<p class="big">{self.number(total)} <small>/ {self.number(d["planned"])}</small></p>
<p>{self.t("Из запланированных", "Observed / planned")}</p></div>
<div><p class="big">{percent}</p><p>{caption}</p></div>
</div>
<div class="fine">{plan["runs"]} &times; {self.number(plan["windows"])}
&times; {self.number(plan["window_ms"])} {self.ms}
<br>{self.t("Исключено после остановки", "Excluded after stop")} ·
{self.number(d["excluded"])}</div>
<div class="stages">
<table><caption>{self.t("Время от начала окна", "Time since window start")} · {self.ms}</caption>
<thead><tr><th scope="col">{self.t("Этап", "Stage")}</th>
{heads}</tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<p class="fine">{hint}</p>
</div>
{self.gaps()}
</section>"""

    def gaps(self):
        lost = self.data["unanswered"]
        if lost is None:
            return ""
        if lost["longest"] is None:
            text = self.t(
                "Для каждого учтённого окна есть ответ", "Every observed window had a reply"
            )
            return f'<p class="complete">{text}</p>'
        span = lost["longest"]
        start, length = span["first"], span["windows"]
        if length == 1:
            interval = self.t("окно", "window") + f" {start}"
        else:
            interval = self.t("окна", "windows") + f" {start}\u2013{start + length - 1}"
        where = self.t("Замер", "Run") + f" {span['run']} · {interval}"
        counts = (
            ("no_contact", self.t("Без встречи", "No contact")),
            ("contact_only", self.t("Только встреча", "Contact only")),
            ("connection_only", self.t("Соединение без ответа", "Connected without reply")),
        )
        breakdown = "".join(
            f"<div><dt>{label}</dt><dd>{self.number(lost[key])}</dd></div>" for key, label in counts
        )
        caption = self.t("Окон подряд без ответа", "Most consecutive unanswered windows")
        return f"""
<div class="gaps">
<h3>{self.t("Окна без ответа", "Unanswered windows")}</h3>
<dl>{breakdown}</dl>
<p>{caption} · <b>{self.number(length)}</b> · {where}</p>
</div>"""

    def rates(self, row):
        plan = self.data["plan"]
        labels = ["idle", "trial", "added", "limit"]
        heads = "".join(f'<th scope="col">{self.label(key)}</th>' for key in labels)
        cells = []
        for metric, rates in row["rates"].items():
            unit = self.t("Б/сек", "B/s") if metric == "bytes_per_second" else self.t("мВт", "mW")
            cells.append(f'<tr><th scope="row">{self.label(metric)} <small>{unit}</small></th>')
            for key in labels:
                value = plan[metric] if key == "limit" else rates[key]
                text = self.number(value, signed=key == "added")
                high = key == "added" and metric + ".over-budget" in row["stop"]
                cells.append(
                    f'<td class="{"exceeded" if high else key}">'
                    f'<span aria-hidden="true">{self.label(key)}</span>{text}</td>'
                )
            cells.append("</tr>")
        return f"""<table>
<caption>{self.t("Расход и предел прироста", "Usage and increase limit")}</caption>
<thead><tr><th scope="col">{self.t("Показатель", "Measure")}</th>{heads}
</tr></thead>
<tbody>{"".join(cells)}</tbody></table>"""

    def run(self, row):
        d = self.data
        units = self.t("Б", "B")
        interim = "excluded" if "after-stop" in row["stop"] else ""
        summary = " · ".join(
            f"{self.label(stage)} {st['count']}" for stage, st in row["stages"].items()
        )
        recovery = row["recovery"]
        recovery_text = (
            self.reason(recovery)
            if recovery in ("different-id", "replayed")
            else self.label(recovery)
        )
        # A lost interval already explains all three missing readings in it.
        hidden = {
            f"{metric}.{phase}.unavailable"
            for phase in ("idle", "trial")
            if phase + "-unavailable" in row["issues"]
            for metric in lab.LIMITS
        }
        issues = [code for code in row["issues"] if code not in hidden]
        details = []
        for phase in ("idle", "trial"):
            duration = self.number(row[phase + "_ms"])
            volume = self.number(row[phase + "_bytes"])
            details.append(
                f"<div><dt>{self.label(phase)}</dt>"
                f"<dd>{duration} {self.ms} · {volume} {units}</dd></div>"
            )
        if "meter_ms" in row:
            order = self.t("простой / обмен", "idle / trial")
            for metric, key in lab.CLOCKS.items():
                timings = [self.number(row["meter_ms"][phase][key]) for phase in ("idle", "trial")]
                details.append(
                    f"<div><dt>{self.label(metric)} · {order}</dt>"
                    f"<dd>{timings[0]} / {timings[1]} {self.ms}</dd></div>"
                )
        return f"""
<article class="{interim}">
<div class="line"><h3>{self.t("Замер", "Run")} {row["number"]:02d}</h3>
<span>{self.label(row["order"])}</span></div>
{self.flags(row["stop"], stop=True)}
<p class="sample">{self.t("Окон", "Windows")} {row["windows"]}/{d["plan"]["windows"]} ·
{summary}</p>
{self.rates(row)}
<dl>{"".join(details)}
<div><dt>{self.t("Возврат в LAN", "LAN recovery")}</dt><dd>{recovery_text}</dd></div></dl>
{self.flags(issues)}
</article>"""

    def meter(self, key):
        reading = self.data["meters"][key]
        if reading == "unknown":
            return self.label(reading)
        kind, unit = reading.split("-")
        source = self.t("остаток", "remaining") if kind == "remaining" else self.t("расход", "used")
        labels = {"nWh": "нВт·ч", "uWh": "мкВт·ч", "mWh": "мВт·ч"}
        return f"{source}, {self.t(labels[unit], unit)}"

    def page(self, css):
        d = self.data
        plan = d["plan"]
        meters = d["meters"]
        runs = "".join(self.run(row) for row in d["runs"])
        readings = " · ".join(f"{self.label(k + '_mw')} {self.meter(k)}" for k in ("phone", "peer"))
        lang = self.lang
        slack = self.number(plan["slack_ms"])
        note = self.t(
            "Прочерк означает отсутствие оценки. Источник данных указал наблюдатель. "
            "Этот отчёт не меняет права доступа и состояние связи.",
            "A dash means no estimate. The observer declares the data source. "
            "This report does not enable links or grant access.",
        )
        return f"""<!doctype html>
<html lang="{lang}">
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{self.label(d["evidence"])} · {self.t("Проверка канала", "Link trial")} · ACP Gateway</title>
<style>{css}</style>
<main>
{self.overview()}
{self.stages()}
<h2>{self.t("Простой и обмен", "Comparison with idle")}</h2>
<p class="fine">{self.t("Допуск по времени", "Time tolerance")} ±{slack} {self.ms} ·
{self.t("Источник трафика", "Traffic source")} · {self.label(meters["traffic"])}</p>
<section class="runs">{runs}</section>
<footer><p>{readings}</p>
<p>{note}</p></footer>
</main></html>
"""


def write(source, path, lang):
    report = Report(source, lang)
    html = report.page(STYLE.read_text(encoding="utf-8"))
    with path.open("x", encoding="utf-8", newline="\n") as out:
        out.write(html)
    return report.data["status"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument(
        "file", type=Path, nargs="?", help="Trial input JSON, not the analysis output"
    )
    modes.add_argument("--example", action="store_true", help="Render the synthetic example")
    parser.add_argument("--out", type=Path, required=True, help="New HTML file (never overwritten)")
    parser.add_argument("--lang", choices=("ru", "en"), default="en")
    args = parser.parse_args()
    try:
        data = lab.example() if args.example else lab.read(args.file)
        status = write(data, args.out, args.lang)
    except lab.InvalidStudy as error:
        parser.error(str(error))
    except FileExistsError:
        parser.error("Choose a new report filename")
    except OSError:
        parser.error("Cannot read the input or create the report")
    print("Report saved.", status)
    return {"recorded": 0, "stop": 3, "incomplete": 4}[status]


if __name__ == "__main__":
    raise SystemExit(main())
