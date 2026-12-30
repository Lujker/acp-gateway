"""Read PC energy and whole-interface traffic over one foreground interval.

Only the two PC readings share a clock. Check the phone, power source
and network separately. No app attribution, packet capture or traffic.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import measure_power as power
import measure_traffic as traffic
from inspect_radio import _read_json
from study_radio import MAX_COUNTER

MS = 1_000_000
DAY = 86_400_000


def _windows(index, seconds):
    root = Path(os.environ.get("SYSTEMROOT", ""))
    raw = {}
    if root.is_absolute():
        shell = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
        helper = Path(__file__).resolve().with_name("pc_windows.ps1")
        raw = _read_json(
            [
                str(shell),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(helper),
                "-IfIndex",
                str(index),
                "-Seconds",
                str(seconds),
            ],
            seconds + 8,
        )
    # TimeSpan.Ticks are 100 ns units. Never accept a raw device name, key,
    # PowerShell error string or caller-provided duration in the result.
    ticks = raw.get("ticks")
    stamps = []
    if isinstance(ticks, list) and len(ticks) == 6 and all(type(t) is int for t in ticks):
        stamps = [t * 100 for t in ticks]
    data = raw.get("traffic")
    return (
        stamps,
        (power._windows_point(raw.get("first")), power._windows_point(raw.get("last"))),
        data if isinstance(data, dict) else {},
        None,
        None,
    )


def _read(source, arg):
    try:
        return source(arg), None
    except power.Incomplete as exc:
        return None, str(exc)
    except (OSError, ValueError, AttributeError, OverflowError):
        return None, "reading-unavailable"


def _linux(index, seconds, confirm):
    now = traffic._boot_ns
    stamps = [now()]
    first, p_issue = _read(power._linux_point, confirm)
    stamps.append(now())
    begin, t_issue = _read(traffic._linux_point, index)
    stamps.append(now())
    points = (first[0] if first else None, None)
    data = {}
    take_power = power._problem(points[0]) is None
    if take_power or begin:
        time.sleep(seconds)
        stamps.append(now())
        if take_power:
            last, p_issue = _read(power._linux_point, confirm)
            if last:
                if last[1] != first[1]:
                    p_issue = "battery-changed"
                else:
                    points = (first[0], last[0])
        stamps.append(now())
        if begin:
            end, t_issue = _read(traffic._linux_point, index)
            if end:
                data = {
                    "same": begin[0] == end[0],
                    "loopback": begin[0][2] == 772,
                    "first": begin[1],
                    "last": end[1],
                }
        stamps.append(now())
    return stamps, points, data, p_issue, t_issue


def _times(stamps):
    if (
        len(stamps) != 6
        or not all(type(v) is int and 0 <= v <= MAX_COUNTER for v in stamps)
        or stamps != sorted(stamps)
        or stamps[-1] - stamps[0] > DAY * MS
    ):
        return None, None, None
    before, first_power, first_traffic, after, last_power, last_traffic = stamps

    def up(ns):
        return (ns + MS - 1) // MS

    # Each reading lies somewhere within its bracket. Round both limits
    # outwards so the interval we claim is never wider than the overlap.
    bounds = {
        "start_span_ms": up(first_traffic - before),
        "end_span_ms": up(last_traffic - after),
        "inner_ms": (after - first_traffic) // MS,
        "outer_ms": up(last_traffic - before),
    }
    return bounds, (last_power - first_power) // MS, (last_traffic - first_traffic) // MS


def measure(index, seconds, slack_ms, *, confirm_system_battery=False, confirm_counters=False):
    power._validate(seconds, confirm_system_battery)
    traffic._validate(index, seconds, confirm_counters)
    if type(slack_ms) is not int or not 0 <= slack_ms <= DAY:
        raise ValueError("Choose the tolerance from the study plan in milliseconds")
    try:
        stamps, points, data, p_issue, t_issue = (
            _linux(index, seconds, confirm_system_battery)
            if power.SYSTEM == "linux"
            else _windows(index, seconds)
        )
    except (OSError, ValueError, AttributeError, OverflowError):
        stamps, points, data, p_issue, t_issue = [], (None, None), {}, None, None

    bounds, p_ms, t_ms = _times(stamps)
    battery = power._record(seconds, *points, p_ms, reason=p_issue)
    link = traffic._record(seconds, confirm_counters, {**data, "ms": t_ms}, reason=t_issue)
    reason = None
    if bounds is None:
        reason = "no-timed-pair"
    elif bounds["inner_ms"] < seconds * 1000:
        reason = "short-overlap"
    elif bounds["outer_ms"] > seconds * 1000 + slack_ms:
        reason = "outside-tolerance"
    elif link["loopback"]:
        reason = "loopback"
    elif battery["reason"] or link["reason"]:
        reason = "incomplete"
    return {
        "schema": 1,
        "evidence": "local-pc-interval",
        "requested_s": seconds,
        "slack_ms": slack_ms,
        "bounds": bounds,
        "power": battery,
        "traffic": link,
        "reason": reason,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--index", type=int, required=True, help="Local interface index (IPv4 on Windows)"
    )
    parser.add_argument("--seconds", type=int, required=True, help="Observe for 1 to 3600 seconds")
    parser.add_argument("--slack-ms", type=int, required=True, help="Tolerance from the study plan")
    parser.add_argument(
        "--confirm-system-battery",
        action="store_true",
        help="Linux only. Confirm one battery of unknown scope powers this computer.",
    )
    parser.add_argument(
        "--confirm-counters",
        action="store_true",
        help="Both counters were independently seen to increase on this adapter.",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        record = measure(
            args.index,
            args.seconds,
            args.slack_ms,
            confirm_system_battery=args.confirm_system_battery,
            confirm_counters=args.confirm_counters,
        )
    except ValueError as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        print("Measurement cancelled.", file=sys.stderr)
        return 130
    if args.json:
        print(json.dumps(record, sort_keys=True))
    else:
        battery = record["power"]
        link = record["traffic"]
        print("Whole computer and interface. Check the phone and app separately.")
        if times := record["bounds"]:
            print(
                "Time between reads at least",
                times["inner_ms"],
                "ms | Total at most",
                times["outer_ms"],
                "ms",
            )
        print(battery["meter"], battery["pair"], "ms", battery["ms"], battery["reason"] or "")
        print("Interface bytes", link["bytes"], "ms", link["ms"], link["reason"] or "")
        if record["reason"]:
            print("Do not combine these readings.", record["reason"])
    return 4 if record["reason"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
