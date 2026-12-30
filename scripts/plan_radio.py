"""Choose roles to investigate from local declarations. No probing or connection."""

import argparse
import json
import re
import sys
from pathlib import Path

import inspect_radio as inventory
import report_radio
import study_radio as lab

MAX_INPUT = 16_384
FLAGS = ("wifi", "ble", "direct", "aware")
PHONE = ("API", "WIFI", "BLE", "DIRECT", "AWARE")
ANSWERS = {"yes": True, "no": False, "unknown": None}
# The first BLE alternative needs no peripheral role on the PC. GATT is a separate axis.
PARTNER = {
    "client": "server",
    "peripheral-server": "central-client",
    "central-client": "peripheral-server",
    "peripheral-client": "central-server",
    "central-server": "peripheral-client",
    "group-owner": "group-client",
    "group-client": "group-owner",
    "publisher": "subscriber",
    "subscriber": "publisher",
}
OBSERVE = {"screen-off", "process-loss", "doze"}
STATES = sorted(lab.BLOCKED | OBSERVE | {"foreground", "saver"})
NETWORKS = ("shared", "absent", "phone-hotspot", "peer-hotspot", "unknown")


def phone(fields=None):
    if fields is None:
        return {"api": None, **dict.fromkeys(FLAGS)}
    api, *answers = fields
    if not re.fullmatch(r"[1-9][0-9]{0,2}", api) or any(x not in ANSWERS for x in answers):
        raise ValueError("Expected Android API and four yes / no / unknown values")
    return {"api": int(api), **{k: ANSWERS[x] for k, x in zip(FLAGS, answers, strict=True)}}


def profile(text):
    """Read the Android lab's fixed, manually selected summary. No device ID or location."""
    error = "Expected an ACP-RADIO1 line from the Android study app"
    if len(text) > 96:
        raise ValueError(error)
    parts = text.strip().split(" ")
    if len(parts) != 9 or parts[0] != "ACP-RADIO1":
        raise ValueError(error)
    info = phone(parts[1:6])
    power, multiple, extended = parts[6:]
    if (
        info["api"] < 29
        or power not in {"on", "off", "changing", "unknown"}
        or multiple not in ANSWERS
        or extended not in ANSWERS
        or (power != "on" and (multiple != "unknown" or extended != "unknown"))
        or (power != "unknown" and (info["api"] < 31 or not info["ble"]))
    ):
        raise ValueError(error)
    info["bluetooth"] = {
        "power": power,
        "multiple": ANSWERS[multiple],
        "extended": ANSWERS[extended],
    }
    return info


def _valid_pc(data):
    if not isinstance(data, dict):
        return False
    win = data.get("os") == "windows"
    if not win and data.get("os") != "linux":
        return False
    common = {
        "schema",
        "evidence",
        "os",
        "version",
        "wifi_source",
        "wifi_count",
        "bluetooth_source",
        "bluetooth",
    }
    if data.keys() != common | ({"unclassified_count"} if win else {"wsl", "truncated"}):
        return False
    if (
        type(data["schema"]) is not int
        or data["schema"] != 1
        or data["evidence"] != "local-properties"
    ):
        return False
    version = data["version"]
    if version is not None and not (
        isinstance(version, str) and re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}", version)
    ):
        return False
    if data["wifi_source"] != ("cim-hardware" if win else "ieee80211-phy"):
        return False
    if data["bluetooth_source"] != ("winrt-default" if win else "sysfs-bluez"):
        return False
    for field in ("wifi_count", "unclassified_count") if win else ("wifi_count",):
        if data[field] is not None and inventory._number(data[field]) is None:
            return False
    radios = data["bluetooth"]
    if not win:
        if type(data["wsl"]) is not bool or type(data["truncated"]) is not bool:
            return False
        if data["truncated"] and not (
            isinstance(radios, list) and len(radios) == inventory.MAX_ADAPTERS
        ):
            return False
    if radios is None:
        return True
    if not isinstance(radios, list) or len(radios) > (1 if win else inventory.MAX_ADAPTERS):
        return False
    flags = {"central", "peripheral"} | ({"le"} if win else {"powered", "concurrent"})
    counts = set() if win else {"advertising_available", "advertising_active"}
    for radio in radios:
        if not isinstance(radio, dict) or radio.keys() != flags | counts:
            return False
        if any(radio[k] is not None and type(radio[k]) is not bool for k in flags):
            return False
        if any(radio[k] is not None and inventory._number(radio[k], 255) is None for k in counts):
            return False
        if radio.get("concurrent") and not (radio["central"] and radio["peripheral"]):
            return False
    return True


