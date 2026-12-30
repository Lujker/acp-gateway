"""On-demand discovery for explicitly trusted mesh neighbors on local IPv4 links.

No periodic announcements. A fresh query is required before each TCP connection.
Failed TLS or path authorization never triggers an alternate address attempt.
"""

from __future__ import annotations

import asyncio
import errno
import socket
from dataclasses import dataclass
from time import monotonic

from acp_gateway.connectors import network_change, offline_clock
from acp_gateway.connectors.mesh_lan_keys import Pair, load_pairs
from acp_gateway.connectors.mesh_lan_links import INVENTORY_NS, Link, LinkInventory, links
from acp_gateway.connectors.mesh_lan_protocol import Gate, Rate, query, reply, verified
from acp_gateway.log import get_logger

_GROUP = "239.255.87.68"
_REFRESH = 4
_WINDOW_NS = 200_000_000
_MAX_AGE_NS = 2 * offline_clock.NS


class _LocalTimingError(ValueError):
    """No usable elapsed clock or a stale local observation."""


def _tick():
    # Keep one suspend-aware domain for all reachability lifetimes. Packet
    # budgets and duplicate suppression still use the original monotonic clock.
    try:
        return offline_clock.tick()
    except ValueError:
        raise _LocalTimingError from None


class _Timeline:
    """Every observation on one discovery loop counts, including inventory reads."""

    def __init__(self):
        self._last = 0
        self.epoch = 0

    def read(self):
        try:
            now = _tick()
            if now < self._last:
                raise _LocalTimingError
        except _LocalTimingError:
            self._last = 0
            self.epoch += 1
            raise
        self._last = now
        return now


class _LookupClock:
    """A fresh lookup can recover, but never revive a previous observation."""

    def __init__(self, timeline=None):
        self._timeline = timeline or _Timeline()
        self.epoch = self._timeline.epoch

    def read(self):
        if self.epoch != self._timeline.epoch:
            raise _LocalTimingError
        return self._timeline.read()

    def recent(self, start, limit):
        now = self.read()
        if not 0 <= now - start < limit:
            raise _LocalTimingError
        return now


@dataclass(frozen=True)
class Candidate:
    link: Link
    host: str
    latency: float
    observed_ns: int


def _destination(port):
    return _GROUP, port


def _sender(link):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        sock.bind((link.host, 0))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(link.host))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, 1)
        return sock
    except BaseException:
        sock.close()
        raise


def _join(sock, active):
    joined = set()
    group = socket.inet_aton(_GROUP)
    for link in active:
        membership = group + socket.inet_aton(link.host)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        except OSError:
            continue
        joined.add(link)
    return joined


class _NoMembership(OSError):
    """Distinguish a failed multicast join from an unavailable UDP socket."""


def _open_reason(protocol, error):
    # asyncio may wrap an OSError with only its errno. Winsock can also
    # report access denied for an exclusive bind. Never guess its owner.
    code = getattr(error, "winerror", None) or error.errno
    if code in (errno.EADDRINUSE, 10048):
        return f"{protocol}-in-use"
    if code in (errno.EACCES, errno.EPERM, 10013):
        return f"{protocol}-denied"
    return f"{protocol}-open-failed"


def _listen(active, port):
    # IPv4 multicast membership selects an interface. The wildcard UDP socket
    # never accepts TCP, advertises a name, or replies to an unverified source.
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("", port))
        joined = _join(sock, active)
        if not joined:
            raise _NoMembership("no available multicast interface")
        return sock, joined
    except BaseException:
        sock.close()
        raise


