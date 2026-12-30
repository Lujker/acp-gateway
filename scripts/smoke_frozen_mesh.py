"""Check group discovery in a standalone build using two temporary, offline PCs."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from acp_gateway import __version__
from acp_gateway.pairing import PairingService
from acp_gateway.storage import Store
from smoke_mesh import smoke_mesh


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def enroll(service, owner, pc):
    """Use the source-side registry to prepare the files normally left by pairing."""
    pc.mkdir(mode=0o700)
    (pc / "data").mkdir(mode=0o700)
    claim = secrets.token_urlsafe(32)
    request = service.request(owner, claim, pc.name)
    service.decide("local", request["request_id"], request["verification"], approve=True)
    identity = service.claim(request["request_id"], claim)
    service.ack(request["request_id"], claim, identity["credential"])
    key = pc / "computer.key"
    key.touch(mode=0o600)
    key.write_text(identity["credential"], encoding="ascii")
    connection = {
        "dispatcher_url": "wss://desk.example.org/connect",
        "computer_id": identity["computer_id"],
        "token_file": str(key),
    }
    (pc / "setup.json").write_text(
        json.dumps({"version": 1, "role": "connector", "connection": connection}), encoding="utf-8"
    )
    configure(pc)
    return identity["computer_id"]


def configure(pc, mesh=None):
    config = {
        "data_dir": str(pc / "data"),
        "agents": [{"alias": "test", "url": "ws://127.0.0.1:1/acp", "default_cwd": "/work"}],
    }
    if mesh:
        config["connector"] = {"mesh": mesh}
    (pc / "config.yaml").write_text(json.dumps(config), encoding="utf-8")


def exercise(root, run):
    dispatcher, pc, relay = (root / name for name in ("owner", "desktop", "mini"))
    dispatcher.mkdir(mode=0o700)
    data = dispatcher / "data"
    data.mkdir(mode=0o700)
    (dispatcher / "config.yaml").write_text(json.dumps({"data_dir": str(data)}), encoding="utf-8")
    with closing(Store.open_in(data)) as store:
        service = PairingService(store, boundary=data / "pairing-boundary.json")
        owner = service.bootstrap([])["owner_id"]
        a, b = (enroll(service, owner, host) for host in (pc, relay))

    empty = root / "empty.env"
    empty.touch(mode=0o600)

    def mesh(host, *args, denial=None):
        return run(
            "--config", host / "config.yaml", "--env-file", empty, "mesh", *args, denial=denial
        )

    def group(host, *args):
        return json.loads(mesh(host, "group", *args, "--json"))

    def link(host, action, *args, state=None, denial=None):
        text = mesh(host, "link", action, "home", *args, "--json", denial=denial)
        if denial is None:
            require(json.loads(text)["state"] == state, f"Unexpected state at link {action}")

    pins = {}
    for host, node in ((pc, a), (relay, b)):
        result = mesh(host, "init", node)
        match = re.search(r"SHA-256 ((?:[A-F0-9]{2}:){31}[A-F0-9]{2})", result)
        require(match, "Missing TLS fingerprint")
        pins[node] = match[1]
        identity = group(host, "identity", "--out", host / "member")
        require(identity["computer"] == node, "Unexpected registration")
    for host, other, node in ((pc, relay, b), (relay, pc, a)):
        pem = other / "data/mesh/identity.crt"
        mesh(host, "trust", node, pem, "--fingerprint", pins[node])

    offer, grant = dispatcher / "offer", dispatcher / "grant"
    invite = group(
        dispatcher,
        "invite",
        "home",
        "--member",
        pc / "member",
        "worker",
        "--member",
        relay / "member",
        "relay",
        "--ttl",
        3600,
        "--out",
        offer,
    )
    for host, role in ((pc, "worker"), (relay, "relay")):
        code = group(host, "inspect", offer)["code"]
        require(code == invite["code"], "Invitation codes differ")
        group(host, "accept", offer, "--compare", code, "--roles", role, "--out", host / "vote")
    group(
        dispatcher,
        "finish",
        "home",
        "--vote",
        pc / "vote",
        "--vote",
        relay / "vote",
        "--out",
        grant,
    )
    for host in (pc, relay):
        require(group(host, "apply", grant)["state"] == "active", "Group is not active")
    print("Both computers verified the invitation and accepted their own roles.", flush=True)

    link(pc, "agree", b, "--as", "client", "--out", pc / "consent", state="agreed")
    link(relay, "agree", a, "--as", "relay", "--out", relay / "consent", state="agreed")
    link(pc, "seal", relay / "consent", "--out", pc / "sealed", state="sent")
    ticket = dispatcher / "ticket"
    link(dispatcher, "forward", pc / "sealed", "--out", ticket, state="forwarded")
    copy = dispatcher / "copy"
    link(dispatcher, "export", a, "--to", b, "--out", copy, state="forwarded")
    require(copy.read_bytes() == ticket.read_bytes(), "A repeated export changed the ticket")
    receipt = relay / "receipt"
    link(relay, "receive", copy, "--out", receipt, state="received")
    stale = b"no matching pending discovery record"
    link(relay, "receive", copy, "--out", relay / "duplicate", denial=stale)
    require(not (relay / "duplicate").exists(), "A duplicate produced a second receipt")
    final = dispatcher / "confirmation"
    link(dispatcher, "confirm", receipt, "--out", final, state="confirmed")
    for host, peer in ((pc, b), (relay, a)):
        link(host, "apply", final, state="ready")
        link(host, "status", peer, state="ready")
    print("Both computers confirmed the same link after ticket recovery.", flush=True)

    base = {"paths": [[a, b]], "lan_interfaces": [{"name": "sample", "network": "192.168.10.0/24"}]}
    local = {"discovery": "group", "group": "home", "port": 8768}
    configure(pc, {**base, "peers": {b: local}})
    configure(relay, {**base, "listen": local})
    for host in (pc, relay):
        result = mesh(host, "check")
        require("group home" in result and f"{a} -> {b}" in result, "Missing group route")
    link(pc, "revoke", b, state="revoked")
    link(pc, "apply", final, denial=stale)
    link(pc, "status", b, state="revoked")
    refused = mesh(pc, "check", denial=b"local discovery group is no longer active")
    require("Fallback " not in refused, "Revoked route still available")
    print("Both route checks passed. Withdrawal blocked reuse of the confirmation.", flush=True)


def check(binary, root):
    # Keep local settings, tokens, Python paths and installed tools out of the child.
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "LANG"}}
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
    ):
        env[name] = str(root)
    (root / "empty").mkdir(mode=0o700)
    env["PATH"] = str(root / "empty")
    calls = refusals = 0

    def run(*args, denial=None):
        nonlocal calls, refusals
        calls += 1
        result = subprocess.run(  # noqa: S603 - explicit local build, no shell
            [str(binary), *map(str, args)],
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        output = result.stdout + result.stderr
        require(
            not any(marker in output for marker in (b"acpc_", b"PRIVATE KEY", b'"proof"')),
            "Unexpected private material in CLI output",
        )
        require(
            result.returncode == int(denial is not None),
            f"Unexpected exit at step {calls} ({result.returncode})",
        )
        if denial is not None:
            require(
                result.stderr.strip() == b"error: " + denial,
                f"Unexpected reason for refusal at step {calls}",
            )
            refusals += 1
        return result.stdout.decode("ascii", errors="replace")

    expected = {"version": __version__, "manager": "binary", "source": "file"}
    require(json.loads(run("version", "--json")) == expected, "Unexpected standalone build")
    smoke_mesh(root, run)
    exercise(root, run)
    print(f"Passed {calls} offline invocations, including {refusals} expected refusals.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="Local acpgw executable from build_binary.py")
    binary = parser.parse_args().binary.resolve(strict=True)
    if sys.platform not in {"linux", "win32"}:
        parser.error("Group storage requires Windows or Linux")
    if not binary.is_file() or binary.name != ("acpgw.exe" if sys.platform == "win32" else "acpgw"):
        parser.error("Expected the native acpgw executable")
    with tempfile.TemporaryDirectory(prefix="acpgw mesh ") as root:
        check(binary, Path(root))


if __name__ == "__main__":
    main()
