"""Owner CLI. Local by default, direct LAN access only via share and remote."""

import json
from datetime import UTC, datetime

from acp_gateway.cli.console import print_line


def add_commands(commands):
    app = commands.add_parser(
        "offline",
        help="authorize and read a local test summary on this PC",
        description="Local by default. Only share and remote use an explicitly selected LAN.",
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
        ("publish", "queue one terminal summary for delivery to the paired dispatcher"),
        ("delivery", "show delivery state without reading or sending results"),
        ("stop-delivery", "stop further attempts. A copy already admitted may still arrive."),
        ("disable", "revoke the grant and cancel unstarted tasks on this PC"),
    ):
        opt = sub.add_parser(name, help=description, description=description)
        if name in {"run", "show", "cancel", "queue", "publish", "delivery", "stop-delivery"}:
            opt.add_argument("task_id", help="ID printed by offline prepare")
        if name == "publish":
            opt.add_argument("--ttl", type=int, help="lifetime in seconds, 1-86400 (default 900)")
        if name in {"enable", "prepare"}:
            info = "default 3600, maximum 86400" if name == "enable" else "default and maximum 900"
            opt.add_argument("--ttl", type=int, help=f"lifetime in seconds ({info})")
        opt.add_argument("--json", action="store_true", help="print machine-readable JSON")
    local = sub.add_parser(
        "share",
        allow_abbrev=False,
        help="temporarily share one prepared report with your other pinned computer",
        description="Foreground only. Read-only by default. No model or shell.",
    )
    local.add_argument("task_id", help="ID printed on this computer by offline prepare")
    local.add_argument("--with", dest="peer", required=True, help="your other enrolled computer ID")
    local.add_argument("--fingerprint", required=True, help="verify its SHA-256 out of band")
    local.add_argument(
        "--ttl", type=int, default=180, help="share lifetime, 1 to 600 seconds (default 180)"
    )
    local.add_argument(
        "--allow-run", action="store_true", help="also allow reading the fixed test report once"
    )
    local.add_argument(
        "--allow-cancel", action="store_true", help="also allow cancelling before start"
    )
    remote = sub.add_parser(
        "remote",
        allow_abbrev=False,
        help="contact your own computer directly on a selected LAN",
        description="One request for one already shared task. No dispatcher or automatic retry.",
    )
    remote.add_argument("peer", help="pinned ID of the computer sharing the task")
    remote.add_argument("operation", choices=["show", "run", "cancel"])
    remote.add_argument("task_id")
    remote.add_argument("--json", action="store_true", help="print machine-readable JSON")
    for action in (local, remote):
        action.add_argument(
            "--link",
            metavar=("ADAPTER", "SUBNET"),
            nargs=2,
            action="append",
            required=True,
            help="explicit adapter ID and private IPv4 subnet, repeat up to four times in order",
        )
        action.add_argument(
            "--port", type=int, default=8769, help="direct UDP and TCP port (default 8769)"
        )


def _stamp(t):
    return datetime.fromtimestamp(t, UTC).isoformat(timespec="seconds")


def _print_task(task, *, remote=False):
    state = task["state"]
    print_line(f"{task['task_id']}  {task['computer']}  test-report  {state}")
    if state == "prepared" and remote:
        print_line(f"Prepared on the other computer. Start before {_stamp(task['expires_at'])}.")
    elif state == "prepared":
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


def _contact(cfg, args):
    import asyncio

    from acp_gateway.connectors.offline_contact import Contact, interfaces, validate_port
    from acp_gateway.connectors.offline_grant import Grant
    from acp_gateway.connectors.offline_share import exchange, share

    links = interfaces(args.link)
    validate_port(args.port)
    serving = args.offline_action == "share"
    contact = Contact.open(cfg, args.peer, server=serving)
    if not serving:
        result = asyncio.run(exchange(contact, links, args.port, args.operation, args.task_id))
        if args.json:
            print_line(json.dumps(result, sort_keys=True))
        else:
            _print_task(result, remote=True)
        if args.operation == "run" and result["state"] != "succeeded":
            return 2
        if args.operation == "cancel" and result["state"] != "cancelled":
            return 2
        return 0
    grant = Grant.issue(
        cfg,
        contact,
        args.task_id,
        fingerprint=args.fingerprint,
        ttl=args.ttl,
        allow_run=args.allow_run,
        allow_cancel=args.allow_cancel,
    )

    async def serve():
        async with share(grant, links, args.port) as active:
            rights = ", ".join(sorted(grant.permissions))
            print_line(f"Sharing {grant.task_id} with {contact.peer} until {_stamp(grant.expires)}")
            print_line(f"Allowed: {rights}. Test report only. Models and shell unavailable.")
            print_line("Keep this window open. Press Ctrl+C to stop access.")
            await active.wait_closed()

    asyncio.run(serve())
    print_line("Offline sharing ended.")
    return 0


def run(cfg, args):
    from acp_gateway.connectors.offline import execute

    command = args.offline_action
    if command in {"share", "remote"}:
        return _contact(cfg, args)
    if command in {"publish", "delivery", "stop-delivery"}:
        from acp_gateway.connectors.offline_publication import delivery

        result = delivery(cfg, command, args.task_id, ttl=getattr(args, "ttl", None))
        if args.json:
            print_line(json.dumps(result, sort_keys=True))
        else:
            state = result["delivery"]
            print_line(f"{result['task_id']}  {result['computer']}  delivery  {state}")
            if state in {"queued", "unconfirmed"}:
                print_line(f"Sending permitted until {_stamp(result['until'])}")
            if state.endswith("unconfirmed"):
                print_line("A copy may already have reached the dispatcher.")
        return 0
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
