"""Static offline view of the validated study index. All links stay on this page."""

from pathlib import Path

import report_radio as page
import study_radio as lab

STYLE = Path(__file__).with_name("radio_index.css")


class Index:
    def __init__(self, report, pairs, lang):
        if lang not in ("ru", "en"):
            raise ValueError("Invalid index language")
        self.lang = lang
        self.report = report
        self.pairs = pairs
        self.files = {r["file"]: r for r in report["records"]}

    def t(self, ru, en):
        return ru if self.lang == "ru" else en

    def label(self, key):
        if key == "server":
            return self.t("Сервер", "Server")
        return self.t(*page.LABELS[key])

    def reason(self, key):
        return page.reason_text(key, self.lang)

    def intro(self):
        t = self.t
        items = list(self.files.values())
        field = sum(r["evidence"] == "hardware" for r in items)
        stopped = [r for r in items if r["status"] == "stop"]
        partial = sum(r["status"] == "incomplete" for r in items)
        counts = (
            (t("Записей", "Records"), len(items)),
            (t("Полевых", "Field records"), field),
            (t("Неполных", "Incomplete"), partial),
            (t("Остановлено", "Stopped"), len(stopped)),
        )
        stats = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in counts)
        note = t(
            "Сверьте модели устройств, версии систем и выданные разрешения.",
            "Check device models, operating system versions and permissions.",
        )
        flag = ""
        if stopped:
            first = stopped[0]
            key = first["file"]
            status = self.label("stop")
            flag = f"""<div class="banner stop"><strong>{status}</strong>
<a href="#file-{key}">#{key} · {self.label(first["evidence"])}</a>
{self.reason(first["stops"][0])}</div>"""
        if not field:
            note = t(
                "Нет полевых записей. Для проверки связи нужны замеры на двух устройствах.",
                "No field records. Check the link on two physical devices.",
            )
        return f"""<header>
<div class="line"><div class="brand"><i aria-hidden="true"></i>ACP Gateway</div>
<strong class="source">{t("Локальная сводка", "Local report")}</strong></div>
<h1>{t("Проверка каналов", "Link trials")}</h1>
<p>{note}</p>{flag}<dl class="stats">{stats}</dl>
</header>"""

    def cell(self, row):
        t = self.t
        ids = row["files"]
        link = self.label(row["link"])
        caption = f'<span aria-hidden="true">{link}</span>'
        if not ids:
            return f"""<td>{caption}<div class="blank"><i aria-hidden="true">—</i>
<b class="sr">{t("Нет записей", "No records")}</b></div></td>"""
        entries = [self.files[i] for i in ids]
        count = sum(r["evidence"] == "hardware" for r in entries)
        stops = sum(r["status"] == "stop" for r in entries)
        partial = sum(r["status"] == "incomplete" for r in entries)
        level = "stop" if stops else "incomplete" if partial else "listed"
        if stops:
            message = t("Остановлено", "Stopped") + f" {stops}"
        elif not count:
            sources = {r["evidence"] for r in entries}
            message = (
                {
                    "emulator": t("Эмулятор", "Emulator"),
                    "synthetic": t("Пример", "Example"),
                    "jvm-loopback": t("Стенд JVM", "JVM test"),
                }[next(iter(sources))]
                if len(sources) == 1
                else t("Без замеров на устройствах", "No field data")
            )
            if not partial:
                level = "simulation"
        else:
            message = t("Полевых", "Field") + f" {count}"
        name = self.pairs[row["pair"]] + " · " + link
        target = row["pair"] + "-" + row["link"]
        return f"""<td>{caption}<a href="#{target}" class="{level}">
<b class="sr">{name} · {t("Записей", "Records")} </b><strong>{len(ids)}</strong>
<small>{message}</small></a></td>"""

    def grid(self):
        t = self.t
        cols = "".join(f'<th scope="col">{self.label(link)}</th>' for link in lab.ROLES)
        rows = []
        for pair, title in self.pairs.items():
            cells = "".join(self.cell(r) for r in self.report["rows"] if r["pair"] == pair)
            rows.append(f'<tr><th scope="row">{title}</th>{cells}</tr>')
        hint = t(
            "Выберите число, чтобы открыть записи. Прочерк означает, что записей нет.",
            "Choose a count to see the records. A dash means no records.",
        )
        if not self.files:
            hint = t(
                "Передайте файлы записей при создании сводки.",
                "Supply study files when generating the index.",
            )
        return f"""<div class="grid" id="grid" tabindex="-1">
<table><caption>{t("Пары устройств и каналы", "Device pairs and links")}</caption>
<thead><tr><th scope="col">{t("Пара", "Pair")}</th>{cols}</tr></thead>
<tbody>{"".join(rows)}</tbody></table><p class="fine">{hint}</p></div>"""

    @staticmethod
    def references(ids):
        return " ".join(f'<a href="#file-{i}">#{i}</a>' for i in ids)

    def field(self, g):
        t = self.t
        first = self.files[g["files"][0]]
        conditions = self.label(first["role"]) + " · " + self.label(first["lan"])
        missing = ", ".join(self.label(s) for s in g["missing"])
        note = (
            t("Нет полных записей", "Missing complete records") + " · " + missing
            if missing
            else t("Заполнены все пять режимов.", "All five modes have records.")
        )
        checked = t(
            "Нет сверки прежнего ID при открытом приложении.",
            "No foreground check of the original ID.",
        )
        if g["same_id"]:
            checked = self.label("same-id") + " · " + self.references(g["same_id"])
        return f"""<div class="field">
<strong>{t("Полевые записи", "Field records")}</strong> {self.references(g["files"])}
<p>{conditions}</p><p>{note}</p><p>{checked}</p>
</div>"""

    def details(self, r):
        t = self.t
        title = self.label
        key = r["file"]
        stops = "".join(f"<li>{self.reason(c)}</li>" for c in r["stops"])
        alerts = f'<ul class="flags stop">{stops}</ul>' if stops else ""
        if r["issues"]:
            alerts += (
                '<ul class="flags incomplete">'
                + "".join(f"<li>{self.reason(code)}</li>" for code in r["issues"])
                + "</ul>"
            )
        if r["excluded"]:
            skipped = t("Исключено окон после остановки", "Windows after stop excluded")
            alerts += f'<p class="outside">{skipped} · {r["excluded"]}</p>'
        reply = r["replies"]
        p95 = r["reply_p95_ms"]
        count = "—" if reply is None else f"{reply}/{r['observed']}"
        tail = "—" if p95 is None else f"{p95} {t('мс', 'ms')}"
        if r["state"] in lab.BLOCKED:
            answers = (
                f"<div><dt>{t('Ожидание', 'Expected')}</dt><dd>{t('Тишина', 'Silence')}</dd></div>"
            )
        else:
            answers = f"""<div><dt>{t("Ответы", "Replies")}</dt><dd>{count}</dd></div>
<div><dt>{t("Ответ p95", "Reply p95")}</dt><dd>{tail}</dd></div>"""
        return f"""<article id="file-{key}" tabindex="-1">
<div class="line"><h3>#{key} · {title(r["state"])}</h3>
<b class="state {r["status"]}">{title(r["status"])}</b></div>
<p class="sample">{title(r["evidence"])} · {title(r["lan"])}</p>
<p>{title(r["role"])} ↔ {title(r["peer_role"])}</p>
<dl class="samples"><div><dt>{t("Окна", "Windows")}</dt>
<dd>{r["observed"]}/{r["planned"]}</dd></div>{answers}</dl>
{alerts}</article>"""

    def section(self, row):
        if not row["files"]:
            return ""
        key = row["pair"] + "-" + row["link"]
        evidence = "".join(self.field(g) for g in row["groups"])
        cards = "".join(self.details(self.files[i]) for i in row["files"])
        return f"""<section>
<div class="line"><h2 id="{key}" tabindex="-1">
{self.pairs[row["pair"]]} · {self.label(row["link"])}</h2>
<a href="#grid">{self.t("Вернуться к таблице", "Back to table")}</a></div>
{evidence}<div class="runs">{cards}</div></section>"""

    def html(self):
        css = page.STYLE.read_text(encoding="utf-8") + "\n" + STYLE.read_text(encoding="utf-8")
        t = self.t
        note = t(
            "Номера соответствуют порядку файлов. p95 — 95-й процентиль времени полученных "
            "ответов. Источник указывает наблюдатель. Сверьте "
            "версии и устройства по журналу. Сводка не выбирает маршрут и не даёт прав.",
            "Numbers follow input order. Reply p95 is the 95th percentile of observed reply times. "
            "The observer declares the source. Check devices and "
            "versions in your log. This index neither selects a route nor grants access.",
        )
        duplicate = ""
        if self.report["duplicates"]:
            pairs = ", ".join(f"#{r['file']} = #{r['same_as']}" for r in self.report["duplicates"])
            repeated = t("Одинаковые записи учтены один раз", "Identical records count once")
            duplicate = f'<p class="repeat">{repeated} · {pairs}</p>'
        return f"""<!doctype html>
<html lang="{self.lang}">
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{t("Проверка каналов", "Link trials")} · ACP Gateway</title>
<style>{css}</style>
<main>{self.intro()}{self.grid()}{duplicate}
{"".join(self.section(r) for r in self.report["rows"])}
<footer><p>{note}</p></footer></main></html>
"""


def write(report, pairs, path, lang):
    html = Index(report, pairs, lang).html()
    with path.open("x", encoding="utf-8", newline="\n") as out:
        out.write(html)
