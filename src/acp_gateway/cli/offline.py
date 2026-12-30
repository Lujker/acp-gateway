"""Owner CLI. Local by default, direct LAN access only via share and remote."""

import json
from datetime import UTC, datetime, timedelta

from acp_gateway.cli.console import print_line


def add_commands(commands):
    app = commands.add_parser(
        "offline",
        help="manage a local test report or check a selected agent",
        description="Local by default. Direct sharing and dispatcher delivery are separate.",
    )
    sub = app.add_subparsers(dest="offline_action", metavar="ACTION", required=True)
    for name, description in (
        ("status", "show permission, expiry and the fixed input location"),
        ("enable", "enable local reports and any configured agent checks for a limited time"),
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
        if name == "delivery":
            _add_delivery_view(opt)
        if name == "publish":
            opt.add_argument("--ttl", type=int, help="lifetime in seconds, 1-86400 (default 900)")
        if name in {"enable", "prepare"}:
            info = "default 3600, maximum 86400" if name == "enable" else "default and maximum 900"
            opt.add_argument("--ttl", type=int, help=f"lifetime in seconds ({info})")
        opt.add_argument("--json", action="store_true", help="print machine-readable JSON")
    _add_contact(sub, agent=False)
    agent = sub.add_parser("agent", help="check one selected local agent without a model call")
    checks = agent.add_subparsers(dest="agent_action", metavar="ACTION", required=True)
    for action, help_text in (
        ("prepare", "reserve an ID for one permitted agent check"),
        ("list", "list this enrollment's agent checks"),
        ("show", "read an existing check"),
        ("run", "check the selected endpoint once, or return the saved outcome"),
        ("cancel", "cancel a check before it starts"),
        ("publish", "select one settled check for the paired dispatcher"),
        ("delivery", "show delivery state without reading or sending results"),
        ("stop-delivery", "stop further attempts. A copy already admitted may still arrive."),
    ):
        opt = checks.add_parser(action, allow_abbrev=False, help=help_text, description=help_text)
        if action == "prepare":
            opt.add_argument("alias", help="one alias in connector.offline_agent_checks")
            opt.add_argument("--ttl", type=int, help="start within 1-900 seconds (default 120)")
        elif action != "list":
            opt.add_argument("task_id", help="ID printed by offline agent prepare")
        if action == "show":
            _add_explain(opt)
        if action == "delivery":
            _add_delivery_view(opt)
        if action == "publish":
            opt.add_argument("--ttl", type=int, help="lifetime in seconds, 1-86400 (default 900)")
        opt.add_argument("--json", action="store_true", help="print machine-readable JSON")
    _add_contact(checks, agent=True)


def _add_delivery_view(parser):
    parser.add_argument(
        "--explain", action="store_true", help="compare local outcome and delivery without sending"
    )
    parser.add_argument("--lang", choices=("en", "ru"), help="language for --explain")


def _add_explain(parser):
    parser.add_argument("--explain", action="store_true", help="explain one saved check with show")


def _add_contact(sub, *, agent):
    kind = "agent check" if agent else "test report"
    prepare = "offline agent prepare" if agent else "offline prepare"
    local = sub.add_parser(
        "share",
        allow_abbrev=False,
        help=f"temporarily share one {kind} with your other pinned computer",
        description="Foreground only. Read-only by default. No model or shell.",
    )
    local.add_argument("task_id", help=f"ID printed on this computer by {prepare}")
    local.add_argument("--with", dest="peer", required=True, help="your other enrolled computer ID")
    local.add_argument("--fingerprint", required=True, help="verify its SHA-256 out of band")
    local.add_argument(
        "--ttl", type=int, default=180, help="share lifetime, 1 to 600 seconds (default 180)"
    )
    mode = local.add_mutually_exclusive_group()
    mode.add_argument(
        "--confirm-run",
        action="store_true",
        help="allow one request that requires fresh confirmation in this terminal",
    )
    mode.add_argument(
        "--allow-run", action="store_true", help=f"also allow running the selected {kind} once"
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
    remote.add_argument("operation", choices=["show", "run", "cancel", "request"])
    remote.add_argument("task_id")
    if agent:
        _add_explain(remote)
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
    # The wire allows years beyond the Windows C runtime's timestamp range.
    instant = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=t)
    return instant.isoformat(timespec="seconds")


def _print_task(task, *, remote=False):
    state = task["state"]
    if task.get("confirmation") == "requested":
        print_line(f"{task['task_id']}  {task['computer']}  {task['action']}  {state}")
        print_line("Local confirmation requested. Use show for this ID to check the outcome.")
        return
    agent = task["action"] == "agent-check"
    label = f"  {task['agent']}" if agent and not remote and "agent" in task else ""
    print_line(f"{task['task_id']}  {task['computer']}  {task['action']}{label}  {state}")
    if state not in {"prepared", "queued"}:
        print_line(f"Last update {_stamp(task['updated_at'])} (source clock).")
    if agent:
        if state == "prepared":
            print_line(f"Start before {_stamp(task['expires_at'])}.")
            if not remote:
                print_line(
                    f"To check the endpoint once, use acpgw offline agent run {task['task_id']}"
                )
        elif state == "unknown":
            print_line("Outcome unknown. This ID cannot run again.")
        elif outcome := task.get("result"):
            endpoint = outcome["endpoint"]
            detail = (
                "Authentication was required (auth-required)."
                if endpoint == "auth-required"
                else f"Endpoint was {endpoint}."
            )
            print_line(f"{detail} Model availability unverified.")
        return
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


def _explain(task, *, as_json):
    from acp_gateway.connectors.offline_evidence import explain_check

    evidence = explain_check(task)
    if as_json:
        print_line(json.dumps(evidence, sort_keys=True))
        return
    advice = {
        "check-permission": "Check the grant on the original computer before starting.",
        "prepare-new-id": "No check ran. Prepare a new ID if still needed.",
        "read-same-id": "The check may be running or interrupted. Read this ID again with show.",
        "recorded-only": "This was a past response. A fresh check needs a new ID.",
        "check-credentials": "Check credentials and trust settings on the original computer.",
        "check-protocol": "Check the local agent protocol and version.",
        "check-local-agent": "Check the agent on the original computer.",
    }
    print_line(f"{task['task_id']}  {task['computer']}  agent-check  {task['state']}")
    print_line(f"Last update {_stamp(task['updated_at'])} (source clock).")
    print_line(f"Admission {evidence['admission']}. Endpoint {evidence['endpoint'] or 'unknown'}.")
    print_line("Model calls are disabled for this action. Provider availability unverified.")
    print_line(advice[evidence["next_step"]])


def _contact(cfg, args):
    import asyncio

    from acp_gateway.connectors.offline_contact import Contact, interfaces, validate_port
    from acp_gateway.connectors.offline_grant import Grant
    from acp_gateway.connectors.offline_share import exchange, share

    explain = getattr(args, "explain", False)
    if explain and args.operation != "show":
        raise ValueError("--explain is only available with agent show")
    links = interfaces(args.link)
    validate_port(args.port)
    agent = args.offline_action == "agent"
    serving = (args.agent_action if agent else args.offline_action) == "share"
    if serving and args.confirm_run:
        from acp_gateway.cli import offline_confirm

        offline_confirm.require_terminal()
    contact = Contact.open(cfg, args.peer, server=serving)
    if not serving:
        command = ("agent-" if agent else "") + args.operation
        result = asyncio.run(exchange(contact, links, args.port, command, args.task_id))
        if explain:
            _explain(result, as_json=args.json)
        elif args.json:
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
        confirm_run=args.confirm_run,
        allow_cancel=args.allow_cancel,
        agent=agent,
    )

    async def serve():
        async with share(grant, links, args.port) as active:
            rights = ", ".join(sorted(op.removeprefix("agent-") for op in grant.permissions))
            print_line(f"Sharing {grant.task_id} with {contact.peer} until {_stamp(grant.expires)}")
            label = "One agent check only" if agent else "Test report only"
            print_line(f"Allowed: {rights}. {label}. Models and shell unavailable.")
            print_line("Keep this window open. Press Ctrl+C to stop access.")
            if args.confirm_run:
                print_line("The peer can request one run. Only this terminal can approve it.")
                await offline_confirm.serve(active)
            else:
                await active.wait_closed()

    asyncio.run(serve())
    print_line("Offline sharing ended.")
    return 0


