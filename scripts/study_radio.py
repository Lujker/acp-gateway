"""Evaluate a recorded local radio trial. Reads one bounded JSON file, never a device."""

import argparse
import json
from fractions import Fraction
from pathlib import Path

MAX_FILE = 1_048_576
MAX_WINDOWS = 4096
MAX_COUNTER = (1 << 63) - 1
BLOCKED = {"permission-denied", "force-stopped"}
ROLES = {
    "lan": {"client"},
    "ble": {"central-client", "peripheral-server", "central-server", "peripheral-client"},
    "direct": {"group-owner", "group-client"},
    "aware": {"publisher", "subscriber"},
}
ENERGY = {"nWh": 1, "uWh": 1000, "mWh": 1_000_000}
METERS = {f"{kind}-{unit}" for kind in ("remaining", "used") for unit in ENERGY}
CLOCKS = {"phone_mw": "phone", "peer_mw": "peer", "bytes_per_second": "traffic"}
LIMITS = tuple(CLOCKS)
STOP = {"identity-mismatch", "revoked", "expired", "budget", "unexpected-traffic"}


class InvalidStudy(ValueError):
    """Report only fixed field labels, never a submitted value or arbitrary key."""


def _check(condition, field):
    if not condition:
        raise InvalidStudy(f"Invalid or missing {field}")


def _fields(data, names, context):
    _check(isinstance(data, dict) and set(data) == set(names.split()), context)


def _number(value, low, high, field):
    _check(type(value) is int and low <= value <= high, field)
    return value


def _choice(value, choices, field):
    _check(isinstance(value, str) and value in choices, field)
    return value


def _object(pairs):
    result = {}
    for key, value in pairs:
        _check(key not in result, "duplicate key")
        result[key] = value
    return result


def read(path):
    if not path.is_file():
        raise InvalidStudy("Expected a regular study file")
    with path.open("rb") as src:
        body = src.read(MAX_FILE + 1)
    _check(len(body) <= MAX_FILE, "file size")
    try:
        return json.loads(body.decode("utf-8-sig"), object_pairs_hook=_object)
    except (ValueError, RecursionError) as error:
        raise InvalidStudy("Expected unambiguous UTF-8 JSON") from error


def _header(data):
    _fields(data, "schema evidence pair link role state lan meters plan runs", "study header")
    _number(data["schema"], 1, 2, "schema")
    _choice(data["evidence"], {"synthetic", "emulator", "hardware", "jvm-loopback"}, "evidence")
    _choice(data["pair"], {"android-android", "android-windows", "android-linux"}, "pair")
    link = _choice(data["link"], ROLES, "link")
    _choice(data["role"], ROLES[link], "phone role")
    _choice(
        data["state"],
        BLOCKED | {"foreground", "screen-off", "saver", "doze", "process-loss"},
        "state",
    )
    _choice(data["lan"], {"shared", "phone-hotspot", "peer-hotspot", "absent"}, "LAN conditions")
    meters = data["meters"]
    _fields(meters, "phone peer traffic", "measurement sources")
    for end in ("phone", "peer"):
        _choice(meters[end], METERS | {"unknown"}, end)
    _choice(meters["traffic"], {"app", "interface", "unknown"}, "traffic source")
    if data["evidence"] == "jvm-loopback":
        _check(
            data["schema"] == 2
            and link == "lan"
            and data["pair"] != "android-android"
            and data["lan"] == "shared"
            and data["state"] == "foreground"
            and meters == {"phone": "unknown", "peer": "unknown", "traffic": "app"},
            "JVM loopback conditions",
        )
    plan = data["plan"]
    _fields(plan, "runs windows window_ms slack_ms phone_mw peer_mw bytes_per_second", "plan")
    _number(plan["runs"], 1, 128, "planned runs")
    _number(plan["windows"], 1, MAX_WINDOWS, "planned windows per run")
    _number(plan["window_ms"], 1, 86_400_000, "window duration")
    _number(plan["slack_ms"], 0, 86_400_000, "duration tolerance")
    _check(plan["windows"] * plan["window_ms"] <= 86_400_000, "trial length")
    _check(plan["runs"] * plan["windows"] <= MAX_WINDOWS, "total window count")
    for limit in LIMITS:
        if plan[limit] is not None:
            _number(plan[limit], 0, MAX_COUNTER, limit)
    _check(isinstance(data["runs"], list) and len(data["runs"]) <= plan["runs"], "runs")


