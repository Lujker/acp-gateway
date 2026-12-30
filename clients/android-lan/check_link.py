"""An opt-in JVM ↔ desktop test using only loopback and disposable credentials."""

import argparse
import asyncio
import base64
import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic, time

import pytest

from acp_gateway.connectors import mesh_lan, offline
from acp_gateway.connectors.mesh_identity import MeshIdentity
from acp_gateway.connectors.mesh_lan_keys import install
from acp_gateway.connectors.offline_contact import Contact, interfaces
from acp_gateway.connectors.offline_grant import Grant
from acp_gateway.connectors.offline_share import share

ROOT = Path(__file__).resolve().parent
MODULE = "io.github.lujker.acpgw.lan"
JARS = {
    "bcprov-jdk18on-1.87.jar": "12d2d3dd82a9ec15e92ec7c7943ee64f6097c6dc12c07e984f1693b77565b9aa",
    "bcutil-jdk18on-1.87.jar": "af46dd381553fdc466cd0c18f8bf2144c7dbcb7337eee3e16cab15e96613ddf0",
    "bcpkix-jdk18on-1.87.jar": "a44be2660d72ed88673372b8cc2d53a25a5aaf27122fb803ed93f07147536aa1",
}


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def compile_device(folder, output, *, recovery=False):
    java, javac = shutil.which("java"), shutil.which("javac")
    if not java or not javac:
        raise SystemExit("Install a JDK supporting Java 11 to run this check")
    jars = []
    for name, digest in JARS.items():
        path = folder / name
        require(
            hashlib.sha256(path.read_bytes()).hexdigest() == digest, "Check the BC library versions"
        )
        jars.append(str(path))
    main = ROOT / "src/main/java" / Path(*MODULE.split("."))
    tests = ROOT / "src/test/java" / Path(*MODULE.split("."))
    classes = (
        "ClientIdentity",
        "LocalExchange",
        "ReportChannel",
        "LanPair",
        "Report",
        "ReportData",
        "ReportSession",
    )
    drivers = ["DesktopLink"]
    if recovery:
        classes += (
            "AndroidFiles",
            "Ipv4Lan",
            "PairOffer",
            "PhoneRecord",
            "PhoneStore",
            "ReportController",
        )
        drivers.append("DesktopRecovery")
    subprocess.run(  # noqa: S603 - fixed sources and verified test classpath
        [
            javac,
            "--release",
            "11",
            "-proc:none",
            "-encoding",
            "UTF-8",
            "-cp",
            os.pathsep.join(jars),
            "-d",
            output,
            *[main / (c + ".java") for c in classes],
            *[tests / (c + ".java") for c in drivers],
        ],
        check=True,
        timeout=60,
    )
    return java, "-cp", os.pathsep.join([str(output), *jars]), MODULE + "." + drivers[-1]


@asynccontextmanager
async def device(command):
    child = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    try:

        async def line(request=None):
            if request is not None:
                child.stdin.write(request.encode("ascii") + b"\n")
                await child.stdin.drain()
            value = await asyncio.wait_for(child.stdout.readline(), 20)
            require(value, "JVM stopped unexpectedly")
            return value.decode("ascii").strip()

        yield line
    finally:
        child.stdin.close()
        try:
            code = await asyncio.wait_for(child.wait(), 6)
        except TimeoutError:
            child.kill()
            await child.wait()
            raise
        require(code == 0, "JVM test failed")


