"""Index local radio study files by device pair, link and conditions. No device access."""

import argparse
import hashlib
import json
from pathlib import Path

import plan_radio
import report_radio
import study_radio as lab

# Three pair types, nine role combinations and seven modes fit in a single invocation.
MAX_FILES = 192
PAIRS = {
    "android-android": "Android / Android",
    "android-windows": "Android / Windows",
    "android-linux": "Android / Linux",
}
REQUIRED = ("foreground", "screen-off", "saver", "permission-denied", "force-stopped")
HEADER = ("schema", "evidence", "pair", "link", "role", "lan", "meters", "plan")


def _digest(value):
    # Compare canonical validated content, including provenance. Never print file identifiers.
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).digest()


def _summary(number, report):
    runs = [r for r in report["runs"] if "after-stop" not in r["stop"]]
    reply = report["stages"]["reply"]
    return {
        "file": number,
        **{
            key: report[key]
            for key in (*HEADER, "state", "status", "observed", "planned", "excluded")
        },
        "peer_role": plan_radio.PARTNER[report["role"]],
        "replies": reply["count"] if report["reply_percent"] is not None else None,
        "reply_p95_ms": reply["p95_ms"] if report["reply_percent"] is not None else None,
        "same_id": sum(r["recovery"] == "same-id" for r in runs),
        "stops": sorted({x for r in runs for x in r["stop"]}),
        "issues": sorted(set(report["issues"]).union(*(r["issues"] for r in runs))),
    }


def _group(items):
    complete = [r for r in items if r["status"] == "recorded"]
    return {
        "files": [r["file"] for r in items],
        "missing": [s for s in REQUIRED if not any(r["state"] == s for r in complete)],
        "same_id": [r["file"] for r in complete if r["state"] == "foreground" and r["same_id"]],
        "stopped": [r["file"] for r in items if r["status"] == "stop"],
    }


def _row(pair, link, items):
    # Files lack a common device identity or OS version. List matching settings, never pool trials.
    groups = {}
    for record in items:
        if record["evidence"] == "hardware":
            key = _digest({k: record[k] for k in HEADER})
            groups.setdefault(key, []).append(record)
    return {
        "pair": pair,
        "link": link,
        "files": [r["file"] for r in items],
        "groups": [_group(group) for group in groups.values()],
    }


def collect(studies):
    seen, records, duplicates = {}, [], []
    for number, data in enumerate(studies, 1):
        if number > MAX_FILES:
            raise lab.InvalidStudy("Too many study files")
        try:
            report = lab.analyze(data)
        except lab.InvalidStudy as error:
            raise lab.InvalidStudy(f"Study #{number}. {error}") from error
        key = _digest(data)
        if key in seen:
            duplicates.append({"file": number, "same_as": seen[key]})
        else:
            seen[key] = number
            records.append(_summary(number, report))
    statuses = {r["status"] for r in records}
    status = (
        "stop" if "stop" in statuses else "recorded" if statuses == {"recorded"} else "incomplete"
    )
    return {
        "schema": 1,
        "status": status,
        "required_states": list(REQUIRED),
        "records": records,
        "duplicates": duplicates,
        "rows": [
            _row(pair, link, [r for r in records if r["pair"] == pair and r["link"] == link])
            for pair in PAIRS
            for link in lab.ROLES
        ],
    }