def _block(block, meters, schema):
    if block is None:
        empty = dict.fromkeys(("ms", "phone", "peer", "bytes"))
        return {**empty, "meter_ms": dict.fromkeys(CLOCKS.values())}
    names = "ms phone peer bytes" + (" meter_ms" if schema == 2 else "")
    _fields(block, names, "observation")
    if schema == 1 or block["ms"] is not None:
        _number(block["ms"], 1, 86_400_000, "elapsed milliseconds")
    if schema == 2:
        clocks = block["meter_ms"]
        _fields(clocks, "phone peer traffic", "meter durations")
        for value in clocks.values():
            if value is not None:
                _number(value, 1, 86_400_000, "meter duration")
    else:
        clocks = dict.fromkeys(CLOCKS.values(), block["ms"])
    for end in ("phone", "peer"):
        points = block[end]
        if points is None:
            continue
        _check(meters[end] != "unknown" and isinstance(points, list) and len(points) == 2, end)
        for value in points:
            _number(value, 0, MAX_COUNTER, "energy counter")
    if block["bytes"] is not None:
        _check(meters["traffic"] != "unknown", "traffic source")
        _number(block["bytes"], 0, MAX_COUNTER, "byte count")
    return {**block, "meter_ms": dict(clocks)}


def _rate(block, meters, metric):
    key = CLOCKS[metric]
    sample = block["bytes" if key == "traffic" else key]
    if sample is None:
        return None, "unavailable"
    elapsed = block["meter_ms"][key]
    if elapsed is None:
        return None, "meter-time-unavailable"
    if key == "traffic":
        return Fraction(sample * 1000, elapsed), None
    start, end = sample
    kind, unit = meters[key].split("-")
    if kind == "remaining" and min(sample) == 0:
        return None, "missing-level"
    delta = (start - end) if kind == "remaining" else (end - start)
    if delta < 0:
        return None, "counter-direction"
    if not delta:
        return None, "below-resolution"
    # nWh / ms multiplied by 3.6 gives mW. Compare fractions before rounding.
    return Fraction(delta * ENERGY[unit] * 18, elapsed * 5), None


def _numeric(value):
    return float(value) if value is not None else None


def _measurement(metric, idle, trial, matched, data, issues, stops):
    before, a = _rate(idle, data["meters"], metric)
    during, b = _rate(trial, data["meters"], metric)
    for reason, phase in ((a, "idle"), (b, "trial")):
        if reason:
            issues.append(f"{metric}.{phase}.{reason}")
    if data["schema"] == 2:
        key = CLOCKS[metric]
        slack = data["plan"]["slack_ms"]
        for phase, block in (("idle", idle), ("trial", trial)):
            duration = block["meter_ms"][key]
            if (
                block["ms"] is not None
                and duration is not None
                and abs(duration - block["ms"]) > slack
            ):
                issues.append(f"{metric}.{phase}.meter-drift")
                matched = False
        t1, t2 = idle["meter_ms"][key], trial["meter_ms"][key]
        if matched and t1 is not None and t2 is not None and abs(t2 - t1) > slack:
            issues.append(f"{metric}.meter-drift")
            matched = False
    delta = None
    ceiling = data["plan"][metric]
    if ceiling is None:
        issues.append(f"{metric}.no-budget")
    if matched and before is not None and during is not None:
        delta = during - before
        if ceiling is not None and delta > ceiling:
            stops.append(f"{metric}.over-budget")
    return {"idle": _numeric(before), "trial": _numeric(during), "added": _numeric(delta)}


