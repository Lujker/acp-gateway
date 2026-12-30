"""Two JVM processes, a PC and two dispatcher store lifetimes. No account or service."""

import argparse
import asyncio
import base64
import json
import secrets
import socket
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from time import monotonic, time
from uuid import uuid4

import pytest
from check_link import ROOT, compile_device, device, require

from acp_gateway.config import load_config
from acp_gateway.connectors import offline, offline_clock, protocol
from acp_gateway.connectors import offline_publication as pub
from acp_gateway.connectors.mesh_identity import MeshIdentity
from acp_gateway.connectors.mesh_lan_keys import install
from acp_gateway.connectors.offline_contact import Contact, interfaces
from acp_gateway.connectors.offline_grant import Grant
from acp_gateway.connectors.offline_share import share
from acp_gateway.storage import Store


def dispatch(tmp, cfg, task, patch):
    """The owner chooses to publish on the PC. Lose the ACK after storage, then reconnect."""
    saved = offline.execute(cfg, "show", task_id=task)
    identity = offline._owner(cfg)

    def state():
        return pub.delivery(cfg, "delivery", task)["delivery"]

    def claim():
        current = load_config(cfg.config_path, cfg.env_file)
        outgoing = pub.claim(current, identity, uuid4(), threading.Event())
        require(outgoing is not None, "Missing delivery")
        return protocol.decode_frame(protocol.encode_frame(outgoing))

    def receipt(frame):
        return protocol.OfflineAck(
            epoch=frame.epoch, request=frame.request, task_id=task, status="stored"
        )

    require(state() == "not_published", "The phone published a result")
    require(pub.delivery(cfg, "publish", task)["delivery"] == "queued", "Not queued")
    data = tmp / "store"
    first = claim()
    with closing(Store.open_in(data)) as store:
        store.computers.issue("mini", tmp / "mini.key", display_name="Mini")
        store.computers.connection_opened("mini", first.epoch, ["test"])
        received = offline.now()
        require(
            store.offline_reports.receive("mini", 1, first, now=received) == "stored", "Not stored"
        )
        store.computers.connection_closed("mini", first.epoch, "lost_contact")
    require(state() == "unconfirmed", "A lost ACK must not confirm delivery")
    require(pub.claim(cfg, identity, uuid4(), threading.Event()) is None, "Immediate duplicate")
    now, elapsed = offline.now, offline_clock._elapsed_ns
    patch.setattr(offline, "now", lambda: now() + pub.RETRY_SECONDS)
    patch.setattr(
        offline_clock, "_elapsed_ns", lambda: elapsed() + pub.RETRY_SECONDS * offline_clock.NS
    )
    second = claim()
    require(first.report == second.report and first.request != second.request, "Inconsistent retry")
    with closing(Store.open_in(data)) as store:
        store.computers.connection_opened("mini", second.epoch, ["test"])
        with pytest.raises(protocol.ProtocolError):
            store.offline_reports.receive("mini", 1, first, now=offline.now())
        result = store.offline_reports.receive("mini", 1, second, now=offline.now())
        require(result == "stored", "Identical report not accepted")
        require(not pub.acknowledge(cfg, identity, receipt(first)), "Old ACK accepted")
        require(pub.acknowledge(cfg, identity, receipt(second)), "Current ACK rejected")
        expected = saved | {"received_at": received}
        require(
            store.offline_reports.recent("mini", now=offline.now()) == [expected],
            "Wrong result count or ID",
        )
        require(
            not store.offline_reports.recent("mini", agent=True, now=offline.now()),
            "Unexpected agent record",
        )
    require(state() == "delivered", "Missing final receipt")
    require(pub.claim(cfg, identity, uuid4(), threading.Event()) is None, "Retry after delivery")