def describe(report, lang):
    def t(ru, en):
        return ru if lang == "ru" else en

    def title(key):
        return t(*report_radio.LABELS[key])

    def numbers(ids):
        return ", ".join(f"#{i}" for i in ids)

    print(t("Наблюдения по каналам", "Observations by link"))
    records = report["records"]
    field = sum(r["evidence"] == "hardware" for r in records)
    print(
        t("Полевых записей", "Field records"),
        field,
        "·",
        t("Другие источники", "Other sources"),
        len(records) - field,
        "·",
        t("Остановлено", "Stopped"),
        sum(r["status"] == "stop" for r in records),
    )
    print(
        t(
            "Номера идут по порядку файлов. Сверьте версии, роли и условия на каждом устройстве.",
            "Numbers follow input order. Check versions, roles and conditions on both devices.",
        )
    )
    print(
        t(
            "Заполнение записей не подтверждает поддержку канала.",
            "Complete records do not establish link support.",
        )
    )
    files = {r["file"]: r for r in report["records"]}
    for item in report["duplicates"]:
        print(t("Одинаковые записи", "Identical records"), numbers([item["same_as"], item["file"]]))
    for row in report["rows"]:
        if row["link"] == "lan":
            print("\n" + PAIRS[row["pair"]])
        link = title(row["link"])
        if not row["files"]:
            print("  " + link + " · " + t("Нет измерений", "No measurements"))
            continue
        print("  " + link)
        for i in row["files"]:
            r = files[i]
            print(f"    #{i} · " + " · ".join(title(r[k]) for k in ("evidence", "status", "state")))
            print("      " + title(r["role"]) + " · " + title(r["lan"]))
            samples = f"{r['observed']}/{r['planned']}"
            counts = t("Окна ", "Windows ") + samples
            if r["replies"] is not None:
                counts += t(" · Ответы ", " · Replies ") + f"{r['replies']}/{r['observed']}"
                if r["reply_p95_ms"] is not None:
                    counts += f" · p95 {r['reply_p95_ms']} " + t("мс", "ms")
            if r["excluded"]:
                counts += t(" · Исключено ", " · Excluded ") + str(r["excluded"])
            print("      " + counts)
            for code in r["stops"]:
                print("      " + t("Стоп", "Stop") + " · " + report_radio.reason_text(code, lang))
            if r["issues"]:
                print("      " + report_radio.reason_text(r["issues"][0], lang))
                if len(r["issues"]) > 1:
                    print("      " + t("Других замечаний", "Other findings"), len(r["issues"]) - 1)
        if not row["groups"]:
            print("    " + t("Нет полевых данных", "No hardware data"))
        for g in row["groups"]:
            print("    " + t("Полевые записи ", "Field records ") + numbers(g["files"]))
            if g["missing"]:
                print(
                    "      "
                    + t("Нет полных записей", "Missing complete records")
                    + " · "
                    + ", ".join(title(s) for s in g["missing"])
                )
            if not g["same_id"]:
                print(
                    "      "
                    + t(
                        "Нет сверки прежнего ID при открытом приложении",
                        "No foreground check of the original ID",
                    )
                )
            else:
                print("      " + title("same-id") + " · " + numbers(g["same_id"]))


def _read(paths):
    for i, path in enumerate(paths, 1):
        try:
            yield lab.read(path)
        except (OSError, ValueError) as error:
            raise lab.InvalidStudy(f"Cannot read study #{i}") from error


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("files", type=Path, nargs="*", help="Original study JSON files, in order")
    parser.add_argument("--example", action="store_true", help="Use a synthetic example")
    parser.add_argument("--lang", choices=("ru", "en"), default="en")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--out", type=Path, help="New static HTML file (never overwritten)")
    args = parser.parse_args()
    if args.example and args.files:
        parser.error("Choose either --example or input files")
    if len(args.files) > MAX_FILES:
        parser.error(f"At most {MAX_FILES} study files")
    try:
        result = collect([lab.example()] if args.example else _read(args.files))
    except lab.InvalidStudy as error:
        parser.error(str(error))
    if args.out:
        import radio_index

        try:
            radio_index.write(result, PAIRS, args.out, args.lang)
        except FileExistsError:
            parser.error("Choose a new output file")
        except OSError:
            parser.error("Cannot write the index")
    elif args.json:
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    else:
        describe(result, args.lang)
    return {"recorded": 0, "stop": 3, "incomplete": 4}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
