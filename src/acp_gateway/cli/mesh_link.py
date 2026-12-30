"""Private file exchange for one discovery pair. No network commands."""

from pathlib import Path

from acp_gateway.cli.mesh_group import SingleChoice


def add_commands(actions):
    app = actions.add_parser(
        "link",
        help="agree on a discovery pair within an approved device group",
        description="Local documents only. No listener, discovery traffic or task permission.",
    )
    commands = app.add_subparsers(dest="link_action", required=True)

    def action(name, description, *, output=True):
        item = commands.add_parser(
            name, help=description, description=description, allow_abbrev=False
        )
        item.add_argument("name", help="active group name")
        item.add_argument("--lang", choices=("en", "ru"))
        item.add_argument("--json", action="store_true", help="show public status as JSON")
        if output:
            item.add_argument(
                "--out",
                action=SingleChoice,
                type=Path,
                required=True,
                help="new private local file",
            )
        return item

    consent = action("agree", "allow one direction for discovery with an already pinned peer")
    consent.add_argument("peer")
    consent.add_argument(
        "--as",
        action=SingleChoice,
        dest="role",
        choices=("client", "relay"),
        required=True,
        help="the role of this computer in the pair",
    )
    for verb, description, document in (
        ("seal", "on the client, seal a fresh key to the relay after both agree", "RELAY_CONSENT"),
        ("forward", "on the dispatcher, verify the client envelope for delivery", "ENVELOPE"),
        ("receive", "on the relay, verify delivery and acknowledge receipt", "TICKET"),
        ("confirm", "on the dispatcher, confirm the matching receipt", "RECEIPT"),
        ("apply", "on each PC, record the confirmation locally", "CONFIRMATION"),
    ):
        action(verb, description, output=verb != "apply").add_argument(
            "document", type=Path, metavar=document
        )
    action("status", "show the local decision and group limit", output=False).add_argument("peer")
    action("revoke", "withdraw locally for this revision", output=False).add_argument("peer")
    copy = action("export", "recover the last saved document without creating a new key")
    copy.add_argument("peer", help="peer ID on a PC, client ID on the dispatcher")
    copy.add_argument(
        "--to", action=SingleChoice, metavar="RELAY", help="on the dispatcher give the relay ID too"
    )


def _issue(cfg, args):
    from acp_gateway.cli.mesh_group_files import read
    from acp_gateway.connectors import mesh_link as docs
    from acp_gateway.connectors import mesh_link_exchange as exchange

    data = cfg.settings.resolved_data_dir()
    name = args.name
    match args.link_action:
        case "agree":
            return exchange.agree(cfg, name, args.peer, as_relay=args.role == "relay")
        case "seal":
            return exchange.seal(cfg, name, read(args.document, docs.Consent))
        case "forward":
            return exchange.forward(data, name, read(args.document, docs.Envelope))
        case "receive":
            return exchange.receive(cfg, name, read(args.document, docs.Ticket))
        case "confirm":
            return exchange.confirm(data, name, read(args.document, docs.Receipt))
        case "export":
            if args.to is not None:
                return exchange.issuer_copy(data, name, args.peer, args.to)
            return exchange.member_copy(cfg, name, args.peer)
    raise ValueError("unknown discovery operation")


def _public(doc):
    from acp_gateway.connectors import mesh_link as docs

    match doc:
        case docs.Consent():
            scope, state = doc.body.scope, "agreed"
        case docs.Envelope():
            scope, state = doc.scope, "sent"
        case docs.Ticket():
            scope, state = doc.envelope.scope, "forwarded"
        case docs.Receipt():
            scope, state = doc.body.scope, "received"
        case docs.Confirmation():
            scope, state = doc.receipt.body.scope, "confirmed"
        case _:
            raise ValueError("unknown discovery document")
    return {"state": state, "client": scope.client, "relay": scope.relay}


def _execute(cfg, args):
    from acp_gateway.cli.mesh import local_checks
    from acp_gateway.cli.mesh_group_files import output, read
    from acp_gateway.connectors import mesh_link as docs
    from acp_gateway.connectors import mesh_link_exchange as exchange

    match args.link_action:
        case "apply":
            final = read(args.document, docs.Confirmation)
            exchange.apply(cfg, args.name, final)
            return {**_public(final), "state": "ready"}
        case "status":
            with local_checks():
                return exchange.status(cfg, args.name, args.peer)
        case "revoke":
            exchange.revoke(cfg, args.name, args.peer)
            return {"state": "revoked"}
        case _:
            with output(args.out) as write:
                document = _issue(cfg, args)
                write(document)
            return _public(document)


_MESSAGES = {
    "agreed": ("Local consent saved", "Согласие записано"),
    "sent": ("Encrypted file ready for the dispatcher", "Пакет готов для диспетчера"),
    "forwarded": ("File ready for the relay", "Пакет готов для посредника"),
    "received": ("Receipt ready for the dispatcher", "Квитанция готова для диспетчера"),
    "confirmed": ("Confirmation ready for both PCs", "Подтверждение готово для обоих ПК"),
    "ready": ("Local confirmation recorded", "Подтверждение записано на этом ПК"),
    "revoked": ("Withdrawn on this PC", "Согласие отозвано на этом ПК"),
}


def run(cfg, args):
    import json
    import locale
    from datetime import UTC, datetime

    from pydantic import ValidationError

    from acp_gateway.cli.console import print_line

    try:
        info = _execute(cfg, args)
    except ValidationError:
        raise ValueError("invalid discovery document") from None
    if args.json:
        print_line(json.dumps(info, sort_keys=True))
        return 0
    ru = (args.lang or locale.getlocale()[0] or "en").lower().startswith("ru")
    print_line(_MESSAGES[info["state"]][ru])
    if "client" in info:
        print_line(f"{info['client']} -> {info['relay']}")
    if "group" in info:
        dt = datetime.fromtimestamp(info["valid_until"], UTC)
        label = "Срок до" if ru else "Deadline"
        print_line(f"{info['group']} · v{info['revision']} · {label} {dt:%Y-%m-%d %H:%M:%S} UTC")
    print_line(
        "Поиск этой командой не включён. Ручные пары сохранены."
        if ru
        else "This command does not start discovery. Manual pairs are unchanged."
    )
    return 0