def _events(rows, plan):
    _check(isinstance(rows, list) and len(rows) <= plan["windows"], "event count")
    for event in rows:
        _check(isinstance(event, list) and len(event) <= 3, "observation sequence")
        previous = 0
        for elapsed in event:
            previous = _number(elapsed, previous, plan["window_ms"] - 1, "elapsed time in window")
    return rows


def _quantiles(events, index):
    times = sorted(row[index] for row in events if len(row) > index)
    n = len(times)

    def percentile(q):
        return times[(n * q + 99) // 100 - 1] if n else None

    return {"count": n, "p50_ms": percentile(50), "p95_ms": percentile(95)}


def _stages(events):
    return {
        stage: _quantiles(events, index)
        for index, stage in enumerate(("contact", "connection", "reply"))
    }


def _run(data, row, number):
    _fields(row, "number order setup idle trial events reason recovery", "run")
    _number(row["number"], number, number, "run number")
    _choice(row["order"], {"idle-first", "trial-first"}, "order")
    _choice(
        row["setup"],
        {"matched", "changed", "unknown", "charging", "clock-reset", "interrupted"},
        "setup",
    )
    _choice(row["reason"], STOP | {"none", "interrupted", "manual"}, "stop reason")
    _choice(
        row["recovery"],
        {"same-id", "not-tried", "unavailable", "different-id", "replayed"},
        "LAN recovery",
    )
    plan = data["plan"]
    meters = data["meters"]
    idle = _block(row["idle"], meters, data["schema"])
    trial = _block(row["trial"], meters, data["schema"])
    events = _events(row["events"], plan)
    issues, stops = [], []
    if row["reason"] in STOP:
        stops.append(row["reason"])
    elif row["reason"] != "none":
        issues.append(row["reason"])
    if row["recovery"] in {"different-id", "replayed"}:
        stops.append(row["recovery"])
    if row["setup"] != "matched":
        issues.append("setup." + row["setup"])
    for name, block in (("idle", idle), ("trial", trial)):
        if row[name] is None:
            issues.append(name + "-unavailable")
        elif block["ms"] is None:
            issues.append(name + ".observer-time-unavailable")
    comparable = idle["ms"] is not None and trial["ms"] is not None
    if comparable and abs(idle["ms"] - trial["ms"]) > plan["slack_ms"]:
        issues.append("duration-mismatch")
        comparable = False
    if len(events) < plan["windows"]:
        issues.append("missing-windows")
    if trial["ms"] is not None and len(events) * plan["window_ms"] > trial["ms"]:
        issues.append("short-trial")
    matched = row["setup"] == "matched" and comparable
    if data["state"] in BLOCKED:
        if meters["traffic"] != "app" or any(
            block["bytes"] is None
            or block["ms"] is None
            or block["meter_ms"]["traffic"] is None
            or block["meter_ms"]["traffic"] < block["ms"]
            for block in (idle, trial)
        ):
            issues.append("unverified-silence")
        if (
            any(events)
            or row["recovery"] == "same-id"
            or (meters["traffic"] == "app" and (idle["bytes"] or trial["bytes"]))
        ):
            stops.append("activity-while-blocked")
    elif not any(len(e) == 3 for e in events):
        issues.append("no-verified-reply")
    elif trial["bytes"] == 0:
        issues.append("reply-without-traffic")
    values = {
        metric: _measurement(metric, idle, trial, matched, data, issues, stops) for metric in LIMITS
    }
    result = {
        "number": number,
        "order": row["order"],
        "windows": len(events),
        "recovery": row["recovery"],
        "stages": _stages(events),
        "idle_bytes": idle["bytes"],
        "trial_bytes": trial["bytes"],
        "idle_ms": idle["ms"],
        "trial_ms": trial["ms"],
        "rates": values,
        "issues": issues,
        "stop": stops,
    }
    if data["schema"] == 2:
        result["meter_ms"] = {"idle": idle["meter_ms"], "trial": trial["meter_ms"]}
    return result


def _unanswered(rows):
    """Stop counting at a verified reply or run boundary. Never impute missing windows."""
    losses = [0, 0, 0]
    longest = None
    for row in rows:
        length = 0
        for number, event in enumerate(row["events"], 1):
            if len(event) == 3:
                length = 0
                continue
            losses[len(event)] += 1
            length += 1
            if longest is None or length > longest["windows"]:
                longest = {
                    "run": row["number"],
                    "first": number - length + 1,
                    "windows": length,
                }
    return {
        "no_contact": losses[0],
        "contact_only": losses[1],
        "connection_only": losses[2],
        "longest": longest,
    }


def analyze(data):
    _header(data)
    runs = []
    included = []
    issues = []
    excluded = 0
    if data["link"] == "lan" and data["lan"] == "absent":
        issues.append("lan-absent")
    if (
        data["link"] == "direct"
        and data["pair"] == "android-windows"
        and data["lan"] == "peer-hotspot"
    ):
        issues.append("windows-hotspot-conflict")
    plan = data["plan"]
    for number, row in enumerate(data["runs"], 1):
        run = _run(data, row, number)
        if runs and runs[-1]["stop"]:
            run["stop"].append("after-stop")
            excluded += len(row["events"])
        else:
            included.append(row)
        if runs and run["order"] == runs[-1]["order"]:
            run["issues"].append("order-not-alternated")
        runs.append(run)
    if len(runs) != plan["runs"]:
        issues.append("missing-runs")
    if any(run["stop"] for run in runs):
        status = "stop"
    elif issues or any(run["issues"] for run in runs):
        status = "incomplete"
    else:
        status = "recorded"
    events = [event for row in included for event in row["events"]]
    counts = _stages(events)
    observed = bool(events) and data["state"] not in BLOCKED
    return {
        **{key: value for key, value in data.items() if key != "runs"},
        "status": status,
        "issues": issues,
        "planned": plan["runs"] * plan["windows"],
        "observed": len(events),
        "excluded": excluded,
        "stages": counts,
        "reply_percent": round(100 * counts["reply"]["count"] / len(events), 2)
        if observed
        else None,
        "unanswered": _unanswered(included) if observed else None,
        "runs": runs,
    }


def example():
    """A synthetic 5-minute run with four 7-second contact windows, plus a reversed run."""
    return {
        "schema": 1,
        "evidence": "synthetic",
        "pair": "android-windows",
        "link": "ble",
        "role": "peripheral-server",
        "state": "foreground",
        "lan": "shared",
        "meters": {"phone": "remaining-nWh", "peer": "used-mWh", "traffic": "app"},
        "plan": {
            "runs": 2,
            "windows": 4,
            "window_ms": 7000,
            "slack_ms": 500,
            "phone_mw": 200,
            "peer_mw": 300,
            "bytes_per_second": 100,
        },
        "runs": [
            {
                "number": 1,
                "order": "idle-first",
                "setup": "matched",
                "idle": {
                    "ms": 300000,
                    "phone": [20_100_000_000, 20_050_000_000],
                    "peer": [100, 1600],
                    "bytes": 0,
                },
                "trial": {
                    "ms": 300000,
                    "phone": [20_000_000_000, 19_940_000_000],
                    "peer": [1600, 3120],
                    "bytes": 6000,
                },
                "events": [[120, 340, 500], [], [110, 170, 290], [200, 250]],
                "reason": "none",
                "recovery": "same-id",
            },
            {
                "number": 2,
                "order": "trial-first",
                "setup": "matched",
                "trial": {
                    "ms": 300000,
                    "phone": [19_900_000_000, 19_840_000_000],
                    "peer": [3120, 4640],
                    "bytes": 9000,
                },
                "idle": {
                    "ms": 300000,
                    "phone": [19_840_000_000, 19_790_000_000],
                    "peer": [4640, 6140],
                    "bytes": 0,
                },
                "events": [[110, 430, 480], [70], [470, 1200, 1540], [200, 260, 300]],
                "reason": "none",
                "recovery": "not-tried",
            },
        ],
    }


def template():
    values = example()
    for label in LIMITS:
        values["plan"][label] = None
    values["meters"] = dict.fromkeys(values["meters"], "unknown")
    values["runs"] = []
    return values


def separate_clocks():
    values = example()
    values["schema"] = 2
    for run in values["runs"]:
        for name in ("idle", "trial"):
            run[name]["meter_ms"] = dict.fromkeys(CLOCKS.values(), run[name]["ms"])
    values["runs"][0]["trial"]["meter_ms"].update(phone=300_018, peer=299_997, traffic=300_055)
    return values


def summary(report):
    print(
        report["evidence"].upper(), report["pair"], report["link"], report["role"], report["state"]
    )
    print("Record status", report["status"], " / No device or route approved")
    print(
        "Contact windows observed",
        report["observed"],
        "of",
        report["planned"],
        " / Excluded after a stop",
        report["excluded"],
    )
    for stage, values in report["stages"].items():
        print(
            stage,
            values["count"],
            "p50 / p95 (ms)",
            _display(values["p50_ms"]),
            "/",
            _display(values["p95_ms"]),
        )
    print("Verified replies (%)", _display(report["reply_percent"]))
    if gaps := report["unanswered"]:
        print(
            "Unanswered windows / No contact",
            gaps["no_contact"],
            "/ Contact only",
            gaps["contact_only"],
            "/ Connected without reply",
            gaps["connection_only"],
        )
        if span := gaps["longest"]:
            first, count = span["first"], span["windows"]
            position = f"windows {first}-{first + count - 1}" if count > 1 else f"window {first}"
            print(f"Longest gap ({count}) / Run {span['run']}, {position}")
        else:
            print("Every observed window had a reply")
    for code in report["issues"]:
        print("Review", code)
    for row in report["runs"]:
        print("Run", row["number"], row["order"], "recovery", row["recovery"])
        print(
            "  Idle / trial (ms)",
            _display(row["idle_ms"]),
            "/",
            _display(row["trial_ms"]),
            "bytes",
            _display(row["idle_bytes"]),
            "/",
            _display(row["trial_bytes"]),
        )
        if "meter_ms" in row:
            for phase, clocks in row["meter_ms"].items():
                print(" ", phase, "(ms)", *(f"{key}={_display(ms)}" for key, ms in clocks.items()))
        for name, values in row["rates"].items():
            print(
                " ",
                name,
                "idle",
                _display(values["idle"]),
                "trial",
                _display(values["trial"]),
                "added",
                _display(values["added"]),
            )
        for code in row["issues"]:
            print("  Review", code)
        for code in row["stop"]:
            print("  Stop", code)


def _display(value):
    if value is None:
        return "unknown"
    return str(value) if type(value) is int else format(value, ".8g")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("file", type=Path, nargs="?", help="Recorded trial JSON")
    modes.add_argument("--example", action="store_true", help="Print a synthetic input file")
    modes.add_argument("--template", action="store_true", help="Print an empty study header")
    parser.add_argument("--json", action="store_true", help="Emit the analysis as JSON")
    parser.add_argument(
        "--separate-clocks",
        action="store_true",
        help="Print a schema 2 example or template with independent meter timings",
    )
    args = parser.parse_args()
    if args.example or args.template:
        sample = example() if args.example else template()
        if args.separate_clocks:
            if args.example:
                sample = separate_clocks()
            else:
                sample["schema"] = 2
        print(json.dumps(sample, indent=2))
        return 0
    if args.separate_clocks:
        parser.error("--separate-clocks requires --example or --template")
    try:
        report = analyze(read(args.file))
    except InvalidStudy as error:
        parser.error(str(error))
    except OSError:
        parser.error("Cannot read the study file")
    if args.json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        summary(report)
    return {"recorded": 0, "stop": 3, "incomplete": 4}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