def read_pc(source):
    try:
        if source == "-":
            raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        else:
            p = Path(source)
            if not p.is_file():
                raise ValueError
            with p.open("rb") as f:
                raw = f.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError
        # PowerShell can redirect ASCII JSON to UTF-16. Detect the encoding from bytes.
        data = json.loads(raw, object_pairs_hook=lab._object)
        if not _valid_pc(data):
            raise ValueError
        return data
    except (OSError, ValueError, RecursionError):
        raise ValueError("Expected a complete inspect_radio.py --json snapshot") from None


def _ble(pc, role):
    radios = pc["bluetooth"]
    if not radios:
        return None if radios is None else False
    # A powered central and an unrelated peripheral cannot be combined. BlueZ
    # SupportedInstances already means available instances. Do not subtract active ones.
    missing = pc.get("truncated", False)
    for radio in radios:
        gates = [radio[role]]
        if pc["os"] == "windows":
            gates.append(radio["le"])
        else:
            gates.append(radio["powered"])
            if role == "peripheral":
                slots = radio["advertising_available"]
                gates.append(None if slots is None else slots > 0)
        if all(gates):
            return True
        if False not in gates:
            missing = True
    return None if missing else False


def _wifi(pc):
    if pc["wifi_count"]:
        return True
    if pc["wifi_count"] is None or (pc["os"] == "windows" and pc["unclassified_count"] != 0):
        return None
    return False


def _api(device):
    return None if device["api"] is None else device["api"] >= 29


def _phone_ble(facts, side, device, role):
    radio = device.get("bluetooth")
    if radio is None:
        return
    power = radio["power"]
    facts[side + "-power"] = {"on": True, "off": False}.get(power)
    if role.startswith("peripheral-") and power == "on":
        # Neither an extended feature nor lack of multiple advertising proves
        # that a single advertisement will work or fail on this phone.
        facts[side + "-advertising"] = True if radio["multiple"] else None


def _requirements(link, role, first, peer, lan):
    """False contradicts a prerequisite. None means a required fact is missing."""
    android = "api" in peer
    result = {"phone-api": _api(first)}
    if android:
        result["peer-api"] = _api(peer)
    flag = "wifi" if link == "lan" else link
    result["phone-" + flag] = first[flag]
    if link == "lan":
        if android:
            result["pc-server"] = False
        result["lan"] = True if lan == "shared" else False if lan == "absent" else None
        return result
    if link == "ble":
        _phone_ble(result, "phone", first, role)
        if android:
            _phone_ble(result, "peer", peer, PARTNER[role])
    if android:
        result["peer-" + flag] = peer[flag]
    elif link == "ble":
        remote = PARTNER[role].split("-")[0]
        result["pc-" + remote] = _ble(peer, remote)
    else:
        result["pc-wifi"] = _wifi(peer)
        # Neither the Windows nor the Linux snapshot examines P2P or NAN support.
        result["pc-" + flag] = None
    if link in ("direct", "aware") and lan.endswith("-hotspot"):
        if link == "direct" and lan == "peer-hotspot" and peer.get("os") == "windows":
            result["windows-hotspot"] = False
        else:
            result["hotspot"] = None
    return result


def _permissions(device, link, role):
    api = device["api"]
    if api is None or api < 29:
        return []
    if link == "lan":
        return ["ACCESS_LOCAL_NETWORK"] if api >= 37 else []
    if link == "ble":
        search = role.startswith("central-")
        if api >= 31:
            return ["BLUETOOTH_SCAN" if search else "BLUETOOTH_ADVERTISE", "BLUETOOTH_CONNECT"]
        return ["ACCESS_FINE_LOCATION"] if search else []
    return ["NEARBY_WIFI_DEVICES" if api >= 33 else "ACCESS_FINE_LOCATION"]


