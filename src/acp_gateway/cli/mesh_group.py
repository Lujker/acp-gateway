"""Group administration by explicit local files. No directory discovery or dial."""

from argparse import Action, ArgumentError
from pathlib import Path


class SingleChoice(Action):
    """Do not silently replace an earlier consent, role or destination."""

    def __call__(self, parser, namespace, values, option_string=None):
        seen = vars(namespace).setdefault("_mesh_choices", set())
        if self.dest in seen:
            raise ArgumentError(self, "specify this option only once")
        seen.add(self.dest)
        setattr(namespace, self.dest, values)


def add_commands(actions):
    app = actions.add_parser(
        "group",
        help="compare and manage a local signed group of paired devices",
        description="Local membership only. Leaves listeners, relays and tasks unchanged.",
    )
    commands = app.add_subparsers(dest="group_action", required=True)

    def action(name, description, *, output=False):
        item = commands.add_parser(
            name, help=description, description=description, allow_abbrev=False
        )
        item.add_argument("--lang", choices=("en", "ru"))
        item.add_argument("--json", action="store_true", help="show public status as JSON")
        if output:
            item.add_argument(
                "--out",
                action=SingleChoice,
                type=Path,
                required=True,
                help="new file inside a private local directory",
            )
        return item

    action(
        "identity",
        "create or export this paired PC's private registration file for its dispatcher",
        output=True,
    )
    invite = action(
        "invite",
        "propose a new revision on the dispatcher, replacing the previous one",
        output=True,
    )
    invite.add_argument("name")
    invite.add_argument(
        "--member",
        action="append",
        nargs=2,
        metavar=("FILE", "ROLES"),
        required=True,
        help="repeat for 2-16 members. Comma-separated worker,controller,viewer,relay,custodian",
    )
    invite.add_argument(
        "--ttl",
        action=SingleChoice,
        type=int,
        default=3600,
        help="maximum membership in seconds, 1..86400",
    )
    inspect = action(
        "inspect", "show the signed proposal for independent comparison on each device"
    )
    inspect.add_argument("offer", type=Path)
    inspect.add_argument(
        "--qr", action="store_true", help="display the comparison code in a terminal"
    )
    for name in ("accept", "decline"):
        reply = action(
            name, f"{name} one independently compared invitation on this PC", output=True
        )
        reply.add_argument("offer", type=Path)
        reply.add_argument(
            "--compare",
            action=SingleChoice,
            required=True,
            metavar="CODE",
            help="full code from the trusted owner screen",
        )
        if name == "accept":
            reply.add_argument(
                "--roles",
                action=SingleChoice,
                required=True,
                help="repeat all roles accepted on this PC, comma-separated",
            )
            reply.add_argument(
                "--ttl",
                action=SingleChoice,
                type=int,
                default=3600,
                help="local upper bound in seconds, 1..86400",
            )
    finish = action(
        "finish", "verify every response and finalize the group on the dispatcher", output=True
    )
    finish.add_argument("name")
    finish.add_argument(
        "--vote",
        type=Path,
        required=True,
        action="append",
        help="one response file, repeat for each member",
    )
    action("apply", "record a final grant or signed retirement on this PC").add_argument(
        "document", type=Path
    )
    action("status", "show membership on this PC").add_argument("name")
    check = action("check", "preview the role combination only, without contacting any device")
    check.add_argument("name")
    check.add_argument("peer")
    check.add_argument("operation", choices=("request", "view", "carry", "transit"))
    check.add_argument("--incoming", action="store_true", help="check the peer as sender")
    action("leave", "end membership locally even without the dispatcher").add_argument("name")
    action(
        "retire", "sign a new revision closing the group for every member", output=True
    ).add_argument("name")
    export = action(
        "export", "recover the saved response or grant without extending it", output=True
    )
    export.add_argument("name")
    export.add_argument(
        "--issuer", action="store_true", help="recover the dispatcher copy, including retirement"
    )


