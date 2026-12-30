"""Activity ↔ PC recovery, permissions and address changes. Prepare with :writeDesktopClasspath."""

import argparse
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import pytest
from check_link import MODULE, ROOT, require
from check_recovery import LocalPhone, dispatch, recovery

from acp_gateway.connectors import offline, offline_access, offline_share, offline_wire


def prepare(classes, sdk):
    javac, java = shutil.which("javac"), shutil.which("java")
    require(javac and java, "Put the JDK on PATH")
    require(
        Path.cwd().samefile(ROOT),
        "Run from clients/android-lan for relative APK resources",
    )
    listing = ROOT / "build" / "desktop-ui" / "classpath.list"
    require(listing.is_file(), "Run gradle :writeDesktopClasspath first")
    entries = listing.read_text(encoding="utf-8").splitlines()
    require(
        entries and all(p and Path(p).exists() for p in entries),
        "Stale Gradle classpath",
    )
    require(sdk.is_dir(), "Specify the local directory of the Robolectric API 37 jar")
    source = ROOT / "src/probe/java" / MODULE.replace(".", "/") / "DesktopUi.java"
    subprocess.run(  # noqa: S603 - local opt-in test using the current checkout's Gradle build
        [
            javac,
            "--release",
            "11",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-cp",
            os.pathsep.join(entries),
            "-d",
            classes,
            source,
        ],
        check=True,
        timeout=60,
    )
    return (
        java,
        "-Drobolectric.offline=true",
        f"-Drobolectric.dependency.dir={sdk.resolve()}",
        "--add-opens=java.base/java.io=ALL-UNNAMED",
        "-Dfile.encoding=UTF-8",
        "-cp",
        os.pathsep.join([str(classes), *entries]),
        MODULE + ".DesktopUi",
    )


