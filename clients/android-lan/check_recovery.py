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
            store.offline_reports.receive("mini", 1, first, now=received) == "stored",
            "Not stored",
        )
        store.computers.connection_closed("mini", first.epoch, "lost_contact")
    require(state() == "unconfirmed", "A lost ACK must not confirm delivery")
    require(
        pub.claim(cfg, identity, uuid4(), threading.Event()) is None,
        "Immediate duplicate",
    )
    now, elapsed = offline.now, offline_clock._elapsed_ns
    patch.setattr(offline, "now", lambda: now() + pub.RETRY_SECONDS)
    patch.setattr(
        offline_clock,
        "_elapsed_ns",
        lambda: elapsed() + pub.RETRY_SECONDS * offline_clock.NS,
    )
    second = claim()
    require(
        first.report == second.report and first.request != second.request,
        "Inconsistent retry",
    )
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
    require(
        pub.claim(cfg, identity, uuid4(), threading.Event()) is None,
        "Retry after delivery",
    )


class LocalPhone:
    """One temporary enrollment and a private phone profile shared by the host probes."""

    def __init__(self, tmp, command, patch, *, publish=False):
        from fakes.mesh import local_island
        from fakes.offline import enrolled, report

        self.tmp, self.command = tmp, command
        epoch, start = time(), monotonic()
        patch.setattr(offline, "now", lambda: int(epoch + monotonic() - start))
        self.island = local_island(patch)
        cfg = enrolled(tmp, computer="mini")
        if publish:
            settings = json.loads(cfg.config_path.read_text(encoding="utf-8"))
            settings["connector"] = {"publish_offline_results": True}
            cfg.config_path.write_text(json.dumps(settings), encoding="utf-8")
            cfg = load_config(cfg.config_path, cfg.env_file)
        self.cfg = cfg
        self.identity = MeshIdentity(cfg.settings.resolved_data_dir())
        self.desktop = self.identity.initialize("mini")
        offline.execute(cfg, "enable")
        report(tmp)
        self.links = interfaces([("mini", "192.168.10.0/24")])
        self.reads = []
        read = offline.read_report

        def once(directory):
            self.reads.append(1)
            return read(directory)

        patch.setattr(offline, "read_report", once)

        with socket.socket() as reserve:
            reserve.bind((self.island.responder, 0))
            self.port = reserve.getsockname()[1]
        self.phone = tmp / "phone"
        self.phone.mkdir(mode=0o700)
        self.password = secrets.token_hex(24)

    def prepare(self):
        return offline.execute(self.cfg, "prepare")["task_id"]

    def process(self, *args):
        return device(
            (
                *self.command,
                str(self.phone),
                self.island.client.split(".")[-1],
                self.island.responder.split(".")[-1],
                str(self.port),
                *args,
            )
        )

    async def pair(self, line):
        self.name, self.pin, certificate = (await line(self.password)).split()
        public = self.tmp / "phone.pem"
        public.write_bytes(base64.b64decode(certificate, validate=True))
        self.identity.trust(self.name, public, self.pin)
        key = install(self.identity, self.name)
        pair = base64.b64encode(key.read_bytes()).decode("ascii")
        confirmed = await line(pair + " " + self.desktop.fingerprint)
        require(confirmed == "paired", "Pair not confirmed")

    def grant(self, task, *, legacy=False, **rights):
        contact = Contact.open(self.cfg, self.name, server=True)
        if legacy:
            contact.context.set_alpn_protocols(["acpgw-offline-task/1"])
        return Grant.issue(self.cfg, contact, task, fingerprint=self.pin, **rights)

    def serve(self, grant):
        return share(grant, self.links, self.port)

    def closed(self):
        require(
            all(server.fileno() < 0 for server in self.island.servers),
            "Listener still open",
        )


async def recovery(tmp, command, patch):
    from fakes.offline import SAMPLE

    pc = LocalPhone(tmp, command, patch, publish=True)
    task = pc.prepare()
    pending = f"{task} PREPARED 0 0 0 verify cached"
    stored = f"{task} SUCCEEDED 47 1 2 settled"
    async with pc.process() as first:
        await pc.pair(first)
        async with pc.serve(pc.grant(task, allow_run=True)):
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
                require(
                    await first("RUN") == "interrupted " + pending,
                    "Missing uncertain state",
                )
            require(
                lost == [True] and pc.reads == [1],
                "Expected one accepted action and lost reply",
            )
    # The first JVM has exited. Only encrypted files and the disposable test keystore remain.
    pc.island.client = "127.0.0.8"
    async with pc.process() as second:
        require(await second(pc.password) == pending, "Restart lost the original ID")
        require(await second("RUN") == "disabled", "Repeated an uncertain action")
        require(
            await second("SHOW " + uuid4().hex) == "disabled",
            "Unrelated task cleared the marker",
        )
        async with pc.serve(pc.grant(task)):
            require(
                await second("SHOW " + task) == stored + " fresh",
                "Recovery did not return the saved result",
            )
            require(await second("RUN") == "disabled", "Read-only access gained an action")
            other = pc.grant(task)
            try:
                require(
                    await second("SHOW " + task) == "interrupted " + stored + " cached",
                    "Revocation lost or refreshed local state",
                )
            finally:
                other.close()
        require(
            await second("SNAPSHOT") == stored + " cached",
            "Cached state changed after exit",
        )
    require(
        offline.execute(pc.cfg, "show", task_id=task)["result"] == SAMPLE,
        "Different PC counters",
    )
    pc.closed()
    dispatch(tmp, pc.cfg, task, patch)
    require(pc.reads == [1], "Local report executed more than once")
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