def run(cfg, args):
    from acp_gateway.connectors.offline import execute

    agent = args.offline_action == "agent"
    command = args.agent_action if agent else args.offline_action
    if command in {"share", "remote"}:
        return _contact(cfg, args)
    if command in {"publish", "delivery", "stop-delivery"}:
        from acp_gateway.connectors.offline_publication import delivery

        explain = getattr(args, "explain", False)
        result = delivery(
            cfg, command, args.task_id, ttl=getattr(args, "ttl", None), agent=agent, explain=explain
        )
        if explain:
            from acp_gateway import diagnostics
            from acp_gateway.cli.inbox_view import InboxView

            obs = diagnostics.offline(result, datetime.now(UTC))
            InboxView(args.lang, args.json).explain([obs])
        elif args.json:
            print_line(json.dumps(result, sort_keys=True))
        else:
            state = result["delivery"]
            print_line(f"{result['task_id']}  {result['computer']}  delivery  {state}")
            if state in {"queued", "unconfirmed"}:
                print_line(f"Sending permitted until {_stamp(result['until'])}")
            if state.endswith("unconfirmed"):
                print_line("A copy may already have reached the dispatcher.")
        return 0
    opts = dict(task_id=getattr(args, "task_id", None), ttl=getattr(args, "ttl", None))
    if agent:
        from acp_gateway.connectors import offline_agent

        result = offline_agent.execute(cfg, command, alias=getattr(args, "alias", None), **opts)
    else:
        result = execute(cfg, command, **opts)
    if getattr(args, "explain", False):
        _explain(result, as_json=args.json)
    elif args.json:
        print_line(json.dumps(result, sort_keys=True))
    elif "enabled" in result:
        if result["enabled"]:
            print_line(f"Enabled on {result['computer']} until {_stamp(result['expires_at'])}")
            print_line(f"At most {result['remaining_seconds']} seconds remaining on this PC.")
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
    if agent and command == "cancel" and result["state"] != "cancelled":
        return 2
    if command in {"queue", "run"}:
        accepted = {"queued", "succeeded"} if command == "queue" else {"succeeded"}
        return 0 if result["state"] in accepted else 2
    return 0
