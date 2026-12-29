"""Offline trust lifecycle in a built CLI. No listener, service or model."""

from __future__ import annotations

import re
from pathlib import Path

import yaml


def smoke_mesh(root: Path, run):
    """run(*argv) returns decoded stdout from the isolated binary under test."""
    directory = root / "mesh-smoke"
    directory.mkdir(mode=0o700)
    env = directory / "empty.env"
    env.write_bytes(b"")
    config = directory / "node.yaml"

    def configure(node):
        path = directory / node
        forwarding = node == "mini"
        mesh = {"paths": [["work", "mini"]]}
        if forwarding:
            mesh["listen"] = {"host": "127.0.0.1"}
        else:
            mesh["peers"] = {"mini": {"host": "mini.example.org"}}
        config.write_text(
            yaml.safe_dump({"data_dir": str(path), "connector": {"mesh": mesh}}), encoding="utf-8"
        )
        return path / "mesh" / "identity.crt"

    def invoke(*args):
        output = run("--config", str(config), "--env-file", str(env), "mesh", *args)
        if "PRIVATE KEY" in output:
            raise RuntimeError("mesh output contained a private key")
        return output

    peers = {}
    for node in ("mini", "work"):
        cert = configure(node)
        result = invoke("init", node)
        match = re.search(r"SHA-256 ((?:[A-F0-9]{2}:){31}[A-F0-9]{2})", result)
        if not match or not cert.is_file() or b"PRIVATE" in cert.read_bytes():
            raise RuntimeError("expected a public mesh identity")
        peers[node] = (str(cert), match[1])
    for node, neighbor in (("work", "mini"), ("mini", "work")):
        configure(node)
        path, digest = peers[neighbor]
        invoke("trust", neighbor, path, "--fingerprint", digest)
        summary = invoke("check", "--dispatcher-url", "wss://desk.example.org/connect")
        if "work -> mini" not in summary or digest not in summary:
            raise RuntimeError("incomplete mesh trust check")
    print("Offline mesh identity, trust and both TLS contexts passed.")
