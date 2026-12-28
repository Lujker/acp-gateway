"""Export just the versioned personal API. No config, owner credentials or sockets."""

from __future__ import annotations

import argparse
import json
from contextlib import closing
from pathlib import Path

from fastapi import FastAPI

from acp_gateway.api.clients import install_clients
from acp_gateway.core import GatewayCore
from acp_gateway.storage import Store

SCHEMA = Path(__file__).resolve().parents[1] / "docs" / "client-v1.openapi.json"


def contract():
    with closing(Store.open(":memory:")) as store:
        app = install_clients(FastAPI(), GatewayCore(store, {}), None, ())
        spec = app.openapi()
    if not spec["paths"] or any(
        not path.startswith("/api/v1/")
        or set(verbs) != {"get"}
        or verbs["get"].get("security") != [{"DeviceBearer": []}]
        for path, verbs in spec["paths"].items()
    ):
        raise ValueError("unexpected client operation or authorization scheme")
    return spec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare without writing")
    args = parser.parse_args()
    data = json.dumps(contract(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.check:
        if not SCHEMA.exists() or SCHEMA.read_text(encoding="utf-8") != data:
            print("Run uv run --frozen python scripts/client_schema.py and review the diff.")
            return 1
        print("Client v1 schema matches the local API.")
    else:
        SCHEMA.write_text(data, encoding="utf-8", newline="\n")
        print(f"Wrote {SCHEMA.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
