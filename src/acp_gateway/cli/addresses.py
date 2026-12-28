"""Offline dispatcher connection plan and optional, independent setup step."""

import json

from acp_gateway.cli.console import print_line
from acp_gateway.connectors.addresses import domain, normalize_aliases, public_endpoint


def address_plan(settings):
    ingress = settings.connector
    host = ingress.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    scheme = "wss" if ingress.tls_cert else "ws"
    listen = f"{scheme}://{host}:{ingress.port}{ingress.connect_path}"
    pairing = ingress.enabled and settings.pairing.enabled
    url = ingress.public_url
    return {
        "enabled": ingress.enabled,
        "public_url": url,
        "listen": listen if ingress.enabled else None,
        "pairing_url": url.rstrip("/") + "/pair" if url and pairing else None,
        "pairing_path": ingress.connect_path.rstrip("/") + "/pair" if pairing else None,
        "aliases": dict(sorted(ingress.aliases.items())),
    }


def show_addresses(settings, *, as_json=False):
    data = address_plan(settings)
    if as_json:
        print(json.dumps(data, ensure_ascii=True, indent=2))
        return 0
    print_line("Dispatcher / connector addresses  (configuration only)")
    if data["listen"]:
        print_line("  Listener      " + "".join(c for c in data["listen"] if c.isprintable()))
    else:
        print_line("  Connector listener disabled")
    if data["public_url"]:
        print_line("  Public WSS    " + data["public_url"])
        if data["listen"] and not settings.connector.tls_cert:
            print_line("  A reverse proxy must terminate TLS before the WS listener.")
    else:
        print_line("  Public WSS    unset (set connector.public_url on the dispatcher)")
    if data["pairing_path"]:
        if data["pairing_url"]:
            print_line("  Pairing       " + data["pairing_url"])
        print_line("  Pairing path  " + data["pairing_path"])
    for name, target in data["aliases"].items():
        print_line(f"  {name}  ->  {target}")
    return 0


def _parse_aliases(value):
    aliases = {}
    if not value or value == "-":
        return aliases
    for part in value.split(","):
        name, sep, target = part.strip().partition("=")
        name = domain(name.strip())
        if not sep or name in aliases:
            raise ValueError("use unique names in domain=computer_id pairs")
        aliases[name] = target.strip()
    return normalize_aliases(aliases)


def edit_addresses(prompts, ingress):
    print_line("Publish only the connector and pairing paths through your WSS proxy.")
    print_line("The owner API stays on loopback. DNS records and certificates are external.")
    path = ingress.get("connect_path", "/connect")
    public = prompts.ask(
        "Public WSS URL or domain (- clears)",
        ingress.get("public_url") or "",
        lambda value: public_endpoint(value, path) if value not in {"", "-"} else None,
    )
    aliases = prompts.ask(
        "Computer names (desk.example.org=home, laptop.example.org=work, - clears)",
        ", ".join(f"{key}={value}" for key, value in ingress.get("aliases", {}).items()),
        _parse_aliases,
    )
    if public is None:
        ingress.pop("public_url", None)
    else:
        ingress["public_url"] = public
    if aliases:
        ingress["aliases"] = aliases
    else:
        ingress.pop("aliases", None)
