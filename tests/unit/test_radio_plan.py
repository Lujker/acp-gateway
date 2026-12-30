"""Declared radio roles can rule out a trial. They cannot establish a working link."""

import io
import itertools
import json
import sys

import pytest

import inspect_radio as inventory
import plan_radio as pairs
import study_radio as studies


def phone(api=35):
    return pairs.phone([str(api), "yes", "yes", "yes", "yes"])


def pc(win=True):
    return dict(
        schema=1,
        evidence="local-properties",
        version="10.0.19045" if win else "6.18.6",
        os="windows" if win else "linux",
        wifi_count=0,
        wifi_source="cim-hardware" if win else "ieee80211-phy",
        bluetooth_source="winrt-default" if win else "sysfs-bluez",
        bluetooth=[dict(le=True, central=True, peripheral=False)] if win else None,
        **({"unclassified_count": 0} if win else {"wsl": False, "truncated": False}),
    )


def adapter(**args):
    return (
        dict(
            central=True,
            peripheral=True,
            powered=True,
            concurrent=False,
            advertising_active=1,
            advertising_available=1,
        )
        | args
    )


def rows(peer, first=None, lan="shared", state="foreground"):
    data = pairs.plan(first or phone(), peer, lan, state)
    assert data["evidence"] == "properties-only"
    assert {(r["link"], r["role"]) for r in data["rows"]} == {
        (k, x) for k, v in studies.ROLES.items() for x in v
    }
    assert len(data["rows"]) == 9
    return {r["role"]: r for r in data["rows"]}


def test_central_only_pc_and_wired_lan():
    result = rows(pc(), phone(37))
    assert result["client"]["status"] == "candidate"
    assert result["client"]["phone_checks"] == ["ACCESS_LOCAL_NETWORK"]
    assert [k for k, v in result.items() if v["implemented"]] == ["client"]
    assert [k for k, v in result.items() if v["status"] == "candidate"] == [
        "client",
        "peripheral-server",
        "peripheral-client",
    ]
    assert result["central-client"]["absent"] == ["pc-peripheral"]
    assert result["peripheral-server"]["peer_role"] == "central-client"
    assert result["peripheral-client"]["peer_role"] == "central-server"
    assert result["peripheral-server"]["phone_checks"] == [
        "BLUETOOTH_ADVERTISE",
        "BLUETOOTH_CONNECT",
    ]
    assert result["group-owner"]["absent"] == ["pc-wifi"]
    assert rows(pc(), pairs.phone())["peripheral-server"]["status"] == "unknown"
    assert rows(pc(), lan="absent")["client"]["status"] == "excluded"


@pytest.mark.parametrize(
    ("api", "central", "wifi"),
    [
        (29, ["ACCESS_FINE_LOCATION"], "ACCESS_FINE_LOCATION"),
        (30, ["ACCESS_FINE_LOCATION"], "ACCESS_FINE_LOCATION"),
        (31, ["BLUETOOTH_SCAN", "BLUETOOTH_CONNECT"], "ACCESS_FINE_LOCATION"),
        (32, ["BLUETOOTH_SCAN", "BLUETOOTH_CONNECT"], "ACCESS_FINE_LOCATION"),
        (33, ["BLUETOOTH_SCAN", "BLUETOOTH_CONNECT"], "NEARBY_WIFI_DEVICES"),
        (37, ["BLUETOOTH_SCAN", "BLUETOOTH_CONNECT"], "NEARBY_WIFI_DEVICES"),
    ],
)
def test_android_roles_and_checklists_remain_independent(api, central, wifi):
    result = rows(phone(37), phone(api))
    assert all(not x["implemented"] for x in result.values())
    assert result["client"]["absent"] == ["pc-server"]
    assert result["central-server"]["phone_checks"] == central
    assert result["central-server"]["peer_checks"] == ["BLUETOOTH_ADVERTISE", "BLUETOOTH_CONNECT"]
    for role in ["group-owner", "group-client", "publisher", "subscriber"]:
        assert result[role]["phone_checks"] == [wifi]
        assert result[role]["status"] == "candidate"
        assert result[result[role]["peer_role"]]["peer_role"] == role
    assert rows(phone(37) | {"aware": False})["publisher"]["status"] == "excluded"
    assert rows(phone(37) | {"direct": None})["group-client"]["status"] == "unknown"
    assert all(v["status"] == "excluded" for v in rows(phone(), phone(28)).values())


@pytest.mark.parametrize("peer", [pc(), pc(False), phone()])
@pytest.mark.parametrize("state", sorted(studies.BLOCKED | {"screen-off", "doze", "process-loss"}))
def test_no_active_alternative_when_observing_only(peer, state):
    report = pairs.plan(phone(), peer, "shared", state)
    assert report["mode"] == ("silence" if state in studies.BLOCKED else "observe")
    assert all(r["status"] == "observe-only" for r in report["rows"])


def test_wifi_count_cannot_establish_direct_or_aware():
    for wifi in [1, 2, None]:
        other = pc() | {"wifi_count": wifi}
        assert rows(other)["publisher"]["status"] == "unknown"
        assert rows(other)["group-client"]["status"] == "unknown"
        assert rows(other, lan="peer-hotspot")["group-client"]["status"] == "excluded"
    assert rows(pc() | {"unclassified_count": 1})["group-owner"]["status"] == "unknown"
    assert rows(phone(), lan="phone-hotspot")["subscriber"]["status"] == "unknown"


