"""Read the traffic counters of one local interface at two endpoints.

All apps on the interface contribute. This never establishes that an app
was silent. No sockets are opened for traffic, no packets are captured.
"""

import argparse
import json
import os
import socket
import sys
import time
from pathlib import Path

from inspect_radio import _read_json
from measure_power import Incomplete, _attribute
from study_radio import MAX_COUNTER

SYSTEM = sys.platform
ROOT = Path("/sys/class/net")
SOURCES = {"linux": "sysfs", "win32": "dotnet-ip"}


def _windows(index, seconds):
    root = Path(os.environ.get("SYSTEMROOT", ""))
    if not root.is_absolute():
        return {}
    shell = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
    helper = Path(__file__).resolve().with_name("traffic_windows.ps1")
    return _read_json(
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


def _numeric(folder, field):
    s = _attribute(folder, field)
    if not s.isascii() or not s.isdecimal() or len(s) > 20:
        raise Incomplete("invalid-counter")
    value = int(s)
    if value >= 1 << 64:
        raise Incomplete("invalid-counter")
    return value


def _identity(folder, index):
    stat = folder.stat()
    if not stat.st_ino or _numeric(folder, "ifindex") != index:
        raise Incomplete("interface-changed")
    kind = _numeric(folder, "type")
    state = _attribute(folder, "operstate")
    if _numeric(folder, "carrier") != 1 or (
        state != "up" and not (kind == 772 and state == "unknown")
    ):
        raise Incomplete("link-unavailable")
    return (
        stat.st_dev,
        stat.st_ino,
        kind,
        _numeric(folder, "iflink"),
        _numeric(folder, "carrier_changes"),
    )


def _boot_ns():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def _linux_point(index):
    name = socket.if_indextoname(index)
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise Incomplete("invalid-interface")
    folder = ROOT / name
    key = _identity(folder, index)
    pair = [_numeric(folder, "statistics/rx_bytes"), _numeric(folder, "statistics/tx_bytes")]
    stamp = _boot_ns()
    if key != _identity(folder, index):
        raise Incomplete("interface-changed")
    return key, pair, stamp


def _linux(index, seconds):
    key, first, start = _linux_point(index)
    time.sleep(seconds)
    last_key, last, finish = _linux_point(index)
    return {
        "same": key == last_key,
        "loopback": key[2] == 772,
        "first": first,
        "last": last,
        "ms": (finish - start) // 1_000_000,
    }


def _pair(values):
    return (
        isinstance(values, list)
        and len(values) == 2
        and all(type(n) is int and 0 <= n < 1 << 64 for n in values)
    )


def _difference(result, data):
    # A reset in one direction must not be hidden by traffic in the other.
    first, last = data.get("first"), data.get("last")
    if type(data.get("loopback")) is not bool or not _pair(first) or not _pair(last):
        return "missing-counters"
    if data.get("same") is not True:
        return "interface-changed"
    result["loopback"] = data["loopback"]
    ms = data.get("ms")
    if type(ms) is not int or not result["requested_s"] * 1000 <= ms <= 86_400_000:
        return "invalid-duration"
    result["ms"] = ms
    rx, tx = (b - a for a, b in zip(first, last, strict=True))
    if min(rx, tx) < 0:
        return "counter-reset"
    if rx + tx > MAX_COUNTER:
        return "volume-out-of-range"
    # Both directions can stay at zero even with working loopback sockets on Windows.
    if min(last) == 0:
        return "unverified-counter"
    if min(rx, tx) == 0 and not result["confirmed"]:
        return "unchanged-counter"
    result.update(rx=rx, tx=tx, bytes=rx + tx)
    return None


def _validate(index, seconds, confirmed):
    if SYSTEM not in SOURCES:
        raise ValueError("Interface counters support Windows and Linux")
    if type(index) is not int or not 1 <= index < 1 << 31:
        raise ValueError("Choose a positive interface index")
    if type(seconds) is not int or not 1 <= seconds <= 3600 or type(confirmed) is not bool:
        raise ValueError("Choose a duration from 1 to 3600 seconds")


def measure(index, seconds, confirmed=False):
    _validate(index, seconds, confirmed)
    try:
        data = (_linux if SYSTEM == "linux" else _windows)(index, seconds)
    except Incomplete as failure:
        return _record(seconds, confirmed, reason=str(failure))
    except (OSError, ValueError, AttributeError, OverflowError):
        return _record(seconds, confirmed, reason="reading-unavailable")
    return _record(seconds, confirmed, data)


def _record(seconds, confirmed, data=None, *, reason=None):
    result = {
        "schema": 1,
        "evidence": "local-interface",
        "meter": "interface",
        "source": SOURCES[SYSTEM],
        "requested_s": seconds,
        "confirmed": confirmed,
        "loopback": None,
        "ms": None,
        "rx": None,
        "tx": None,
        "bytes": None,
        "reason": reason,
    }
    if not reason:
        result["reason"] = _difference(result, data or {})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--index", type=int, required=True, help="Local interface index (IPv4 on Windows)"
    )
    parser.add_argument("--seconds", type=int, required=True, help="Observe for 1 to 3600 seconds")
    parser.add_argument(
        "--confirm-counters",
        action="store_true",
        help=(
            "Both counters were independently seen to increase on this adapter. "
            "Allow unchanged nonzero readings in this interval."
        ),
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        record = measure(args.index, args.seconds, args.confirm_counters)
    except ValueError as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        print("Measurement cancelled.", file=sys.stderr)
        return 130
    if args.json:
        print(json.dumps(record, sort_keys=True))
    else:
        print("Whole interface, all applications. Endpoint readings only.")
        if record["loopback"]:
            print("Local loopback. No radio link measured.")
        if record["reason"]:
            print("Leave byte count blank.", record["reason"])
        else:
            print(
                "Elapsed (ms)",
                record["ms"],
                "| Received",
                record["rx"],
                "| Sent",
                record["tx"],
                "| Bytes",
                record["bytes"],
            )
    return 4 if record["reason"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
