"""Local computer administration without contacting the owner HTTP API."""

import json
import sqlite3

from acp_gateway.storage.db import Store


def run_computers(cfg, args) -> int:
    store = None
    try:
        if args.computer_command in {"reports", "agent-checks"}:
            from acp_gateway.storage.offline_reports import read_reports

            if args.explain and not args.task_id:
                raise ValueError("--explain requires --task-id")
            rows = read_reports(
                cfg.settings.resolved_data_dir(),
                args.computer_id,
                args.task_id,
                agent=args.computer_command == "agent-checks",
            )
            if args.explain:
                from datetime import UTC, datetime

                from acp_gateway import diagnostics
                from acp_gateway.cli.inbox_view import InboxView

                row = rows[0] if rows else {"computer": args.computer_id, "task_id": args.task_id}
                obs = diagnostics.offline(row, datetime.now(UTC), receipt=True)
                InboxView(args.lang, args.json).explain([obs])
            else:
                print(json.dumps(rows, ensure_ascii=True, indent=2))
            return 0
        store = Store.open_in(cfg.settings.resolved_data_dir())
        registry = store.computers
        if args.computer_command == "list":
            print(json.dumps(registry.list(), ensure_ascii=True, indent=2))
        elif args.computer_command == "revoke":
            registry.revoke(args.computer_id)
            print("computer revoked")
        else:
            registry.issue(
                args.computer_id,
                args.token_file,
                display_name=args.name if args.computer_command == "enroll" else None,
            )
            print("credential exported to the requested private file")
    except sqlite3.Error:
        raise ValueError("computer registry operation failed") from None
    finally:
        if store is not None:
            store.close()
    return 0
