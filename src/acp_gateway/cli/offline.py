"""Owner CLI for a single offline connector. No gateway client or implicit retry."""

import json
from datetime import UTC, datetime

from acp_gateway.cli.console import print_line


def add_commands(commands):
    app = commands.add_parser(
        "offline",
        help="authorize and read a local test summary on this PC",
        description="Use a saved connector on this PC. No dispatcher or network required.",
    )
    sub = app.add_subparsers(dest="offline_action", metavar="ACTION", required=True)
    for name, description in (
        ("status", "show permission, expiry and the fixed input location"),
        ("enable", "enable reading test counters on this PC for a limited time"),
        ("prepare", "reserve an ID for one test report, without reading it"),
        ("queue", "submit a prepared ID to this connector's offline worker"),
        ("run", "run a prepared ID or return its recorded outcome"),
        ("cancel", "stop a prepared or queued ID before it starts"),
        ("show", "read an existing task without running it"),
        ("list", "list this enrollment's retained tasks"),
        ("results", "read retained outcomes without running tasks or sending anything"),
        ("disable", "revoke the grant and cancel unstarted tasks on this PC"),
    ):
        opt = sub.add_parser(name, help=description, description=description)
        if name in {"run", "show", "cancel", "queue"}:
            opt.add_argument("task_id", help="ID printed by offline prepare")
        if name in {"enable", "prepare"}:
            info = "default 3600, maximum 86400" if name == "enable" else "default and maximum 900"
            opt.add_argument("--ttl", type=int, help=f"lifetime in seconds ({info})")
        opt.add_argument("--json", action="store_true", help="print machine-readable JSON")


def _stamp(t):
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds")


def _print_task(task):
    state = task["state"]
    print_line(f"{task['task_id']}  {task['computer']}  test-report  {state}")
    if state == "prepared":
        print_line(
            f"Start before {_stamp(task['expires_at'])} with acpgw offline run {task['task_id']}"
        )
    elif state == "queued":
        print_line(f"Waiting for the local connector until {_stamp(task['expires_at'])}")
    elif state == "succeeded":
        r = task["result"]
        print_line(f"Tests: {r['passed']} passed, {r['failed']} failed, {r['skipped']} skipped")
    elif state == "unknown":
        print_line("Outcome unknown. Check the original computer. This ID cannot run again.")
    elif state == "failed":
        print_line("Check test-report.json and its permissions. This ID cannot run again.")


def run(cfg, args):
    from acp_gateway.connectors.offline import execute

    command = args.offline_action
    result = execute(
        cfg, command, task_id=getattr(args, "task_id", None), ttl=getattr(args, "ttl", None)
    )
    if args.json:
        print_line(json.dumps(result, sort_keys=True))
    elif "enabled" in result:
        if result["enabled"]:
            print_line(f"Enabled on {result['computer']} until {_stamp(result['expires_at'])}")
            print_line(f"Private test summary: {result['report_path']}")
            print_line("Prepare a task with acpgw offline prepare")
        else:
            print_line("Offline tasks disabled. Use acpgw offline enable to grant local access.")
    elif "tasks" in result:
        for task in result["tasks"]:
            _print_task(task)
        if not result["tasks"]:
            print_line("No retained tasks match.")
    else:
        _print_task(result)
    if command in {"queue", "run"}:
        accepted = {"queued", "succeeded"} if command == "queue" else {"succeeded"}
        return 0 if result["state"] in accepted else 2
    return 0
