"""Short-lived LAN reachability hints for a pair with a separate discovery key.

Both packets are exactly 52 bytes: versioned type, random challenge, HMAC.
Addresses and pins are implicit authenticated inputs, never packet fields.
Only the existing pinned TLS handshake can identify an actual connector.
"""

from __future__ import annotations

import hmac
import secrets
from collections import deque
from ipaddress import IPv4Address

from acp_gateway.connectors import offline_clock
from acp_gateway.connectors.mesh_lan_keys import Pair

_QUERY = b"ACQ1"
_REPLY = b"ACR1"
PACKET_SIZE = 52
_WINDOW_NS = 4 * offline_clock.NS


def _endpoint(source):
    return IPv4Address(source[0]).packed + source[1].to_bytes(2, "big")


def _request_tag(key, sender, target, header, source, port):
    # Fixed widths. The receiver reconstructs both addresses from local state
    # and from the datagram source. The sender cannot advertise a destination.
    message = header + sender + target + _endpoint(source) + port.to_bytes(2, "big")
    return hmac.digest(key, message, "sha256")


def query(pair: Pair, source, port: int) -> bytes:
    header = _QUERY + secrets.token_bytes(16)
    return header + _request_tag(pair.secret, pair.local, pair.remote, header, source, port)


def _answer(key, target, sender, request, source):
    header = _REPLY + request[4:20]
    message = header + target + sender + request[20:] + _endpoint(source)
    return header + hmac.digest(key, message, "sha256")


def reply(pair: Pair, request: bytes, source) -> bytes:
    return _answer(pair.secret, pair.remote, pair.local, request, source)


def verified(pair: Pair, request: bytes, response: bytes, source) -> bool:
    return (
        len(response) == PACKET_SIZE
        and hmac.compare_digest(
            response, _answer(pair.secret, pair.local, pair.remote, request, source)
        )
        and pair.current()
    )


class Rate:
    """Single-event-loop, rolling one-second local budget."""

    def __init__(self, limit):
        self.limit = limit
        self._events = deque()

    def take(self, now):
        while self._events and self._events[0] <= now - 1:
            self._events.popleft()
        if len(self._events) >= self.limit:
            return False
        self._events.append(now)
        return True


def _expire(entries, now):
    for key in [key for key, until in entries.items() if until <= now]:
        del entries[key]


class Gate:
    """Bound verification and replies. Remember only recent authenticated contacts."""

    def __init__(self, pairs: dict[str, Pair], port: int):
        self.pairs = pairs
        self.port = port
        self._attempts = Rate(32)
        self._answers = Rate(8)
        self._seen = {}
        self._contacts = deque(maxlen=32)
        self._last_ns = 0

    def receive(self, data, source, links, now):
        if (
            len(data) != PACKET_SIZE
            or not data.startswith(_QUERY)
            or not 1024 <= source[1] <= 65535
            or not self._attempts.take(now)
        ):
            return None
        link = next((item for item in links if item.allows(source[0])), None)
        if link is None:
            return None
        _expire(self._seen, now)
        if data in self._seen or len(self._seen) >= 256:
            return None
        for peer, pair in self.pairs.items():
            tag = _request_tag(pair.secret, pair.remote, pair.local, data[:20], source, self.port)
            if hmac.compare_digest(tag, data[20:]):
                if not pair.current() or not self._answers.take(now):
                    return None
                self._seen[data] = now + 30
                return peer, link
        return None

    def advance(self, now_ns):
        """Expire every answer on each observation, even for an unrelated peer."""
        previous, self._last_ns = self._last_ns, now_ns
        if now_ns < previous:
            self._contacts.clear()
            return False
        while self._contacts and self._contacts[0][3] <= now_ns:
            self._contacts.popleft()
        return True

    def sent(self, peer, remote, link, started_ns):
        # Eight replies per second with at most four seconds of validity.
        if self.advance(started_ns):
            self._contacts.append((peer, remote, link, started_ns + _WINDOW_NS))

    def allowed(self, peer, remote, local, tick):
        """Consume exactly one response after the client's pinned TLS handshake."""
        if not self.advance(tick()):
            return False
        for contact in self._contacts:
            name, host, link, until = contact
            if (name, host, link.host) != (peer, remote, local):
                continue
            self._contacts.remove(contact)
            # Rechecking local consent can involve the filesystem.
            current = self.pairs[peer].current()
            checked = tick()
            return self.advance(checked) and current and checked < until
        return False

    def retain(self, active):
        self._contacts = deque((c for c in self._contacts if c[2] in active), maxlen=32)