def _roles(text):
    from acp_gateway.connectors.mesh_group import ROLES

    chosen = tuple(sorted(text.split(",")))
    if len(set(chosen)) != len(chosen) or any(value not in ROLES for value in chosen):
        raise ValueError("use each valid role once")
    return chosen


def _describe(packet):
    from acp_gateway.connectors import mesh_group as g

    if isinstance(packet, g.Registration):
        return {"state": "identity", **packet.device.model_dump()}
    if isinstance(packet, g.Vote):
        return {
            "state": "approved" if packet.approve else "declined",
            "computer": packet.computer,
            "code": packet.code,
        }
    body = packet.body
    result = {"group": body.group, "revision": body.revision}
    if isinstance(packet, g.Retirement):
        return {**result, "state": "retired"}
    if isinstance(packet, g.Grant):
        return {**result, "state": "active", "code": packet.offer.code, "until": body.until}
    return {
        **result,
        "state": "proposed",
        "code": packet.code,
        "issuer": body.issuer,
        "created": body.created,
        "confirm_by": body.confirm_by,
        "until": body.until,
        "members": [
            {**member.device.model_dump(), "roles": member.roles, "generation": member.generation}
            for member in body.members
        ],
    }


def _issue(cfg, args):
    from acp_gateway.cli.mesh_group_files import read
    from acp_gateway.connectors import mesh_group as g
    from acp_gateway.connectors import mesh_membership as groups

    data = cfg.settings.resolved_data_dir()
    match args.group_action:
        case "identity":
            return groups.identity(cfg)
        case "invite":
            if not 2 <= len(args.member) <= g.MAX_MEMBERS:
                raise ValueError("expected 2 to 16 participants")
            participants = [
                (read(Path(path), g.Registration), _roles(roles)) for path, roles in args.member
            ]
            return groups.invite(data, args.name, participants, ttl=args.ttl)
        case "accept" | "decline":
            offer = read(args.offer, g.Offer)
            approve = args.group_action == "accept"
            return groups.decide(
                cfg,
                offer,
                args.compare,
                approve=approve,
                cap=args.ttl if approve else g.MAX_TERM,
                expected_roles=_roles(args.roles) if approve else None,
            )
        case "finish":
            if len(args.vote) > g.MAX_MEMBERS:
                raise ValueError("too many responses")
            return groups.finish(data, args.name, [read(path, g.Vote) for path in args.vote])
        case "retire":
            return groups.retire(data, args.name)
        case "export":
            return (
                groups.issuer_copy(data, args.name)
                if args.issuer
                else groups.member_copy(cfg, args.name)
            )
    raise ValueError("unknown group document")


def _execute(cfg, args):
    from acp_gateway.cli.mesh import local_checks
    from acp_gateway.cli.mesh_group_files import output, read
    from acp_gateway.connectors import mesh_group as g
    from acp_gateway.connectors import mesh_membership as groups

    match args.group_action:
        case "inspect":
            return _describe(read(args.offer, g.Offer))
        case "apply":
            document = read(args.document, g.Grant, g.Retirement)
            groups.apply(cfg, document)
            return groups.status(cfg, document.body.group)
        case "check":
            with local_checks():
                matched = groups.eligible(
                    cfg, args.name, args.peer, args.operation, incoming=args.incoming
                )
            return {"state": "preview", "compatible": matched}
        case "leave":
            groups.leave(cfg.settings.resolved_data_dir(), args.name)
            return {"state": "left"}
        case "status":
            with local_checks():
                return groups.status(cfg, args.name)
        case _:
            with output(args.out) as write:
                packet = _issue(cfg, args)
                write(packet)
            return _describe(packet)


def run(cfg, args):
    import sys

    from pydantic import ValidationError

    from acp_gateway.cli.mesh_group_view import show

    qr = getattr(args, "qr", False)
    if qr and (args.json or not sys.stdout.isatty()):
        raise ValueError("QR requires an interactive text terminal")
    try:
        info = _execute(cfg, args)
    except ValidationError:
        raise ValueError("invalid group or participant details") from None
    show(info, args.lang, as_json=args.json, qr=qr)
    return 0
