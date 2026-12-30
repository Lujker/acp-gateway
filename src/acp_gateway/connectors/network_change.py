"""Passive host notifications while reconnecting. Never retain addresses or peer data."""

from __future__ import annotations

import asyncio
import socket
import sys
from time import monotonic

# A native callback must remain alive if the OS failed to unregister it.
# Disable further registration in that exceptional case.
_retained = []
_LINK_AND_ADDRESSES = 0x1 | 0x10 | 0x100  # RTMGRP_LINK, IPv4 and IPv6 IFADDR


class Changes:
    latest: float | None = None

    def __init__(self, stop):
        self._stop = stop

    def close(self):
        stop, self._stop = self._stop, None
        if stop is not None:
            stop()


def netlink(sock, loop):
    """Subscribe only to local kernel notifications. No request or address dump."""
    fd = sock.fileno()

    def stop():
        try:
            loop.remove_reader(fd)
        finally:
            sock.close()

    source = Changes(stop)

    def receive():
        if sock.fileno() < 0:
            return
        try:
            # Keep each callback bounded even during a flood. Discard the body.
            for _ in range(32):
                _, (pid, groups) = sock.recvfrom(1)
                if pid == 0 and groups & _LINK_AND_ADDRESSES:
                    source.latest = monotonic()
        except BlockingIOError:
            pass
        except OSError:
            source.close()

    try:
        sock.setblocking(False)
        sock.bind((0, _LINK_AND_ADDRESSES))
        loop.add_reader(fd, receive)
    except BaseException:
        sock.close()
        raise
    return source


def unicast(api, callback_type):
    """Subscribe to Windows IP Helper for both address families."""
    import ctypes

    if _retained:
        raise OSError("address notifications disabled after cleanup failure")
    handle = ctypes.c_void_p()

    def changed(_context, _row, kind):
        # Runs on a foreign thread. Ignore MibInitialNotification, never
        # dereference the ephemeral row and never wait for the event loop.
        if kind in (0, 1, 2):
            source.latest = monotonic()

    callback = callback_type(changed)

    def stop():
        # Keep a strong reference until cancellation completes. WinDLL
        # releases the GIL so an in-progress callback can finish.
        try:
            if api.CancelMibChangeNotify2(handle):
                raise OSError("cannot cancel address notifications")
        except BaseException:
            _retained.append(callback)
            raise

    source = Changes(stop)
    if api.NotifyUnicastIpAddressChange(0, callback, None, False, ctypes.byref(handle)):
        raise OSError("address notifications unavailable")
    return source


def listen():
    if sys.platform == "linux":
        loop = asyncio.get_running_loop()
        return netlink(
            socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE), loop
        )
    if sys.platform == "win32":
        try:
            import ctypes
        except ImportError:
            return None

        ptr = ctypes.c_void_p
        callback = ctypes.WINFUNCTYPE(None, ptr, ptr, ctypes.c_int)
        api = ctypes.WinDLL("iphlpapi.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        api.NotifyUnicastIpAddressChange.restype = ctypes.c_uint32
        api.NotifyUnicastIpAddressChange.argtypes = (
            ctypes.c_ushort,
            callback,
            ptr,
            ctypes.c_ubyte,
            ctypes.POINTER(ptr),
        )
        api.CancelMibChangeNotify2.restype = ctypes.c_uint32
        api.CancelMibChangeNotify2.argtypes = (ptr,)
        return unicast(api, callback)
    return None
