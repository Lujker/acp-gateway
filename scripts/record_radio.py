"""Build a self-contained field form. Edit locally and export a radio trial as JSON."""

import argparse
import copy
import json
from pathlib import Path

import report_radio
import study_radio as lab

HERE = Path(__file__).resolve().parent


def _initial(data):
    if data is None:
        blank = lab.template()
        blank.update(schema=2, link="lan", role="client")
        return blank
    lab.analyze(data)
    study = copy.deepcopy(data)
    if study["schema"] == 1:
        for run in study["runs"]:
            for name in ("idle", "trial"):
                block = run[name]
                if block is not None:
                    block["meter_ms"] = dict.fromkeys(lab.CLOCKS.values(), block["ms"])
        study["schema"] = 2
    return study


def _exact(value):
    # JavaScript numbers cannot represent all accepted 63-bit counter values.
    if type(value) is int and value > 2**53 - 1:
        return str(value)
    if isinstance(value, dict):
        return {key: _exact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_exact(item) for item in value]
    return value


def render(data=None, *, lang="en"):
    if lang not in ("en", "ru"):
        raise ValueError("Invalid form language")
    study = _initial(data)
    ru = lang == "ru"
    phrases = {key: pair[0 if ru else 1] for key, pair in report_radio.LABELS.items()}
    reasons = {
        key: pair[0 if ru else 1].removesuffix(".") for key, pair in report_radio.REASONS.items()
    }
    # LAN recovery and a missing meter value both use "unavailable".
    for key in (*sorted(lab.STOP), "different-id", "replayed", "interrupted"):
        phrases[key] = reasons[key]
    config = {
        "study": _exact(study),
        "imported": data is not None,
        "labels": phrases,
        "reasons": reasons,
        "maxWindows": lab.MAX_WINDOWS,
        "maxCount": str(lab.MAX_COUNTER),
        "clocks": lab.CLOCKS,
        "energy": lab.ENERGY,
        "roles": {link: sorted(roles) for link, roles in lab.ROLES.items()},
        "meters": sorted(lab.METERS),
        "blocked": sorted(lab.BLOCKED),
        "stop": sorted(lab.STOP),
    }
    source = json.dumps(config, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    source = source.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    style = report_radio.STYLE.read_text(encoding="utf-8")
    fields = (HERE / "radio_form.css").read_text(encoding="utf-8")
    code = "\n".join(
        (HERE / name).read_text(encoding="utf-8")
        for name in ("radio_pc.js", "radio_android.js", "radio_form.js")
    )
    title = "Журнал наблюдений" if ru else "Field notebook"
    note = "Для ввода нужен JavaScript." if ru else "Please enable JavaScript to enter readings."
    return f"""<!doctype html>
<html lang="{lang}">
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';
style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · ACP Gateway</title>
<style>{style}
{fields}</style>
<main><noscript>{note}</noscript><div id="book"></div></main>
<script type="application/json" id="settings">{source}</script>
<script>{code}</script>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--example", action="store_true", help="Edit an explicitly synthetic example"
    )
    source.add_argument("--resume", type=Path, help="Use a saved study input, schema 1 or 2")
    parser.add_argument("--out", type=Path, required=True, help="New local HTML file")
    parser.add_argument("--lang", choices=("en", "ru"), default="en")
    args = parser.parse_args()
    try:
        study = lab.separate_clocks() if args.example else None
        if args.resume is not None:
            study = lab.read(args.resume)
        body = render(study, lang=args.lang)
        with args.out.open("x", encoding="utf-8", newline="\n") as f:
            f.write(body)
    except lab.InvalidStudy as error:
        parser.error(str(error))
    except FileExistsError:
        parser.error("Choose a new form filename")
    except OSError:
        parser.error("Cannot read the input or create the form")
    print("Local form saved. Export a JSON file in the browser to keep your observations.")


if __name__ == "__main__":
    main()
