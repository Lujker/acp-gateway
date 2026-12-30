"""Read local radio capabilities once, without discovery or device changes.

This study helper has no gateway configuration or remote inputs. Missing
properties and inaccessible subsystems stay unknown. A controller role does
not establish GATT support, a usable link or permission to exchange data.
"""

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

SYSTEM = sys.platform
SYS_CLASS = Path("/sys/class")
BUSCTL = "/usr/bin/busctl"
HCI = r"hci[0-9]{1,5}"
MAX_ADAPTERS = 8


def _read_json(argv, timeout, *, env=None):
    if timeout <= 0:
        return {}
    try:
        # Fixed, local OS utilities. Ignore diagnostics, including local identifiers.
        output = subprocess.run(  # noqa: S603
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=True,
        ).stdout
        if len(output) <= 8192:
            message = json.loads(output.decode("utf-8-sig"))
            if isinstance(message, dict):
                return message
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        pass
    return {}


def _boolean(value):
    return value if type(value) is bool else None


def _number(value, maximum=65535):
    return value if type(value) is int and 0 <= value <= maximum else None


def windows():
    root = Path(os.environ.get("SYSTEMROOT", ""))
    raw = {}
    if root.is_absolute():
        powershell = root / "System32/WindowsPowerShell/v1.0/powershell.exe"
        helper = Path(__file__).resolve().with_name("radio_windows.ps1")
        raw = _read_json(
            [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(helper)],
            12,
        )
    found = _boolean(raw.get("defaultAdapter"))
    adapters = None
    if found is False:
        adapters = []
    elif found is True:
        adapters = [{k: _boolean(raw.get(k)) for k in ("le", "central", "peripheral")}]
    return {
        "os": "windows",
        "wifi_source": "cim-hardware",
        "wifi_count": _number(raw.get("wifi")),
        "unclassified_count": _number(raw.get("unclassified")),
        "bluetooth_source": "winrt-default",
        "bluetooth": adapters,
    }


def _devices(root, pattern):
    try:
        return sorted(p.name for p in root.iterdir() if re.fullmatch(pattern, p.name))
    except OSError:
        return None


def _property(adapter, interface, name, signature, deadline):
    if not re.fullmatch(HCI, adapter):
        return None
    # --auto-start and interactive authorization switches apply to 'call'.
    # Get a single property, never all nearby device objects.
    result = _read_json(
        [
            BUSCTL,
            "--system",
            "--no-pager",
            "--json=short",
            "--auto-start=no",
            "--allow-interactive-authorization=no",
            "--timeout=2",
            "call",
            "org.bluez",
            f"/org/bluez/{adapter}",
            "org.freedesktop.DBus.Properties",
            "Get",
            "ss",
            f"org.bluez.{interface}",
            name,
        ],
        min(2, deadline - time.monotonic()),
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )
    variants = result.get("data")
    if result.get("type") != "v" or not isinstance(variants, list) or len(variants) != 1:
        return None
    item = variants[0]
    if not isinstance(item, dict) or item.get("type") != signature:
        return None
    return item.get("data")


def _adapter(adapter, deadline):
    roles = _property(adapter, "Adapter1", "Roles", "as", deadline)
    valid = (
        isinstance(roles, list)
        and bool(roles)
        and all(r in ("central", "peripheral", "central-peripheral") for r in roles)
    )
    concurrent = "central-peripheral" in roles if valid else None

    def instances(field):
        value = _property(adapter, "LEAdvertisingManager1", field, "y", deadline)
        return _number(value, 255)

    return {
        "powered": _boolean(_property(adapter, "Adapter1", "Powered", "b", deadline)),
        "central": (concurrent or "central" in roles) if valid else None,
        "peripheral": (concurrent or "peripheral" in roles) if valid else None,
        "concurrent": concurrent,
        "advertising_available": instances("SupportedInstances"),
        "advertising_active": instances("ActiveInstances"),
    }


def linux():
    wireless = _devices(SYS_CLASS / "ieee80211", r".+")
    controllers = _devices(SYS_CLASS / "bluetooth", HCI)
    deadline = time.monotonic() + 6
    return {
        "os": "linux",
        "wsl": "microsoft" in platform.release().lower(),
        "wifi_source": "ieee80211-phy",
        "wifi_count": None if wireless is None else len(wireless),
        "bluetooth_source": "sysfs-bluez",
        "bluetooth": None
        if controllers is None
        else [_adapter(entry, deadline) for entry in controllers[:MAX_ADAPTERS]],
        "truncated": controllers is not None and len(controllers) > MAX_ADAPTERS,
    }


def snapshot():
    if SYSTEM == "win32":
        report = windows()
        release = platform.version()
    elif SYSTEM == "linux":
        report = linux()
        release = platform.release()
    else:
        raise SystemExit("Local radio inventory supports Linux and Windows.")
    # Keep version numbers, not kernel builder strings or machine details.
    version = re.match(r"[0-9]+(?:\.[0-9]+){1,3}", release)
    return {
        "schema": 1,
        "evidence": "local-properties",
        "version": version[0] if version else None,
        **report,
    }


def _label(value):
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def describe(report):
    heading = report["os"].title() + " " + _label(report["version"])
    if report.get("wsl"):
        heading += " (WSL guest only)"
    print(heading + " | Local properties only. No link tested.")
    print("Wi-Fi (" + report["wifi_source"] + "):", _label(report["wifi_count"]))
    if "unclassified_count" in report:
        print("Unclassified network interfaces:", _label(report["unclassified_count"]))
    adapters = report["bluetooth"]
    print(
        "Bluetooth (" + report["bluetooth_source"] + "):",
        _label(None if adapters is None else len(adapters)),
    )
    for i, properties in enumerate(adapters or [], 1):
        values = [f"{k}={_label(v)}" for k, v in properties.items()]
        print(f"  {i}.", ", ".join(values))
    if report.get("truncated"):
        print("Only the first", MAX_ADAPTERS, "adapters are shown.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print a machine-readable snapshot")
    args = parser.parse_args()
    report = snapshot()
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        describe(report)


if __name__ == "__main__":
    main()