def test_linux_checks_each_controller_without_borrowing_another_power_or_slot():
    base = pc(False)
    a = adapter(powered=False)
    b = adapter(central=False, advertising_available=0)
    assert rows(base)["central-server"]["status"] == "unknown"
    assert rows(base | {"bluetooth": []})["central-server"]["status"] == "excluded"
    first = base | {"bluetooth": [a, b]}
    assert rows(first)["central-server"]["status"] == "excluded"
    assert rows(first)["peripheral-server"]["status"] == "excluded"
    assert rows(base | {"bluetooth": [a, adapter()]})["central-client"]["status"] == "candidate"
    assert (
        rows(base | {"bluetooth": [a, adapter(powered=None)]})["central-client"]["status"]
        == "unknown"
    )
    limited = base | {"bluetooth": [a] * inventory.MAX_ADAPTERS, "truncated": True}
    assert rows(limited)["peripheral-client"]["status"] == "unknown"
    limited["bluetooth"][2] = adapter()
    assert rows(limited)["peripheral-client"]["status"] == "candidate"


def test_required_adapter_properties_are_three_valued():
    for role, power, slot in itertools.product((None, False, True), repeat=3):
        data = pc(False) | {
            "bluetooth": [
                adapter(
                    peripheral=role,
                    powered=power,
                    advertising_available=None if slot is None else int(slot),
                )
            ]
        }
        actual = rows(data)["central-client"]["status"]
        required = (role, power, slot)
        assert actual == (
            "excluded" if False in required else "unknown" if None in required else "candidate"
        )
        assert (
            rows(data)["peripheral-server"]["status"]
            == {True: "candidate", False: "excluded", None: "unknown"}[power]
        )


def test_import_and_render_are_local_and_deterministic(monkeypatch, capsys, tmp_path):
    def forbidden(*a, **kw):
        pytest.fail("No computer queries during planning")

    monkeypatch.setattr(inventory, "snapshot", forbidden)
    monkeypatch.setattr(inventory.subprocess, "run", forbidden)
    data = pc(False) | {"wsl": True}
    path = tmp_path / "PRIVATE.json"
    path.write_bytes(json.dumps(data).encode("utf-16"))
    for source in (str(path), "-"):
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode())))
        monkeypatch.setattr(sys, "argv", ["plan_radio.py", "--pc", source, "--json"])
        pairs.main()
        report = json.loads(capsys.readouterr().out)
        assert report == pairs.plan(pairs.phone(), data)
        assert all(r["status"] != "candidate" for r in report["rows"])
        for lang in ("ru", "en"):
            pairs.describe(report, lang)
            message = capsys.readouterr().out
            assert "PRIVATE" not in message and "WSL" in message and "None" not in message


@pytest.mark.parametrize(
    "bad",
    [
        {"schema": True},
        {"os": "mac"},
        {"version": "name-PRIVATE"},
        {"serial": "PRIVATE"},
        {"wifi_count": True},
        {"unclassified_count": -1},
        {"bluetooth_source": "name-PRIVATE"},
        {"bluetooth": False},
        {"bluetooth": [{}]},
        {"bluetooth": [{"central": True, "peripheral": False, "le": 1}]},
        {"bluetooth": [{"central": True, "peripheral": False, "le": None}] * 2},
        {"bluetooth": [{"central": True, "peripheral": False, "le": None, "name": "PRIVATE"}]},
    ],
)
def test_unexpected_or_ambiguous_properties_never_leak(tmp_path, monkeypatch, capsys, bad):
    source = tmp_path / "PRIVATE"
    source.write_text(json.dumps(pc() | bad))
    monkeypatch.setattr(sys, "argv", ["plan_radio.py", "--pc", str(source)])
    with pytest.raises(SystemExit) as exc:
        pairs.main()
    assert exc.value.code == 2
    result = capsys.readouterr()
    assert not result.out and "PRIVATE" not in result.err and "Traceback" not in result.err


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"null",
        b"[]",
        b"\xff\xff",
        b"[" * 5000,
        b'{"a":42,"a":38}',
        b" " * 16385 + json.dumps(pc()).encode(),
    ],
)
def test_bounded_input(tmp_path, raw):
    p = tmp_path / "input"
    p.write_bytes(raw)
    with pytest.raises(ValueError, match="snapshot"):
        pairs.read_pc(p)


def test_linux_snapshot_requires_known_shape():
    base = pc(False)
    assert pairs._valid_pc(base | {"bluetooth": [adapter()]})
    for update in (
        {"truncated": True},
        {"bluetooth": [adapter(advertising_active=256)]},
        {"bluetooth": [adapter(powered=1)]},
        {"bluetooth": [adapter(concurrent=True, central=False)]},
        {"wsl": None},
        {"bluetooth": [adapter()] * 9},
    ):
        assert not pairs._valid_pc(base | update)


@pytest.mark.parametrize("fields", ["0 no no no no", "PRIVATE 1 1 1 1", "30 yes yes PRIVATE no"])
def test_phone_input_never_echoes_submitted_text(capsys, monkeypatch, fields):
    monkeypatch.setattr(sys, "argv", ["plan_radio.py", "--other-phone", *fields.split()])
    with pytest.raises(SystemExit) as exc:
        pairs.main()
    assert exc.value.code == 2
    assert "PRIVATE" not in capsys.readouterr().err
