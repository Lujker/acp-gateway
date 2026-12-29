"""Temporary local enrollment, no dispatcher, daemon or agent."""

import json
from pathlib import Path

from acp_gateway.config import load_config

TOKEN = "acpc_" + "Z" * 43
SAMPLE = {"passed": 47, "failed": 1, "skipped": 2}


def enrolled(tmp: Path, *, relay=False, computer="home"):
    data = tmp / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    config = tmp / "config.yaml"
    key = tmp / "computer.key"
    key.touch(mode=0o600)
    key.write_text(TOKEN, encoding="ascii")
    settings = {"data_dir": str(data)}
    if relay:
        settings["connector"] = {
            "mesh": {
                "relay_only": True,
                "paths": [["client", "home"]],
                "listen": {"host": "127.0.0.1"},
            }
        }
    else:
        settings["agents"] = [
            {"alias": "test", "url": "ws://127.0.0.1:1/acp", "default_cwd": "/work"}
        ]
    config.write_text(json.dumps(settings), encoding="utf-8")
    (tmp / "setup.json").write_text(
        json.dumps(
            {
                "version": 1,
                "role": "connector",
                "connection": {
                    "computer_id": computer,
                    "dispatcher_url": "wss://desk.example.org/connect",
                    "token_file": str(key),
                },
            }
        ),
        encoding="utf-8",
    )
    return load_config(config)


def report(tmp, payload=None):
    target = tmp / "data" / "offline" / "test-report.json"
    target.touch(mode=0o600)
    target.write_bytes(json.dumps(SAMPLE).encode() if payload is None else payload)
    return target