async def _discover(link: Link, pair: Pair, port: int, clock: _LookupClock) -> Candidate | None:
    loop = asyncio.get_running_loop()
    sent = False
    opened = clock.read()
    try:
        with _sender(link) as sock:
            for _ in range(2):
                if not pair.current():
                    return None
                packet = query(pair, sock.getsockname(), port)
                # Never reuse the same UDP socket for a retry after a long pause.
                start = clock.recent(opened, _MAX_AGE_NS)
                try:
                    async with asyncio.timeout(_WINDOW_NS / offline_clock.NS):
                        await loop.sock_sendto(sock, packet, _destination(port))
                        sent = True
                        for _ in range(16):
                            response, source = await loop.sock_recvfrom(sock, 65535)
                            if link.allows(source[0]) and verified(pair, packet, response, source):
                                now = clock.recent(start, _MAX_AGE_NS)
                                if now - start >= _WINDOW_NS:
                                    # Ignore a late reply, but keep the second
                                    # independent challenge on a recent socket.
                                    break
                                return Candidate(
                                    link,
                                    source[0],
                                    (now - start) / offline_clock.NS,
                                    now,
                                )
                except TimeoutError:
                    continue
    except OSError:
        if not sent:
            raise
    if not sent:
        raise OSError("no local discovery query sent")
    return None


async def _tcp(choice: Candidate, port: int):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_TTL, 1)
        sock.bind((choice.link.host, 0))
        async with asyncio.timeout(0.35):
            await asyncio.get_running_loop().sock_connect(sock, (choice.host, port))
        return sock
    except BaseException:
        sock.close()
        raise


class Discovery:
    def __init__(self, interfaces, pairs, incoming, *, grouped=()):
        self.timeline = _Timeline()
        self.inventory = LinkInventory(lambda: links(interfaces), self.timeline.read)
        self._grouped = frozenset(grouped)
        self.pairs = pairs
        self.incoming = {name: pairs[name] for name in incoming if name in pairs}
        self._budget = Rate(8)
        # No packet budget or no usable local interface tells us nothing
        # about a particular peer. The local ordering policy can detect this.
        self.skipped = 0

    @classmethod
    def from_settings(cls, settings, identity, node, contexts, *, group_source=None):
        incoming, _ = settings.neighbors(node)
        wanted = settings.lan_peers(node)
        grouped = settings.group_pairs(node)
        ordinary = wanted - grouped.keys()
        pairs = load_pairs(identity, ordinary, contexts) if ordinary else {}
        if group_source is not None:
            pairs.update(group_source.load_pairs(identity, contexts, grouped))
        # Revoking discovery must leave the direct dispatcher route available.
        for name in sorted(wanted - pairs.keys()):
            get_logger(__name__).warning("LAN discovery key unavailable", neighbor=name)
        return cls(settings.lan_interfaces, pairs, incoming & wanted, grouped=grouped)

    def require(self, peer):
        pair = self.pairs.get(peer)
        if pair is None or not pair.current():
            if peer in self._grouped:
                from acp_gateway.connectors.mesh import LocalGroupInactive

                raise LocalGroupInactive("local discovery group is no longer active")
            raise ValueError("LAN discovery permission missing, expired or changed")
        return pair

    async def _candidate(self, link, pair, port, clock):
        try:
            return await _discover(link, pair, port, clock)
        except (OSError, _LocalTimingError):
            # A local socket or timing failure says nothing about the neighbor.
            self.skipped += 1
            return None

    async def connect(self, peer, port):
        pair = self.require(peer)
        if not self._budget.take(monotonic()):
            self.skipped += 1
            raise OSError("LAN discovery busy")
        clock = _LookupClock(self.timeline)
        local = await self.inventory.current()
        if not local or clock.epoch != self.timeline.epoch:
            self.skipped += 1
            raise OSError("no confirmed LAN interface")
        # Start every permitted lookup together. Only equal costs need to
        # wait for one another, including a potentially faster second reply.
        tiers = {}
        selected = None
        try:
            try:
                for item in local:
                    group = tiers.setdefault(item.cost, [])
                    group.append(asyncio.create_task(self._candidate(item, pair, port, clock)))
                for cost in sorted(tiers):
                    candidates = await asyncio.gather(*tiers[cost])
                    del tiers[cost]
                    self.require(peer)
                    selected = await self._dial(peer, port, candidates, clock)
                    if selected is not None:
                        break
            finally:
                # A higher-cost lookup can still rescue a failed TCP dial.
                # Stop it only after success, cancellation or a fatal error.
                pending = [task for group in tiers.values() for task in group]
                if pending:
                    cancelled = {task for task in pending if task.cancel()}
                    outcomes = await asyncio.gather(*pending, return_exceptions=True)

            if selected is None:
                self.require(peer)
                raise OSError("LAN peer unavailable")
            choice, sock = selected
            if pending:
                for task, result in zip(pending, outcomes, strict=True):
                    if task in cancelled and isinstance(result, asyncio.CancelledError):
                        continue
                    if isinstance(result, BaseException):
                        raise result
                # Draining the other sockets yielded control. The address and
                # local consent must still hold before handing the stream to TLS.
                if not await self._current(peer, choice, clock):
                    raise OSError("LAN peer unavailable")
            return sock
        except BaseException:
            if selected is not None:
                selected[1].close()
            raise

    async def _current(self, peer, choice, clock):
        active = await self.inventory.current()
        self.require(peer)
        try:
            clock.recent(choice.observed_ns, _MAX_AGE_NS)
            if choice.link in (active or ()):
                return True
        except _LocalTimingError:
            pass
        self.skipped += 1
        return False

    async def _dial(self, peer, port, candidates, clock):
        for choice in sorted((c for c in candidates if c is not None), key=lambda c: c.latency):
            if not choice.link.allows(choice.host) or not await self._current(peer, choice, clock):
                continue
            try:
                sock = await _tcp(choice, port)
            except PermissionError:
                self.skipped += 1
                continue
            except OSError:
                continue
            try:
                if await self._current(peer, choice, clock):
                    return choice, sock
            except BaseException:
                sock.close()
                raise
            sock.close()
        return None