async def recovery(tmp, command, patch):
    from fakes.mesh import local_island
    from fakes.offline import SAMPLE, enrolled, report

    epoch, start = time(), monotonic()
    patch.setattr(offline, "now", lambda: int(epoch + monotonic() - start))
    island = local_island(patch)
    cfg = enrolled(tmp, computer="mini")
    settings = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    settings["connector"] = {"publish_offline_results": True}
    cfg.config_path.write_text(json.dumps(settings), encoding="utf-8")
    cfg = load_config(cfg.config_path, cfg.env_file)
    identity = MeshIdentity(cfg.settings.resolved_data_dir())
    desktop = identity.initialize("mini")
    offline.execute(cfg, "enable")
    report(tmp)
    task = offline.execute(cfg, "prepare")["task_id"]
    links = interfaces([("mini", "192.168.10.0/24")])
    reads = []
    read = offline.read_report

    def once(directory):
        reads.append(1)
        return read(directory)

    patch.setattr(offline, "read_report", once)

    with socket.socket() as reserve:
        reserve.bind((island.responder, 0))
        port = reserve.getsockname()[1]
    phone = tmp / "phone"
    phone.mkdir(mode=0o700)
    password = secrets.token_hex(24)

    def process():
        return device(
            (
                *command,
                str(phone),
                island.client.split(".")[-1],
                island.responder.split(".")[-1],
                str(port),
            )
        )

    pending = f"{task} PREPARED 0 0 0 verify cached"
    stored = f"{task} SUCCEEDED 47 1 2 settled"
    async with process() as first:
        name, pin, certificate = (await first(password)).split()
        public = tmp / "phone.pem"
        public.write_bytes(base64.b64decode(certificate, validate=True))
        identity.trust(name, public, pin)
        key = install(identity, name)
        pair = base64.b64encode(key.read_bytes()).decode("ascii")
        require(await first(pair + " " + desktop.fingerprint) == "paired", "Pair not confirmed")
        contact = Contact.open(cfg, name, server=True)
        grant = Grant.issue(cfg, contact, task, fingerprint=pin, allow_run=True)
        async with share(grant, links, port):
            require(
                await first("SHOW " + task) == f"{task} PREPARED 0 0 0 settled fresh",
                "Unexpected first read",
            )
            original = asyncio.StreamWriter.write
            lost = []

            def drop(writer, data):
                if len(data) == 115 and data[32] == 1:
                    lost.append(True)
                    writer.transport.abort()
                    return
                return original(writer, data)

            with patch.context() as loss:
                loss.setattr(asyncio.StreamWriter, "write", drop)
                require(await first("RUN") == "interrupted " + pending, "Missing uncertain state")
            require(lost == [True] and reads == [1], "Expected one accepted action and lost reply")
    # The first JVM has exited. Only encrypted files and the disposable test keystore remain.
    island.client = "127.0.0.8"
    async with process() as second:
        require(await second(password) == pending, "Restart lost the original ID")
        require(await second("RUN") == "disabled", "Repeated an uncertain action")
        require(
            await second("SHOW " + uuid4().hex) == "disabled", "Unrelated task cleared the marker"
        )
        grant = Grant.issue(cfg, contact, task, fingerprint=pin)
        async with share(grant, links, port):
            require(
                await second("SHOW " + task) == stored + " fresh",
                "Recovery did not return the saved result",
            )
            require(await second("RUN") == "disabled", "Read-only access gained an action")
            other = Grant.issue(cfg, contact, task, fingerprint=pin)
            try:
                require(
                    await second("SHOW " + task) == "interrupted " + stored + " cached",
                    "Revocation lost or refreshed local state",
                )
            finally:
                other.close()
        require(await second("SNAPSHOT") == stored + " cached", "Cached state changed after exit")
    require(offline.execute(cfg, "show", task_id=task)["result"] == SAMPLE, "Different PC counters")
    require(all(server.fileno() < 0 for server in island.servers), "The listener did not close")
    dispatch(tmp, cfg, task, patch)
    require(reads == [1], "Local report executed more than once")
    print("OK: 2 JVMs, 1 ID, 1 file read, 1 dispatcher record, 2 lost replies, final ACK")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jars", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT.parents[1] / "tests"))
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        classes = tmp / "classes"
        classes.mkdir(mode=0o700)
        command = compile_device(args.jars.resolve(), classes, recovery=True)
        with pytest.MonkeyPatch.context() as patch:
            asyncio.run(recovery(tmp, command, patch))


if __name__ == "__main__":
    main()