async def exchange(tmp, line, patch):
    from fakes.mesh import local_island
    from fakes.offline import SAMPLE, enrolled, report

    epoch, start = time(), monotonic()
    patch.setattr(offline, "now", lambda: int(epoch + monotonic() - start))
    island = local_island(patch)
    cfg = enrolled(tmp, computer="mini")
    identity = MeshIdentity(cfg.settings.resolved_data_dir())
    desktop = identity.initialize("mini")
    fingerprint, certificate = (await line()).split()
    public = tmp / "phone.pem"
    public.write_bytes(base64.b64decode(certificate, validate=True))
    identity.trust("phone", public, fingerprint)
    path = install(identity, "phone")
    peer = await line(base64.b64encode(path.read_bytes()).decode("ascii"))
    require(peer == desktop.fingerprint, "The peer certificate did not match")
    target = Contact.open(cfg, "phone", server=True)
    links = interfaces([("mini", "192.168.10.0/24")])
    offline.execute(cfg, "enable")
    report(tmp)
    attempts = []
    reads = []
    read = offline.read_report

    def once(directory):
        reads.append(1)
        return read(directory)

    patch.setattr(offline, "read_report", once)

    def prepare():
        return offline.execute(cfg, "prepare")["task_id"]

    @asynccontextmanager
    async def open_report(key, *, legacy=False, **options):
        with socket.socket() as reserve:
            reserve.bind((island.responder, 0))
            port = reserve.getsockname()[1]
        contact = target
        if legacy:
            contact = Contact.open(cfg, "phone", server=True)
            contact.context.set_alpn_protocols(["acpgw-offline-task/1"])
        grant = Grant.issue(cfg, contact, key, fingerprint=fingerprint, **options)
        async with share(grant, links, port) as pc:

            async def send(action, expect, *, name="mini"):
                local, remote = (int(ip.split(".")[-1]) for ip in (island.client, island.responder))
                answer = await line(f"{key} {action} {local} {remote} {port} {name}")
                attempts.append(action)
                expected = expect.replace("ID ", key + " ")
                require(
                    answer == expected,
                    f"Unexpected answer at exchange {len(attempts)} ({action}): {answer[:128]}",
                )

            yield send, pc, grant

    key = prepare()
    async with open_report(key, legacy=True, allow_run=True) as (send, _, _):
        await send("SHOW", "ID PREPARED 1 v1 0 0 0")
        await send("RUN", "disabled")
        require(await line("BYTES") == "none", "A disabled action kept an old reading")
    async with open_report(key, allow_cancel=True) as (send, _, _):
        original = asyncio.StreamWriter.write

        def extra_byte(writer, data):
            return original(writer, data + b"x" if len(data) == 115 else data)

        with patch.context() as malformed:
            malformed.setattr(asyncio.StreamWriter, "write", extra_byte)
            await send("SHOW", "unavailable")
        require(await line("BYTES") == "-1 -1", "Unexpected trailing bytes were counted as exact")
        await send("CANCEL", "disabled")

        def partial(writer, data):
            return original(writer, data[:17] if len(data) == 115 else data)

        with patch.context() as short:
            short.setattr(asyncio.StreamWriter, "write", partial)
            await send("SHOW", "unavailable")
        require(await line("BYTES") == "101 85", "Partial reply counted as a complete reply")
        await send("CANCEL", "disabled")

        def unusable(writer, data):
            # A complete frame from the fixture with a different echoed request.
            return original(writer, bytes(115) if len(data) == 115 else data)

        with patch.context() as mismatch:
            mismatch.setattr(asyncio.StreamWriter, "write", unusable)
            await send("SHOW", "unavailable")
        require(await line("BYTES") == "101 183", "Unverified bytes are still application reads")
        await send("CANCEL", "disabled")

        def pieces(writer, data):
            if len(data) in (16, 115):
                original(writer, data[:5])
                return original(writer, data[5:])
            return original(writer, data)

        with patch.context() as split:
            split.setattr(asyncio.StreamWriter, "write", pieces)
            await send("SHOW", "ID PREPARED 5 v2 0 0 0")
        await send("RUN", "disabled")
    async with open_report(key, allow_run=True, allow_cancel=True) as (send, _, _):
        await send("CANCEL", "unconfirmed")
        await send("SHOW", "ID PREPARED 7 v2 0 0 0")
        await send("CANCEL", "ID CANCELLED 1 v2 0 0 0")
        await send("RUN", "disabled")
    require(not reads, "Reading or cancelling executed a task")

    key = prepare()
    async with open_report(key, confirm_run=True) as (send, pc, grant):
        await send("SHOW", "ID PREPARED 9 v2 0 0 0")
        await send("ASK", "ID PREPARED 17 v2 0 0 0")
        await send("ASK", "disabled")
        require(grant.pending is not None and not reads, "Question escaped the local decision")
        await pc.decide(grant.pending, approve=True)
        island.client = "127.0.0.7"
        await send("SHOW", "ID SUCCEEDED 1 v2 47 1 2")
    require(len(reads) == 1, "Confirmation must read the source once")

    key = prepare()
    async with open_report(key, allow_run=True) as (send, _, _):
        reply = mesh_lan.reply
        filtered = []

        def unrelated(*args):
            data = reply(*args)
            filtered.append(len(data))
            return data + b"x"

        with patch.context() as noisy:
            noisy.setattr(mesh_lan, "reply", unrelated)
            await send("SHOW", "unavailable")
        require(filtered == [52, 52], "Did not exercise two ambiguous replies")
        require(await line("BYTES") == "-1 -1", "Ambiguous traffic appeared measured")
        await send("SHOW", "unavailable", name="another")
        await send("SHOW", "ID PREPARED 3 v2 0 0 0")
        original = asyncio.StreamWriter.write
        dropped = []

        def lose_after_commit(writer, data):
            if len(data) == 115 and data[32] == 1:
                dropped.append(True)
                writer.transport.abort()
                return
            return original(writer, data)

        with patch.context() as loss:
            loss.setattr(asyncio.StreamWriter, "write", lose_after_commit)
            await send("RUN", "unconfirmed")
        require(dropped == [True], "Did not lose the saved result")
        require(await line("BYTES") == "none", "An interrupted action exposed measurements")
        await send("RUN", "disabled")
        island.client = "127.0.0.8"
        await send("SHOW", "ID SUCCEEDED 1 v2 47 1 2")
        require(
            offline.execute(cfg, "show", task_id=key)["result"] == SAMPLE, "Different stored result"
        )
        require(len(reads) == 2, "Replayed local work")
    require(all(server.fileno() < 0 for server in island.servers), "A listener is still open")
    print(f"OK: {len(attempts)} exchanges, 2 reads, v1/v2, consent, move, cancel, lost reply")


async def run(command, tmp):
    async with device(command) as line:
        with pytest.MonkeyPatch.context() as patch:
            await exchange(tmp, line, patch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--jars", type=Path, required=True, help="Directory containing the three BC 1.87 jars"
    )
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT.parents[1] / "tests"))
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        classes = root / "classes"
        classes.mkdir(mode=0o700)
        command = compile_device(args.jars.resolve(), classes)
        asyncio.run(run(command, root))


if __name__ == "__main__":
    main()
