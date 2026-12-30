"""Read local battery energy once or at both ends of a foreground interval.

Only for the radio lab. No profiles, background worker, radio traffic or
changes to power settings. Check for changes between readings separately.
"""

import argparse
import json
import os
import sys
import time
from itertools import islice
from pathlib import Path

from inspect_radio import _read_json

SYSTEM = sys.platform
ROOT = Path("/sys/class/power_supply")
MAX_SUPPLIES = 64
MAX_LEVEL = (1 << 31) - 1
SOURCES = {"linux": ("sysfs", "remaining-uWh"), "win32": ("winrt-aggregate", "remaining-mWh")}
STATUS = {
    "Discharging": "discharging",
    "Charging": "charging",
    "Full": "full",
    "Idle": "idle",
    "Not charging": "idle",
    "NotPresent": "absent",
}


def _positive(value, ceiling=MAX_LEVEL):
    return value if type(value) is int and 0 < value <= ceiling else None


def _lookup(data, key, values):
    value = data.get(key)
    return values.get(value) if type(value) is str else None


def _windows_point(raw):
    if not isinstance(raw, dict):
        return None
    return {
        "state": _lookup(raw, "state", STATUS),
        "scope": "aggregate",
        "external": _lookup(
            raw, "external", {"NotPresent": False, "Inadequate": True, "Adequate": True}
        ),
        "saver": _lookup(raw, "saver", {"Disabled": "disabled", "Off": "off", "On": "on"}),
        "remaining": _positive(raw.get("remaining")),
    }


def _windows(seconds):
    directory = Path(os.environ.get("SYSTEMROOT", ""))
    data = {}
    if directory.is_absolute():
        binary = directory / "System32/WindowsPowerShell/v1.0/powershell.exe"
        helper = Path(__file__).resolve().with_name("power_windows.ps1")
        data = _read_json(
            [
                str(binary),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(helper),
                "-Seconds",
                str(seconds),
            ],
            seconds + 8,
        )
    return (_windows_point(data.get("first")), _windows_point(data.get("last")), data.get("ms"))


class Incomplete(Exception):
    """Fixed codes only. No path, battery name, exception or firmware data."""


def _attribute(folder, name, *, optional=False):
    try:
        with (folder / name).open("rb") as f:
            field = f.read(48)
        if len(field) == 48:
            raise Incomplete("invalid-property")
        return field.decode("ascii").strip()
    except FileNotFoundError:
        if optional:
            return None
        raise Incomplete("missing-property") from None
    except (OSError, UnicodeError):
        raise Incomplete("unreadable-property") from None


def _linux_point(confirm):
    with os.scandir(ROOT) as scan:
        sources = list(islice(scan, MAX_SUPPLIES + 1))
    if len(sources) > MAX_SUPPLIES:
        raise Incomplete("supply-limit")
    batteries = []
    external = []
    for src in sources:
        folder = Path(src.path)
        scope = _attribute(folder, "scope", optional=True)
        if scope == "Device":
            continue
        if _attribute(folder, "type") == "Battery":
            if _attribute(folder, "present", optional=True) == "0":
                continue
            batteries.append((folder, scope))
        else:
            external.append(_attribute(folder, "online", optional=True))
    if not batteries:
        raise Incomplete("no-visible-battery")
    if len(batteries) != 1:
        raise Incomplete("multiple-batteries")
    folder, scope = batteries[0]
    if scope != "System" and not (scope in (None, "Unknown") and confirm):
        raise Incomplete("unconfirmed-system-battery")
    before = folder.stat()
    if _attribute(folder, "present") != "1":
        raise Incomplete("unknown-presence")
    state = STATUS.get(_attribute(folder, "status"))
    level = _attribute(folder, "energy_now", optional=True)
    after = folder.stat()
    if not os.path.samestat(before, after):
        raise Incomplete("battery-changed")
    plugged = None
    if "1" in external or "2" in external:
        plugged = True
    elif external and all(x == "0" for x in external):
        plugged = False
    return {
        "state": state,
        "scope": "system" if scope == "System" else "operator-confirmed",
        "external": plugged,
        "saver": None,
        "remaining": _positive(int(level)) if level and level.isdecimal() else None,
    }, (before.st_dev, before.st_ino, scope)


