"""Keep quick commands independent of the networking and configuration stack."""

from pathlib import Path

CHANNELS = ("cli", "telegram", "mcp", "web")


def add_commands(commands):
    inbox = commands.add_parser(
        "inbox", help="browse tasks, saved answers and computers across channels"
    )
    inbox.add_argument("job_id", nargs="?", help="read a saved turn by ID")
    inbox.add_argument(
        "--explain",
        action="store_true",
        help="explain visible metadata only, without results or probes",
    )
    inbox.add_argument("--timeline", action="store_true", help="show status history for a job ID")
    inbox.add_argument("--device-file", type=Path, help="use only this delegated credential")
    inbox.add_argument("--channel", choices=CHANNELS)
    inbox.add_argument("--computer", help="filter by computer ID or configured domain")
    inbox.add_argument("--agent", help="filter by agent address")
    inbox.add_argument(
        "--status", choices=("running", "completed", "failed", "cancelled", "interrupted")
    )
    inbox.add_argument(
        "--delivery", choices=("waiting", "pending", "sending", "delivered", "failed", "unknown")
    )
    inbox.add_argument(
        "--attention",
        action="store_true",
        default=None,
        help="pending approvals, failures, interruptions and unconfirmed delivery",
    )
    inbox.add_argument("--before", metavar="ID", help="continue from next_before")
    inbox.add_argument("--limit", type=int, help="page size (1-50)")
    inbox.add_argument("--nodes", action="store_true", help="list computers and online agents")
    inbox.add_argument("--lang", choices=("en", "ru"), help="language for human-readable output")
    inbox.add_argument(
        "--watch", action="store_true", help="follow first-page changes (JSON Lines with --json)"
    )
    mode = inbox.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true")
    mode.add_argument("-i", "--interactive", action="store_true", help="browse pages in a terminal")

    devices = commands.add_parser("devices", help="manage personal device sessions")
    actions = devices.add_subparsers(dest="device_action", required=True)
    issue = actions.add_parser("issue", help="save a credential to a new private file")
    issue.add_argument("name", help="label for this device")
    issue.add_argument(
        "--out", type=Path, required=True, help="new file inside a private directory"
    )
    issue.add_argument("--ttl-minutes", type=int, default=15, help="1-60, default 15")
    issue.add_argument("--channel", choices=CHANNELS, action="append", help="repeat, default cli")
    issue.add_argument("--computer", help="restrict access to a computer ID or domain")
    issue.add_argument("--results", action="store_true", help="allow reading prompts and answers")
    issue.add_argument("--nodes", action="store_true", help="allow reading computer inventory")
    issue.add_argument("--json", action="store_true")
    pair = actions.add_parser("pair", help="pair a browser at the configured HTTPS origin")
    pair.add_argument("name", help="device label")
    pair.add_argument("--ttl-minutes", type=int, default=15, help="1-60, default 15")
    pair.add_argument("--channel", choices=CHANNELS, action="append", help="repeat, default web")
    pair.add_argument("--computer", help="restrict to a computer ID or domain")
    pair.add_argument("--results", action="store_true", help="allow reading prompts and answers")
    pair.add_argument("--nodes", action="store_true", help="allow reading computer inventory")
    pair.add_argument("--link", action="store_true", help="print a one-use link instead of a QR")
    pair.add_argument(
        "--control", action="store_true", help="manage this device's own tasks on --computer"
    )
    pair.add_argument(
        "--approve",
        action="store_true",
        help="one-time decisions (requires --control --results and web policy)",
    )
    pair.add_argument(
        "--handoff",
        action="store_true",
        help="send or receive one pending decision (requires --approve)",
    )
    pair.add_argument("--lang", choices=("en", "ru"))
    active = actions.add_parser("list", help="list active devices without credentials")
    active.add_argument("--json", action="store_true")
    revoke = actions.add_parser("revoke", help="terminate a session and its event streams")
    revoke.add_argument("device_id")
