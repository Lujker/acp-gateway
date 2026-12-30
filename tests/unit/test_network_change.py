"""Local OS notifications carry no addresses or authorization into a reconnect."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest


class FakeNetlink:
    def __init__(self):
        self.items = []
        self.closed = False
        self.reads = 0

    def setblocking(self, flag):
        assert not flag

    def bind(self, addr):
        self.bound = addr

    def fileno(self):
        return 34

    def recvfrom(self, size):
        assert size == 1
        self.reads += 1
        if not self.items:
            raise BlockingIOError
        peer = self.items.pop(0)
        if isinstance(peer, OSError):
            raise peer
        return b"x", peer

    def close(self):
        self.closed = True


def test_only_kernel_notifications_are_observed_and_data_is_discarded(monkeypatch):
    from acp_gateway.connectors import network_change as changes

    sock, loop = FakeNetlink(), Mock()
    monkeypatch.setattr(changes, "monotonic", lambda: 25.5)
    source = changes.netlink(sock, loop)
    assert sock.bound == (0, 0x111)
    descriptor, handle = loop.add_reader.call_args.args
    assert descriptor == 34 and source.latest is None
    sock.items.extend([(100, 1), (12, 0x10), (0, 0)])
    handle()
    assert source.latest is None
    sock.items.extend([(0, 0x100), (0, 0x10), (0, 1)])
    handle()
    assert source.latest == 25.5 and not sock.closed
    source.close()
    source.close()
    assert sock.closed
    loop.remove_reader.assert_called_once_with(34)


def test_partial_subscriptions_and_unusable_socket_are_closed():
    from acp_gateway.connectors import network_change as changes

    sock, loop = FakeNetlink(), Mock()
    loop.add_reader.side_effect = NotImplementedError
    with pytest.raises(NotImplementedError):
        changes.netlink(sock, loop)
    assert sock.closed
    sock, loop = FakeNetlink(), Mock()
    source = changes.netlink(sock, loop)
    _, receive = loop.add_reader.call_args.args
    sock.items.append(OSError("gone"))
    receive()
    source.close()
    assert source.latest is None and sock.closed
    loop.remove_reader.assert_called_once_with(34)


def test_notification_flood_cannot_block_the_loop():
    from acp_gateway.connectors import network_change as changes

    sock, loop = FakeNetlink(), Mock()
    source = changes.netlink(sock, loop)
    _, receive = loop.add_reader.call_args.args
    sock.items.extend([(0, 1)] * 5000)
    receive()
    assert source.latest is not None
    assert 0 < sock.reads <= 64
    source.close()
    assert sock.closed


def fake_api():
    callbacks = []

    def register(family, callback, context, initial, handle):
        assert family == 0 and not initial and context is None
        callbacks.append(callback)
        handle._obj.value = 42
        return 0

    api = SimpleNamespace(
        NotifyUnicastIpAddressChange=register, CancelMibChangeNotify2=Mock(return_value=0)
    )
    return api, callbacks


def test_windows_callback_uses_no_row_and_is_removed_once(monkeypatch):
    from acp_gateway.connectors import network_change as changes

    api, callbacks = fake_api()
    source = changes.unicast(api, lambda fn: fn)
    assert source.latest is None
    monkeypatch.setattr(changes, "monotonic", lambda: 18.5)
    callbacks[0](None, None, 3)  # Initial notification, not a change.
    assert source.latest is None
    callbacks[0](None, object(), 1)
    assert source.latest == 18.5
    source.close()
    source.close()
    api.CancelMibChangeNotify2.assert_called_once()
    assert api.CancelMibChangeNotify2.call_args.args[0].value == 42


def test_failed_windows_registration_is_inert_and_failed_cleanup_stays_safe(monkeypatch):
    from acp_gateway.connectors import network_change as changes

    api, callbacks = fake_api()
    api.NotifyUnicastIpAddressChange = Mock(return_value=5)
    with pytest.raises(OSError):
        changes.unicast(api, lambda fn: fn)
    assert not callbacks and not api.CancelMibChangeNotify2.called
    api, callbacks = fake_api()
    # Do not let a failed cancellation free a live callback pointer.
    monkeypatch.setattr(changes, "_retained", [])
    source = changes.unicast(api, lambda fn: fn)
    api.CancelMibChangeNotify2.return_value = 5
    with pytest.raises(OSError):
        source.close()
    assert changes._retained == callbacks
    with pytest.raises(OSError):
        changes.unicast(api, lambda fn: fn)
    assert len(callbacks) == 1


def test_native_apis_are_optional_until_needed(monkeypatch):
    import runpy
    import sys

    from acp_gateway.connectors import mesh_adaptive, network_change

    # Import the two modules afresh with no dynamic loader. The reconnect
    # timer and static route order are available even without IP Helper.
    monkeypatch.setitem(sys.modules, "ctypes", None)
    for module in (network_change, mesh_adaptive):
        runpy.run_path(module.__file__)
    windows = SimpleNamespace(platform="win32")
    monkeypatch.setattr(network_change, "sys", windows)
    monkeypatch.setattr(mesh_adaptive, "sys", windows)
    assert network_change.listen() is None
    assert mesh_adaptive.awake() is None
