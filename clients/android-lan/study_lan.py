"""Sample the Android client's portable JVM code against a disposable loopback PC.

Only SHOW, never task execution. Two matched series with six artificial cases
each. The desktop observes all stages on one clock, including JVM pipe overhead.
"""

import argparse
import asyncio
import json
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace

import pytest
from check_link import ROOT, compile_device, require
from check_recovery import LocalPhone

from acp_gateway.connectors import mesh_lan_protocol, offline_access, offline_share

ORDER = ("read", "second-query", "no-discovery", "before-tls", "no-reply", "same-id")
MS = 1_000_000


@dataclass
class Observation:
    case: str
    start: int = field(default_factory=perf_counter_ns)
    stages: list[int] = field(default_factory=list)
    incoming: list[int] = field(default_factory=list)
    outgoing: list[int] = field(default_factory=list)
    frames: list[int] = field(default_factory=list)
    discarded: int = 0
    request: int | None = None
    answer: int | None = None

    def stamp(self):
        self.stages.append((perf_counter_ns() - self.start) // MS)

    def verify(self, window):
        success = self.case in ("read", "second-query", "same-id")
        contact = self.case != "no-discovery"
        connected = contact and self.case != "before-tls"
        queries = 2 if self.case in ("second-query", "no-discovery") else 1
        require(
            self.incoming == [mesh_lan_protocol.PACKET_SIZE] * queries,
            "Unexpected discovery queries",
        )
        require(
            self.outgoing == [mesh_lan_protocol.PACKET_SIZE] * int(contact),
            "Unexpected discovery replies",
        )
        expected = [16, offline_access.REQUEST_SIZE] if connected else []
        if success:
            expected.append(offline_access.RESPONSE_SIZE)
        require(self.frames == expected, "Unexpected application frames")
        require(self.discarded == int(self.case == "no-reply"), "Missing simulated answer loss")
        require(len(self.stages) == sum((contact, connected, success)), "Inconsistent stages")
        require(
            self.stages == sorted(self.stages) and all(t >= 0 for t in self.stages), "Bad clock"
        )
        return [t for t in self.stages if t < window]

    def client(self, text):
        # Clocks have different origins. Compare the observed prefix and both
        # byte counts, never infer what the client saw from the PC totals.
        try:
            queries, contact, connected, reply, sent, read = map(int, text.split())
        except ValueError:
            raise AssertionError("Missing client timings or byte counts") from None
        values = [contact, connected, reply]
        n = len(self.stages)
        elapsed = values[:n]
        require(queries == len(self.incoming), "Client discovery count mismatch")
        require(values[n:] == [-1] * (3 - n), "Unexpected client checkpoint")
        require(
            elapsed == sorted(elapsed) and all(0 <= ms < 14000 for ms in elapsed),
            "Inconsistent client time",
        )
        # On this fixture the client sends the second TLS frame (the request).
        # The PC sends the challenge, then the reply if it was not dropped.
        require(sent == sum(self.incoming) + sum(self.frames[1::2]), "Client send mismatch")
        require(read == sum(self.outgoing) + sum(self.frames[::2]), "Client receive mismatch")
        return elapsed, sent, read

    @property
    def volume(self):
        return sum(self.incoming) + sum(self.outgoing) + sum(self.frames)


async def _until(limit):
    # The event loop may wake early on systems with a coarser scheduler clock.
    while (left := limit - perf_counter_ns()) > 0:
        await asyncio.sleep(max(0.001, left / (MS * 1000)))


class Recorder:
    """Observe only this fixture's PC listener. No packet contents retained."""

    def __init__(self):
        self.current = None
        self.outside = 0

    def install(self, patch, listener):
        gate = listener.lan.gate
        receive, sent, streams = gate.receive, gate.sent, offline_share._streams

        def question(data, *args):
            run = self.current
            if run is None:
                self.outside += len(data)
                return None
            run.incoming.append(len(data))
            if run.case == "no-discovery" or (
                run.case == "second-query" and len(run.incoming) == 1
            ):
                return None
            return receive(data, *args)

        def answer(*args):
            # The responder calls sent() only after sendto() sends a complete reply.
            if self.current is not None:
                self.current.outgoing.append(mesh_lan_protocol.PACKET_SIZE)
            else:
                self.outside += mesh_lan_protocol.PACKET_SIZE
            return sent(*args)

        async def open_streams(conn, context):
            run = self.current
            if run is None:
                self.outside += 1
                conn.close()
                raise ConnectionError
            # A fresh discovery reply was consumed and this TCP peer was admitted.
            run.stamp()
            if run.case == "before-tls":
                conn.close()
                raise ConnectionError
            reader, writer = await streams(conn, context)

            async def read(size):
                data = await reader.readexactly(size)
                run.request = perf_counter_ns()
                run.frames.append(len(data))
                return data

            def write(data):
                if len(data) == offline_access.RESPONSE_SIZE:
                    run.answer = perf_counter_ns()
                if len(data) == offline_access.RESPONSE_SIZE and run.case == "no-reply":
                    run.discarded += 1
                    writer.transport.abort()
                    return
                # The first write is the challenge, after TLS and peer checks.
                if not run.frames:
                    run.stamp()
                writer.write(data)
                run.frames.append(len(data))

            return SimpleNamespace(readexactly=read), SimpleNamespace(
                write=write,
                drain=writer.drain,
                transport=writer.transport,
                close=writer.close,
                wait_closed=writer.wait_closed,
                get_extra_info=writer.get_extra_info,
            )

        patch.setattr(gate, "receive", question)
        patch.setattr(gate, "sent", answer)
        patch.setattr(offline_share, "_streams", open_streams)

    async def observe(self, line, task, case, window):
        run = Observation(case)
        self.current = run
        try:
            actual = await line("SHOW " + task)
            text = task + " PREPARED 0 0 0 settled "
            if case in ("read", "second-query", "same-id"):
                require(actual == text + "fresh", "Client did not confirm the original report")
                run.stamp()
            else:
                require(actual == "interrupted " + text + "cached", "Lost contact appeared fresh")
        finally:
            self.current = None
        events = run.verify(window)
        client, sent, read = run.client(await line("TIMING"))
        volume = run.volume
        processing = None
        if run.answer is not None and run.request is not None:
            processing = round((run.answer - run.request) / MS, 2)
        print(
            case,
            "stages_ms",
            events,
            "app_bytes",
            volume,
            "pc_ms",
            processing,
            "client_ms",
            client,
            "client_sent",
            sent,
            "client_read",
            read,
            flush=True,
        )
        await _until(run.start + window * MS)
        return events, volume

    async def paired(self, line, task, number, window):
        names = ("idle", "trial") if number == 1 else ("trial", "idle")
        record = {
            "number": number,
            "order": names[0] + "-first",
            "reason": "none",
            "setup": "matched",
            "recovery": "not-tried",
            "events": [],
        }
        for phase in names:
            start = perf_counter_ns()
            traffic = 0
            if phase == "trial":
                for case in ORDER:
                    marks, volume = await self.observe(line, task, case, window)
                    record["events"].append(marks)
                    traffic += volume
            else:
                await _until(start + window * len(ORDER) * MS)
            duration = (perf_counter_ns() - start) // MS
            require(self.outside == 0, "Activity outside a test window")
            record[phase] = {
                "ms": duration,
                "phone": None,
                "peer": None,
                "bytes": traffic,
                "meter_ms": {"phone": None, "peer": None, "traffic": duration},
            }
        return record


def series(window):
    if sys.platform not in ("win32", "linux"):
        raise ValueError("This study compares desktop Windows and Linux only.")
    return {
        "schema": 2,
        "evidence": "jvm-loopback",
        "pair": "android-windows" if sys.platform == "win32" else "android-linux",
        "link": "lan",
        "role": "client",
        "state": "foreground",
        "lan": "shared",
        "meters": {"phone": "unknown", "peer": "unknown", "traffic": "app"},
        "plan": {
            "runs": 2,
            "windows": len(ORDER),
            "window_ms": window,
            "slack_ms": 250,
            "phone_mw": None,
            "peer_mw": None,
            "bytes_per_second": None,
        },
        "runs": [],
    }


async def collect(root, command, window):
    data = series(window)
    with pytest.MonkeyPatch.context() as patch:
        pc = LocalPhone(root, command, patch)
        task = pc.prepare()
        watch = Recorder()
        async with pc.process() as line:
            await pc.pair(line)
            grant = pc.grant(task)
            require(grant.permissions == {"show"}, "Expected a read-only grant")
            async with pc.serve(grant) as listener:
                watch.install(patch, listener)
                for number in (1, 2):
                    data["runs"].append(await watch.paired(line, task, number, window))
        pc.closed()
        require(not pc.reads, "A task ran during the measurement")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--jars", type=Path, required=True, help="Directory with the three BC 1.87 jars"
    )
    parser.add_argument("--out", type=Path, required=True, help="New private JSON file")
    parser.add_argument(
        "--window-ms", type=int, default=2000, help="Window size from 1000 to 4000 ms"
    )
    args = parser.parse_args()
    if not 1000 <= args.window_ms <= 4000:
        parser.error("Choose a window from 1000 to 4000 ms")
    if args.out.exists():
        parser.error("Choose a new output file")
    sys.path.insert(0, str(ROOT.parents[1] / "tests"))
    sys.path.insert(0, str(ROOT.parents[1] / "scripts"))
    import study_radio

    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        classes = root / "classes"
        classes.mkdir(mode=0o700)
        command = compile_device(args.jars.resolve(), classes, recovery=True)
        data = asyncio.run(collect(root, command, args.window_ms))
    report = study_radio.analyze(data)
    require(report["status"] == "incomplete", "Expected unavailable energy and no device approval")
    with args.out.open("x", encoding="utf-8", newline="\n") as out:
        json.dump(data, out, indent=2)
        out.write("\n")
    print("OK loopback only. 12 windows, 1 ID, 0 executions. Energy unknown.")
    study_radio.summary(report)


if __name__ == "__main__":
    main()
