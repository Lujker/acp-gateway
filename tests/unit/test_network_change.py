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


async def test_lan_notice_flood_from_worker_queues_once_then_rearms(monkeypatch):
    import asyncio

    from acp_gateway.connectors import network_change as changes

    api, callbacks = fake_api()
    source = changes.unicast(api, lambda fn: fn)
    monkeypatch.setattr(changes, "listen", lambda: source)
    refresh = changes.LocalRefresh()
    dispatch = Mock(wraps=refresh._loop.call_soon_threadsafe)
    monkeypatch.setattr(refresh._loop, "call_soon_threadsafe", dispatch)

    def storm():
        for index in range(5000):
            callbacks[0](None, object(), index % 3)

    def count():
        return sum(call.args[0] == refresh._event.set for call in dispatch.call_args_list)

    try:
        callbacks[0](None, object(), 3)
        assert count() == 0
        for expected in [1, 2]:
            await asyncio.to_thread(storm)
            await asyncio.wait_for(refresh.wait(4), 1)
            assert count() == expected
        # Both quick updates used. A shorter ordinary interval must still
        # take precedence over the next early slot.
        await asyncio.to_thread(storm)
        async with asyncio.timeout(1):
            await refresh.wait(0.01)
        assert count() == 3 and not refresh._event.is_set()
    finally:
        refresh.close()
    original = source.latest
    await asyncio.to_thread(storm)
    assert source.latest == original and count() == 3
    api.CancelMibChangeNotify2.assert_called_once()


async def test_lan_notice_netlink_queued_at_registration_and_source_loss(monkeypatch):
    import asyncio

    from acp_gateway.connectors import network_change as changes

    sock, loop = FakeNetlink(), Mock()
    source = changes.netlink(sock, loop)
    _, receive = loop.add_reader.call_args.args
    sock.items.extend([(2, 1), (0, 0), (0, 0x10)])
    receive()
    monkeypatch.setattr(changes, "listen", lambda: source)
    refresh = changes.LocalRefresh()
    try:
        await asyncio.wait_for(refresh.wait(4), 1)
        assert not refresh._event.is_set()
        sock.items.extend([(2, 0x10), (0, 0), OSError("gone")])
        receive()
        assert sock.closed
        async with asyncio.timeout(1):
            await refresh.wait(0.01)
        assert len(refresh._recent) == 1
    finally:
        refresh.close()
    loop.remove_reader.assert_called_once_with(34)


@pytest.mark.parametrize(
    "error", [None, RuntimeError, OSError, NotImplementedError, AttributeError]
)
async def test_lan_notice_optional_subscription_keeps_timer(monkeypatch, error):
    from unittest.mock import AsyncMock

    from acp_gateway.connectors import network_change as changes

    subscribe = Mock(return_value=None, side_effect=error)
    monkeypatch.setattr(changes, "listen", subscribe)
    sleep = AsyncMock()
    monkeypatch.setattr(changes.asyncio, "sleep", sleep)
    refresh = changes.LocalRefresh()
    await refresh.wait(4)
    await refresh.wait(4)
    refresh.close()
    subscribe.assert_called_once_with()
    assert [call.args for call in sleep.await_args_list] == [(4,), (4,)]


async def test_lan_notice_failure_to_cancel_detaches_loop(monkeypatch):
    import asyncio
    import weakref

    from acp_gateway.connectors import network_change as changes

    monkeypatch.setattr(changes, "_retained", [])
    api, callbacks = fake_api()
    source = changes.unicast(api, lambda fn: fn)
    api.CancelMibChangeNotify2.return_value = 5
    monkeypatch.setattr(changes, "listen", lambda: source)
    refresh = changes.LocalRefresh()
    link = weakref.ref(refresh)
    refresh.close()
    refresh.close()
    del refresh
    await asyncio.to_thread(callbacks[0], None, None, 2)
    assert link() is None and source.latest is None
    assert changes._retained == callbacks
    api.CancelMibChangeNotify2.assert_called_once()


async def test_lan_notice_limits_repeated_early_refreshes(monkeypatch):
    from acp_gateway.connectors import network_change as changes

    monkeypatch.setattr(changes, "listen", lambda: None)
    refresh = changes.LocalRefresh()
    # Removal and replacement each get an early turn. A third event
    # immediately afterwards is held until the oldest slot expires.
    assert refresh._due(10) == pytest.approx(10.05)
    refresh._recent.append(10.05)
    assert refresh._due(10.1) == pytest.approx(10.15)
    refresh._recent.append(10.15)
    assert refresh._due(10.2) == pytest.approx(12.05)
    refresh._recent.append(12.05)
    assert refresh._due(12.06) == pytest.approx(12.15)
    assert refresh._due(16) == pytest.approx(16.05)
    refresh.close()
