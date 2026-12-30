"""The phone tutorial must use the installed CLI, the same rights and the current app previews."""

import re
import shlex
import struct
from pathlib import Path

import pytest

from acp_gateway.cli.main import _build_parser
from acp_gateway.connectors.offline_contact import interfaces, validate_port

ROOT = Path(__file__).resolve().parents[2]
GUIDES = ROOT / "docs/setup"
APP = ROOT / "clients/android-lan"


def commands(text):
    return [shlex.split(s) for s in re.findall(r"^acpgw (.+)$", text, re.M)]


@pytest.mark.parametrize(("suffix", "language"), [("", "en"), (".ru", "ru")])
def test_local_controller_guide(suffix, language):
    guide = (GUIDES / f"android-lan{suffix}.md").read_text(encoding="utf-8")
    lines = commands(guide)
    assert lines == commands((GUIDES / "android-lan.md").read_text(encoding="utf-8"))
    parser = _build_parser()
    args = [parser.parse_args(row) for row in lines]
    mesh = [a for a in args if hasattr(a, "mesh_action")]
    assert [a.mesh_action for a in mesh] == ["show", "interfaces", "trust", "lan-key", "lan-key"]
    _, inventory, trust, install, revoke = mesh
    assert inventory.subnets
    assert trust.computer_id == install.computer_id == revoke.computer_id == "PHONE_ID"
    assert trust.certificate.name == "PHONE_ID.pem" and trust.fingerprint == "PHONE_PIN"
    assert not install.revoke and install.from_file is None and revoke.revoke

    local = [a for a in args if hasattr(a, "offline_action")]
    assert [a.offline_action for a in local] == [
        "status",
        "enable",
        "prepare",
        "run",
        "show",
        "share",
        "prepare",
        "share",
        "publish",
        "delivery",
    ]
    assert local[1].ttl == 3600 and local[2].ttl == local[6].ttl == 300
    assert all(a.task_id == "TASK_ID" for a in local if hasattr(a, "task_id"))
    view, confirm = local[5], local[7]
    assert not view.confirm_run and confirm.confirm_run
    for offer in (view, confirm):
        assert offer.peer == "PHONE_ID" and offer.fingerprint == "PHONE_PIN"
        assert not offer.allow_run and not offer.allow_cancel and offer.ttl == 180
        validate_port(offer.port)
        assert offer.port == 8769
        (link,) = interfaces(offer.link)
        assert link.name == "INTERFACE" and str(link.network) == "192.168.10.0/24"
    assert local[8].ttl == 900 and local[9].json
    assert "sequenceDiagram" in guide and "239.255.87.68" in guide
    assert f"docs/setup/android-lan{suffix}.md" in (ROOT / f"README{suffix}.md").read_text(
        encoding="utf-8"
    )
    sizes = dict.fromkeys(("welcome", "access", "unknown", "result", "saved"), 844)
    sizes.update({"times-ok": 1120, "times-lost": 1180})
    for name, height in sizes.items():
        image = f"images/android-lan/{name}-{language}.png"
        assert image in guide
        with (GUIDES / image).open("rb") as stream:
            header = stream.read(24)
        assert header[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack(">II", header[16:]) == (390, height)
    for folder, text in ((GUIDES, guide), (APP, (APP / "README.md").read_text(encoding="utf-8"))):
        for ref in re.findall(r'\]\(([^)]+)\)|<img src="([^"]+)"', text):
            path = next(value for value in ref if value)
            if path.startswith("https://"):
                continue
            filename, _, section = path.partition("#")
            if filename:
                assert (folder / filename).is_file()
            if section:
                target = (folder / filename).read_text(encoding="utf-8") if filename else text
                headings = re.findall(r"^#+ (.+)$", target, re.M)
                assert section in {
                    re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in headings
                }, path