async def access(tmp, command, patch):
    """Drive the displayed controls, checking the PC independently of the phone's cache."""
    from fakes.offline import SAMPLE

    pc = LocalPhone(tmp, command, patch)
    task = pc.prepare()
    prepared = "PREPARED 0 0 0 settled fresh"
    steps = 0

    def unchanged():
        state = offline.execute(pc.cfg, "show", task_id=task)["state"]
        require(
            state == "prepared" and not pc.reads,
            "Unexpected local execution or cancellation",
        )

    async with pc.process("access") as first:
        await pc.pair(first)

        async def expect(action, answer):
            nonlocal steps
            steps += 1
            reply = await first(action.replace("ID", task))
            require(
                reply == answer.replace("ID", task),
                f"Unexpected UI state at step {steps}",
            )

        # Even an action-enabled v1 peer must display a read-only screen.
        async with pc.serve(pc.grant(task, legacy=True, allow_run=True, allow_cancel=True)):
            await expect("SHOW " + uuid4().hex, "paired")
            await expect("SHOW ID", "ID " + prepared)
            await expect("RIGHTS", "legacy")
            await expect("RUN", "disabled")
            await expect("CANCEL", "disabled")
        async with pc.serve(pc.grant(task)):
            await expect("SHOW ID", "ID " + prepared)
            await expect("RIGHTS", "readonly")
            await expect("ASK", "disabled")
        unchanged()

        # The deadline crosses while a real confirmation dialog is open.
        async with pc.serve(pc.grant(task, allow_run=True)):
            await expect("SHOW ID", "ID " + prepared)
            await expect("RIGHTS", "RUN")
            await expect("OPEN RUN", "dialog")
            await expect("EXPIRE", "ID " + prepared)
            await expect("RIGHTS", "expired")
            await expect("RUN", "disabled")
            await expect("SHOW ID", "ID " + prepared)
            await expect("OPEN RUN", "dialog")

        # New consent for the SAME task with the SAME rights must not revive the old dialog.
        async with pc.serve(pc.grant(task, allow_run=True)):
            await expect("YES", "interrupted ID PREPARED 0 0 0 verify cached")
            await expect("RIGHTS", "uncertain")
            await expect("RUN", "disabled")
            unchanged()
            await expect("SHOW ID", "ID " + prepared)
            await expect("RIGHTS", "RUN")
        unchanged()

        async with pc.serve(pc.grant(task, allow_cancel=True)):
            await expect("SHOW ID", "ID " + prepared)
            await expect("RIGHTS", "CANCEL")
            await expect("RUN", "disabled")
            await expect("OPEN CANCEL", "dialog")
            await expect("NO", "ID " + prepared)
            unchanged()
            await expect("CANCEL", "ID CANCELLED 0 0 0 settled fresh")
            await expect("RIGHTS", "none")
            await expect("CANCEL", "disabled")
        state = offline.execute(pc.cfg, "show", task_id=task)["state"]
        require(
            state == "cancelled" and not pc.reads,
            "Cancellation read the source or failed",
        )

        await expect("OTHER", "choose")
        task = pc.prepare()
        for approve in (False, True):
            grant = pc.grant(task, confirm_run=True)
            async with pc.serve(grant) as server:
                await expect("SHOW ID", "ID " + prepared)
                await expect("RIGHTS", "ASK")
                await expect("RUN", "disabled")
                await expect("ASK", "ID " + prepared)
                await expect("RIGHTS", "pending")
                await expect("ASK", "disabled")
                unchanged()
                question = grant.pending
                require(question is not None, "Missing local decision")
                await server.decide(question, approve=approve)
                if not approve:
                    unchanged()
                    await expect("SHOW ID", "ID " + prepared)
                    await expect("RIGHTS", "readonly")
                    await expect("ASK", "disabled")
                else:
                    await expect("SHOW ID", "ID SUCCEEDED 47 1 2 settled fresh")
                    await expect("RIGHTS", "none")
                    await expect("RUN", "disabled")
        require(
            offline.execute(pc.cfg, "show", task_id=task)["result"] == SAMPLE,
            "Wrong counters",
        )

        await expect("OTHER", "choose")
        task = pc.prepare()
        async with pc.serve(pc.grant(task, allow_run=True)):
            await expect("SHOW ID", "ID " + prepared)
            await expect("OPEN RUN", "dialog")
            await expect("REVOKE", "interrupted ID PREPARED 0 0 0 settled cached")
            await expect("RIGHTS", "copy")
            await expect("RUN", "disabled")
        state = offline.execute(pc.cfg, "show", task_id=task)["state"]
        require(state == "prepared", "Late tap survived revocation")
    pc.closed()
    require(pc.reads == [1], "Expected exactly one approved read")
    print(f"OK: {steps} UI checks, 3 IDs, 1 cancellation, 1 approved read, 1 unchanged task")