class Responder:
    """One listener per approved local address, gated by its owning service."""

    def __init__(self, discovery: Discovery, port, start_server, ready):
        self.discovery = discovery
        self.port = port
        self.gate = Gate(discovery.incoming, port)
        self._clock = _LookupClock(discovery.timeline)
        self._checking = None
        self._start = start_server
        self._ready = ready
        self._servers = {}
        self._members = set()
        self._udp = None
        self._reader = None
        self._watcher = None
        self._changes = None
        self._streams = {}
        self._confirmed = False
        self._reported = set()

    def _pause(self):
        self._confirmed = False
        self.gate.retain(())

    def _admission_tick(self):
        # The loop timer need not advance during sleep. Check the pending
        # read here as well, including after any synchronous consent check.
        try:
            if self._checking is None:
                return self._clock.read()
            return self._clock.recent(self._checking, INVENTORY_NS)
        except _LocalTimingError:
            self._pause()
            raise

    @property
    def listening(self):
        if not self._confirmed or not self._members or not self._reader or self._reader.done():
            return False
        try:
            self._admission_tick()
        except _LocalTimingError:
            return False
        return True

    def admit(self, peer, writer):
        local = writer.get_extra_info("sockname")[0]
        remote = writer.get_extra_info("peername")[0]
        return self.admit_from(peer, remote, local)

    def admit_from(self, peer, remote, local):
        try:
            if not self._confirmed or not self.gate.allowed(
                peer, remote, local, self._admission_tick
            ):
                return False
        except _LocalTimingError:
            return False
        for link in self._servers:
            if link.host == local and link.allows(remote):
                self._streams[asyncio.current_task()] = peer, link
                return True
        return False

    def forget(self):
        self._streams.pop(asyncio.current_task(), None)

    async def _respond(self):
        loop = asyncio.get_running_loop()
        packets = Rate(64)
        while True:
            try:
                data, source = await loop.sock_recvfrom(self._udp, 65535)
            except OSError:
                self._issue("udp-read-failed")
                return
            now = monotonic()
            if not packets.take(now):
                # Yield even if the kernel queue is continuously readable.
                await asyncio.sleep(0.035)
                continue
            if not self._confirmed:
                continue
            try:
                received = self._admission_tick()
                if not self.gate.advance(received) or not self._ready():
                    continue
                match = self.gate.receive(data, source, self._members, now)
                if match is None:
                    continue
                peer, link = match
                with _sender(link) as sock:
                    response = reply(self.discovery.require(peer), data, sock.getsockname())
                    # Start before sendto so a pause in the system call cannot
                    # make an old response look new when the system wakes.
                    started = self._admission_tick()
                    if not self.gate.advance(started) or started - received >= _WINDOW_NS:
                        # One slow request cannot invalidate other recent answers.
                        continue
                    if sock.sendto(response, source) == len(response):
                        self.gate.sent(peer, source[0], link, started)
            except (OSError, ValueError):
                continue

    async def _stop_udp(self):
        if self._reader:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
            self._reader = None
        if self._udp:
            self._udp.close()
            self._udp = None
        self._members.clear()

    def _issue(self, reason, *, partial=False):
        # Report each fixed code once per continuous outage. Even alternating
        # OS errors cannot introduce unbounded state or private socket details.
        key = reason, partial
        if key in self._reported:
            return
        self._reported.add(key)
        log = get_logger(__name__)
        if reason in ("no-current-pair", "no-matching-interface"):
            log.info("LAN discovery waiting", reason=reason)
        else:
            log.warning("LAN discovery listener issue", reason=reason, partial=partial)

    def _status(self, issues, *, continued=False):
        if self._members and self._members != self._servers.keys():
            issues.add("multicast-partial")
        for reason in sorted(issues):
            self._issue(reason, partial=self.listening)
        # A newly started reader might exit on the first receive. Wait for
        # a refresh with this same reader healthy on all current links.
        if continued and not issues and self._reported and self.listening:
            get_logger(__name__).info("LAN discovery listener restored")
            self._reported.clear()

    async def _refresh(self):
        if self._clock.epoch != self.discovery.timeline.epoch:
            self._pause()
            self._clock = _LookupClock(self.discovery.timeline)
        try:
            self._checking = self._clock.read()
            active = await self.discovery.inventory.current()
            self._clock.recent(self._checking, INVENTORY_NS)
        except _LocalTimingError:
            active = None
        except BaseException:
            self._pause()
            raise
        finally:
            self._checking = None
        for task, (peer, link) in list(self._streams.items()):
            pair = self.discovery.incoming[peer]
            if active is not None and link not in active:
                task.cancel()
            elif not pair.current():
                from acp_gateway.connectors.mesh_group_lan import holding

                if not holding(pair):
                    task.cancel()
        self._confirmed = active is not None
        if active is None:
            self.gate.retain(())
            self._issue("inventory-unavailable")
            return
        issues = set()
        if not any(pair.current() for pair in self.discovery.incoming.values()):
            active = []
            issues.add("no-current-pair")
        elif not active:
            issues.add("no-matching-interface")
        self.gate.retain(active)
        previous = set(self._servers)
        for link in self._servers.keys() - set(active):
            self._servers.pop(link).close()
        for link in active:
            if link not in self._servers:
                try:
                    self._servers[link] = await self._start(link.host)
                except OSError as exc:
                    issues.add(_open_reason("tcp", exc))
        if previous == self._servers.keys() and self._reader and not self._reader.done():
            # A failed bind or join on a second interface must not invalidate
            # authenticated responses in flight on a healthy one.
            missing = previous - self._members
            if missing:
                self._members.update(_join(self._udp, missing))
            self._status(issues, continued=True)
            return
        await self._stop_udp()
        self.gate.retain(self._servers)
        if self._servers:
            try:
                self._udp, self._members = _listen(tuple(self._servers), self.port)
            except _NoMembership:
                issues.add("multicast-unavailable")
            except OSError as exc:
                issues.add(_open_reason("udp", exc))
            else:
                self._reader = asyncio.create_task(self._respond())
        self._status(issues)

    async def _watch(self):
        try:
            while True:
                await self._changes.wait(_REFRESH)
                await self._refresh()
        finally:
            self._changes.close()

    async def start(self):
        # Subscribe before the first snapshot so a move during startup
        # cannot leave the listener on an old address for a full interval.
        self._changes = network_change.LocalRefresh()
        try:
            await self._refresh()
            self._watcher = asyncio.create_task(self._watch())
        except BaseException:
            self._changes.close()
            raise

    async def close(self):
        if self._changes is not None:
            self._changes.close()  # The watcher may not have run yet.
        self._pause()
        if self._watcher:
            self._watcher.cancel()
            await asyncio.gather(self._watcher, return_exceptions=True)
        await self._stop_udp()
        for server in self._servers.values():
            server.close()
        for task in list(self._streams):
            task.cancel()
        self._servers.clear()