def plan(first, peer, lan="unknown", state="foreground"):
    android = "api" in peer
    system = "android" if android else peer["os"]
    mode = "silence" if state in lab.BLOCKED else "observe" if state in OBSERVE else "prepare"
    rows = []
    for link, roles in lab.ROLES.items():
        for role, partner in PARTNER.items():
            if role not in roles:
                continue
            facts = _requirements(link, role, first, peer, lan)
            absent = [key for key, value in facts.items() if value is False]
            unknown = [key for key, value in facts.items() if value is None]
            status = "excluded" if absent else "unknown" if unknown else "candidate"
            rows.append(
                {
                    "link": link,
                    "role": role,
                    "peer_role": partner,
                    "status": status if mode == "prepare" else "observe-only",
                    "absent": absent,
                    "unknown": unknown,
                    "phone_checks": _permissions(first, link, role),
                    "peer_checks": _permissions(peer, link, partner) if android else [],
                    "implemented": link == "lan" and not android,
                }
            )
    return {
        "schema": 1,
        "evidence": "properties-only",
        "mode": mode,
        "pair": "android-" + system,
        "lan": lan,
        "state": state,
        "phone": first,
        "peer": peer
        if android
        else {
            "os": system,
            "version": peer["version"],
            "wsl": peer.get("wsl", False),
            "truncated": peer.get("truncated", False),
        },
        "rows": rows,
    }