async def move(tmp, command, patch):
    """Keep the phone process, PC listener and grant alive while both addresses change."""
    from fakes.mesh import reserve_links
    from fakes.offline import SAMPLE

    pc = LocalPhone(tmp, command, patch, publish=True)
    task = pc.prepare()
    ready = "ID PREPARED 0 0 0 settled "
    pending = "ID PREPARED 0 0 0 verify cached"
    reported = "ID SUCCEEDED 47 1 2 settled fresh"
    steps = 0
    contacts, sessions, results = [], [], []
    signal = pc.phone / "move.signal"
    paths = [("127.0.0.2", "127.0.0.1"), ("127.0.0.8", "127.0.0.3"), ("127.0.0.5", "127.0.0.4")]
    streams = offline_share._streams

    async def observe(conn, context):
        path = (conn.getpeername()[0], conn.getsockname()[0])
        sessions.append(path)
        reader, writer = await streams(conn, context)
        write = writer.write

        def response(data):
            if len(data) == offline_access.RESPONSE_SIZE:
                op, original = offline_wire.parse(data[:16], data[: offline_wire.REQUEST_SIZE])
                require(original == task, "Different task in the response")
                if op == "run":
                    # The PC has committed. The next phone checkpoint will see a new address.
                    signal.touch(exist_ok=False)
                results.append((op, path))
            return write(data)

        writer.write = response
        return reader, writer

    patch.setattr(offline_share, "_streams", observe)
    with ExitStack() as stack:
        pc.port, sockets = reserve_links(stack, [server for _, server in paths], ())

        def release(index):
            pc.island.client, pc.island.responder = paths[index]
            tcp, udp = sockets[pc.island.responder, pc.port]
            pc.island.reserved[pc.island.responder, pc.port] = udp
            tcp.close()

        async with pc.process() as first:
            await pc.pair(first)

            async def expect(action, answer):
                nonlocal steps
                steps += 1
                reply = await first(action.replace("ID", task))
                require(
                    reply == answer.replace("ID", task), f"Unexpected move state at step {steps}"
                )

            release(0)
            async with pc.serve(pc.grant(task, allow_run=True)) as listener:
                gate = listener.lan.gate
                sent = gate.sent

                def answered(peer, remote, link, now):
                    contacts.append((remote, link.host))
                    return sent(peer, remote, link, now)

                patch.setattr(gate, "sent", answered)

                async def reconnect(index, cached):
                    count = len(contacts)
                    pc.island.responder = None
                    async with asyncio.timeout(5):
                        while listener.lan.listening or any(
                            s.fileno() >= 0 for s in pc.island.servers
                        ):
                            await asyncio.sleep(0.01)
                    await expect("MOVE WAITING", cached)
                    release(index)
                    async with asyncio.timeout(5):
                        while not listener.lan.listening:
                            await asyncio.sleep(0.01)
                    client, server = paths[index]
                    await expect(
                        f"MOVE RESUME {client.split('.')[-1]} {server.split('.')[-1]}", cached
                    )
                    await expect("RUN", "disabled")
                    await expect("MOVE COUNTS", "1 1" if index == 1 else "3 3")
                    require(len(contacts) == count, "Spontaneous discovery after reconnect")

                await expect("SHOW ID", ready + "fresh")
                await expect("OPEN RUN", "dialog")
                await expect("MOVE BEFORE 8", "moved")
                await expect("YES", "interrupted " + ready + "cached")
                require(not pc.reads and sessions == paths[:1], "Command survived address change")
                require(
                    offline.execute(pc.cfg, "show", task_id=task)["state"] == "prepared",
                    "PC task changed",
                )
                await reconnect(1, ready + "cached")
                await expect("SHOW ID", ready + "fresh")
                await expect("OPEN RUN", "dialog")
                await expect("MOVE ON_REPLY 5", "armed")
                await expect("YES", "interrupted " + pending)
                require(signal.exists() and pc.reads == [1], "Did not move after execution")
                await reconnect(2, pending)
                await expect("SHOW " + uuid4().hex, "disabled")
                await expect("SHOW ID", reported)
                await expect("RUN", "disabled")
                await expect("MOVE COUNTS", "4 4")
                require(
                    offline.execute(pc.cfg, "show", task_id=task)["result"] == SAMPLE,
                    "Different PC result",
                )
        pc.closed()
    expected = [paths[0], paths[1], paths[1], paths[2]]
    require(sessions == expected and set(contacts) == set(paths), "Unexpected loopback path")
    require(
        results == list(zip(("show", "show", "run", "show"), expected, strict=True)),
        "Wrong wire sequence",
    )
    dispatch(tmp, pc.cfg, task, patch)
    require(pc.reads == [1], "Read the source more than once")
    print(
        f"OK: {steps} move checks, 1 JVM, 3 address pairs, 4 TLS sessions, "
        "1 source read, 1 dispatcher record, final ACK"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robolectric-dir", type=Path, required=True)
    parser.add_argument("--scenario", choices=("all", "recovery", "access", "move"), default="all")
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT.parents[1] / "tests"))
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        classes = tmp / "classes"
        classes.mkdir(mode=0o700)
        command = prepare(classes, args.robolectric_dir)
        for scenario in (recovery, access, move):
            if args.scenario not in ("all", scenario.__name__):
                continue
            root = tmp / scenario.__name__
            root.mkdir(mode=0o700)
            with pytest.MonkeyPatch.context() as patch:
                asyncio.run(scenario(root, command, patch))
    print("OK: MainActivity, local file picker, explicit confirmation and encrypted profile")


if __name__ == "__main__":
    main()
