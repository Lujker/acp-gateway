"""Contact authentication and input validation independent of the address."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from acp_gateway.agents.tls import fingerprint_of
from fakes.offline import enrolled


def test_relay_or_unpaired_cannot_offer_or_dial(tmp_path):
    from acp_gateway.connectors.offline_contact import Contact

    cfg = enrolled(tmp_path, relay=True)
    for server in (True, False):
        with pytest.raises(ValueError, match="relay"):
            Contact.open(cfg, "mini", server=server)
    cfg = enrolled(tmp_path)
    for server in (True, False):
        with pytest.raises(ValueError):
            Contact.open(cfg, "mini", server=server)
    assert not (tmp_path / "data" / "mesh").exists()


def test_explicit_links_only_and_in_specified_order():
    from acp_gateway.connectors.offline_contact import interfaces, validate_port

    one = ("wired", "10.20.30.0/24")
    other = ("usb", "192.168.3.0/24")
    choices = interfaces([one, other])
    assert [v.name for v in choices] == ["wired", "usb"]
    assert choices[0].cost < choices[1].cost
    for bad in [
        [],
        [one, one],
        [("wired", "192.168.3.0/24"), one],
        [("a", "255.0.0.0/8")],
        [("a", "0.0.0.0/0")],
        [("*", "10.1.1.0/24")],
        [("wan", "8.8.8.0/24")],
        [(str(i), one[1]) for i in range(5)],
    ]:
        with pytest.raises(ValueError):
            interfaces(bad)
    for bad in (0, -1, 443, 65536, 3.3, True, "8769"):
        with pytest.raises(ValueError):
            validate_port(bad)


def test_pinned_task_protocol_only_never_falls_back_to_relay_or_check():
    from acp_gateway.connectors.offline_contact import Contact

    ctx = SimpleNamespace(
        selected_alpn_protocol=lambda: "acpgw-offline-task/1",
        getpeercert=lambda binary_form: b"pinned",
    )
    writer = SimpleNamespace(get_extra_info=lambda key: ctx if key == "ssl_object" else None)
    contact = Contact(
        "home",
        "mini",
        b"a" * 32,
        fingerprint_of(b"pinned"),
        SimpleNamespace(current=lambda: True),
        None,
        False,
    )
    assert contact.identify(writer) == "mini"
    with pytest.raises(ValueError):
        replace(contact, pin=fingerprint_of(b"other")).identify(writer)
    with pytest.raises(ValueError):
        replace(contact, pair=SimpleNamespace(current=lambda: False)).identify(writer)
    for name in ("acpgw-mesh/1", "acpgw-mesh-check/1", "acpgw-mesh-manual-check/1", "h2", None):
        ctx.selected_alpn_protocol = lambda name=name: name
        with pytest.raises(ValueError):
            contact.identify(writer)


def test_never_infer_authority_from_an_abbreviated_flag(capsys):
    from acp_gateway.cli.main import _build_parser

    parser = _build_parser()
    for name in ("--allow-r", "--allow-ca"):
        with pytest.raises(SystemExit):
            parser.parse_args(
                [
                    "offline",
                    "share",
                    "0" * 32,
                    "--with",
                    "home",
                    "--fingerprint",
                    "AB" * 32,
                    "--link",
                    "lan",
                    "192.168.3.0/24",
                    name,
                ]
            )
        assert name in capsys.readouterr().err


@pytest.mark.parametrize(
    ("action", "command"), [("test-report", "show"), ("agent-check", "agent-show")]
)
def test_cancel_before_enqueue_cannot_publish_after_lease_release(action, command):
    from acp_gateway.connectors import offline_wire
    from acp_gateway.connectors.offline_share import _enqueue

    buffered = []
    delayed = []
    grant = SimpleNamespace(live=lambda: True)
    writer = SimpleNamespace(write=buffered.append)
    loop = SimpleNamespace(call_soon_threadsafe=delayed.append)
    job = "01" * 16
    result = dict(
        task_id=job, action=action, created_at=1, expires_at=100, updated_at=2, state="cancelled"
    )
    request = offline_wire.request(b"X" * 16, command, job)
    with pytest.raises(TimeoutError):
        _enqueue(loop, grant, writer, request, 0, result)
    assert len(delayed) == 1
    delayed[0]()
    assert not buffered