def describe(report, lang):
    ru = lang == "ru"

    def t(left, right):
        return left if ru else right

    def title(key):
        return t(*report_radio.LABELS[key])

    names = {
        "server": t("Сервер отчётов", "Report server"),
        "candidate": t("Кандидат", "Candidate"),
        "excluded": t("Исключено", "Excluded"),
        "observe-only": t("Наблюдать", "Observe only"),
        "unknown": t("Неясно", "Unknown"),
        "pc-server": t("сервер отчётов на ПК", "PC report server"),
        "pc-central": t("инициатор BLE на ПК", "PC as BLE central"),
        "pc-peripheral": t("периферийная роль BLE на ПК", "PC as BLE peripheral"),
        "pc-direct": t("поддержка P2P на ПК", "PC P2P support"),
        "pc-aware": t("поддержка Aware на ПК", "PC Aware support"),
        "pc-wifi": t("адаптер Wi-Fi на ПК", "PC Wi-Fi adapter"),
        "hotspot": t("совмещение режимов", "hotspot coexistence"),
        "windows-hotspot": t("режим Direct при раздаче Windows", "Direct with Windows hotspot"),
        "lan": t("общая подсеть по Wi-Fi на телефоне", "shared subnet over phone Wi-Fi"),
    }
    for key, device in (
        ("phone", t("телефон", "phone")),
        ("peer", t("второй телефон", "peer phone")),
    ):
        names[key + "-power"] = device + " · " + t("готовность Bluetooth", "Bluetooth readiness")
        names[key + "-advertising"] = (
            device + " · " + t("проверить объявления BLE", "check BLE advertising")
        )
        for flag, text in zip(
            ("api", *FLAGS), ("API 29+", "Wi-Fi", "BLE", "Direct", "Aware"), strict=True
        ):
            names[key + "-" + flag] = device + " · " + text
    peer = report["peer"]

    def android(info):
        return "Android API " + str(info["api"] or "?")

    right = android(peer) if "api" in peer else peer["os"].title() + " " + (peer["version"] or "?")
    print(
        android(report["phone"]),
        "<->",
        right,
        "|",
        title(report["lan"]),
        "|",
        title(report["state"]),
    )
    print(
        t(
            "Только свойства. Обмен, права и время работы не проверены.",
            "Properties only. No link, permission or uptime verified.",
        )
    )
    for side, device in ((t("Телефон", "Phone"), report["phone"]), (t("Второй", "Peer"), peer)):
        radio = device.get("bluetooth")
        if radio is None:
            continue
        power = {
            "on": t("включён", "powered on"),
            "off": t("выключен", "powered off"),
            "changing": t("смена состояния", "state changing"),
            "unknown": t("нет данных", "unknown"),
        }[radio["power"]]
        answer = {True: t("да", "yes"), False: t("нет", "no"), None: "?"}
        print(
            side
            + " · Bluetooth "
            + power
            + t(" · несколько объявлений ", " · multiple advertisements ")
            + answer[radio["multiple"]]
            + t(" · расширенные ", " · extended ")
            + answer[radio["extended"]]
        )
    if peer.get("wsl"):
        print(
            t(
                "Видна только гостевая WSL. Состояние хоста неизвестно.",
                "Only the WSL guest is visible. Host properties are unknown.",
            )
        )
    if peer.get("truncated"):
        print(t("Проверена только часть адаптеров.", "The adapter list is partial."))
    if report["mode"] == "silence":
        print(
            t(
                "При отказе или принудительной остановке проверьте отсутствие обмена.",
                "Expect silence on denial or force stop. Do not start a transfer.",
            )
        )
    elif report["mode"] == "observe":
        print(
            t(
                "Пульт работает на переднем плане. Наблюдайте отдельно без запуска обмена.",
                "The controller is foreground-only. Observe separately without initiating traffic.",
            )
        )
    link = None
    for row in report["rows"]:
        if row["link"] != link:
            link = row["link"]
            purpose = (
                t("Пульт", "Controller")
                if row["implemented"]
                else t("Только исследование", "Research only")
            )
            print("\n" + title(link) + " · " + purpose)
        other = names["server"] if row["peer_role"] == "server" else title(row["peer_role"])
        print("  " + names[row["status"]] + " · " + title(row["role"]) + " <-> " + other)
        for key, prefix in (
            ("absent", t("Недоступно", "Unavailable")),
            ("unknown", t("Уточнить", "Check")),
        ):
            if row[key]:
                print("    " + prefix + " · " + ", ".join(names[x] for x in row[key]))
        if report["mode"] == "prepare" and not row["absent"]:
            for key, side in (
                ("phone_checks", t("Телефон", "Phone")),
                ("peer_checks", t("Второй", "Peer")),
            ):
                if row[key]:
                    print("    " + side + " · " + ", ".join(row[key]))
    if report["mode"] == "prepare":
        print()
        print(
            t(
                "Проверьте согласие, доступность режима, роли GATT и системные ограничения.",
                "Check consent, current availability, GATT roles and system restrictions.",
            )
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    first_phone = parser.add_mutually_exclusive_group()
    first_phone.add_argument(
        "--phone",
        metavar=PHONE,
        nargs=5,
        help="Android API, then yes / no / unknown in the order shown by the study app",
    )
    first_phone.add_argument("--phone-snapshot", metavar="LINE", help="Quoted ACP-RADIO1 summary")
    other = parser.add_mutually_exclusive_group(required=True)
    other.add_argument(
        "--pc", metavar="FILE", help="inspect_radio.py --json output, or - for stdin"
    )
    other.add_argument("--other-phone", metavar=PHONE, nargs=5, help="A second Android device")
    other.add_argument("--other-phone-snapshot", metavar="LINE", help="Second ACP-RADIO1 summary")
    parser.add_argument("--lan", choices=NETWORKS, default="unknown")
    parser.add_argument("--state", choices=STATES, default="foreground")
    parser.add_argument("--lang", choices=("ru", "en"), default="en")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        first = (
            profile(args.phone_snapshot) if args.phone_snapshot is not None else phone(args.phone)
        )
        if args.pc is not None:
            peer = read_pc(args.pc)
        elif args.other_phone_snapshot is not None:
            peer = profile(args.other_phone_snapshot)
        else:
            peer = phone(args.other_phone)
    except ValueError as exc:
        parser.error(str(exc))
    report = plan(first, peer, args.lan, args.state)
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        describe(report, args.lang)


if __name__ == "__main__":
    main()