def _problem(point):
    if point is None:
        return "missing-reading"
    if point["state"] == "absent":
        return "no-visible-battery"
    if point["external"] is not False:
        return "external-power" if point["external"] else "unknown-power-source"
    if point["state"] != "discharging":
        return "discharge-unconfirmed"
    if SYSTEM == "win32" and point["saver"] is None:
        return "unknown-saver"
    if point["remaining"] is None:
        return "energy-unavailable"
    return None


def _linux(seconds, confirm):
    first, battery = _linux_point(confirm)
    if not seconds or _problem(first):
        return first, None, None
    start = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    time.sleep(seconds)
    last, other = _linux_point(confirm)
    elapsed = time.clock_gettime_ns(time.CLOCK_BOOTTIME) - start
    if other != battery:
        raise Incomplete("battery-changed")
    return first, last, elapsed // 1_000_000


def _validate(seconds, confirm):
    if SYSTEM not in SOURCES:
        raise ValueError("Unsupported operating system")
    if type(confirm) is not bool or (confirm and SYSTEM != "linux"):
        raise ValueError("Invalid confirmation")
    if type(seconds) is not int or not 0 <= seconds <= 3600:
        raise ValueError("Invalid duration")


def measure(seconds=0, confirm=False):
    _validate(seconds, confirm)
    try:
        readings = _linux(seconds, confirm) if SYSTEM == "linux" else _windows(seconds)
    except Incomplete as failure:
        return _record(seconds, reason=str(failure))
    except (OSError, AttributeError, ValueError, OverflowError):
        return _record(seconds, reason="reading-unavailable")
    return _record(seconds, *readings)


def _record(seconds, first=None, last=None, elapsed=None, *, reason=None):
    source, unit = SOURCES[SYSTEM]
    result = {
        "schema": 1,
        "evidence": "local-battery",
        "source": source,
        "meter": unit,
        "requested_s": seconds,
        "first": None,
        "last": None,
        "ms": None,
        "reason": reason,
        "pair": None,
    }
    if reason:
        return result
    result.update(first=first, reason=_problem(first))
    if result["reason"] or not seconds:
        return result
    ms = _positive(elapsed, 86_400_000)
    result.update(last=last, ms=ms, reason=_problem(last))
    if result["reason"]:
        return result
    if not ms or ms < seconds * 1000:
        result["reason"] = "invalid-time"
    elif first["saver"] != last["saver"]:
        result["reason"] = "saver-changed"
    elif first["remaining"] == last["remaining"]:
        result["reason"] = "below-resolution"
    elif first["remaining"] < last["remaining"]:
        result["reason"] = "counter-direction"
    else:
        result["pair"] = [first["remaining"], last["remaining"]]
    return result


def _display(value):
    return "unknown" if value is None else str(value)


def describe(record):
    print("Local battery", record["source"], record["meter"])
    for phase in ("first", "last"):
        point = record[phase]
        if point:
            print(phase, " ".join(f"{key}={_display(value)}" for key, value in point.items()))
    if record["reason"]:
        print("No paired reading.", record["reason"])
        print("Leave unknown values empty or use an external energy meter.")
    elif record["pair"]:
        print("Elapsed (ms)", record["ms"], " | Energy readings", record["pair"])
    else:
        print("Snapshot only. Use --seconds to measure an interval.")
    print("Check both devices, the power source and power-saving settings throughout the trial.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print a machine-readable record")
    parser.add_argument("--seconds", type=int, help="Observe once at each end of 1 to 3600 seconds")
    parser.add_argument(
        "--confirm-system-battery",
        action="store_true",
        help="Linux only. Confirm one battery of unknown scope powers this computer.",
    )
    args = parser.parse_args()
    if args.seconds is not None and not 1 <= args.seconds <= 3600:
        parser.error("Choose 1 to 3600 seconds")
    if args.confirm_system_battery and SYSTEM != "linux":
        parser.error("The battery confirmation applies only on Linux")
    if SYSTEM not in SOURCES:
        parser.error("Battery readings support Windows and Linux")
    try:
        record = measure(args.seconds or 0, args.confirm_system_battery)
    except KeyboardInterrupt:
        print("Measurement cancelled.", file=sys.stderr)
        return 130
    if args.json:
        print(json.dumps(record, sort_keys=True))
    else:
        describe(record)
    return 4 if record["reason"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
