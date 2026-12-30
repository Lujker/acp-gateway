"""Separate advertised WSS locations from stable, already-enrolled computer IDs."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from types import MappingProxyType
from urllib.parse import urlsplit

COMPUTER_ID = r"[a-z][a-z0-9_-]{0,63}"
# Dotted names cannot collide with an existing computer ID. Schema limits are
# repeated at the untrusted HTTP boundary, before lookup in the address book.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_DNS = rf"(?:{_LABEL}\.)+{_LABEL}"
COMPUTER_REF = rf"(?:{COMPUTER_ID}|{_DNS})"
AGENT_REF = rf"(?:{COMPUTER_REF}/)?[a-z][a-z0-9_]{{0,31}}"


def domain(value: str) -> str:
    """An explicit ASCII DNS name, including A-labels. No wildcards or IP aliases."""
    if (
        not isinstance(value, str)
        or len(value) > 253
        or not re.fullmatch(_DNS, value)
        or not re.search("[A-Za-z]", value.rsplit(".", 1)[-1])
        or re.fullmatch(r"(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+))*", value)
    ):
        raise ValueError("use a complete ASCII domain name such as desktop.example.org")
    return value.lower()


def normalize_aliases(mapping: Mapping[str, str]) -> dict[str, str]:
    if len(mapping) > 1024:
        raise ValueError("too many computer names")
    normalized = {}
    for raw, target in mapping.items():
        name = domain(raw)
        if name in normalized:
            raise ValueError("duplicate computer name (names are case-insensitive)")
        if not isinstance(target, str) or not re.fullmatch(COMPUTER_ID, target):
            raise ValueError("an alias must point directly to a stable computer ID")
        normalized[name] = target
    return normalized


class AddressBook:
    """Resolve only configured names. No network lookup and no chaining or enrollment."""

    def __init__(self, mapping: Mapping[str, str] | None = None):
        self._mapping = MappingProxyType(normalize_aliases(mapping or {}))
        names: dict[str, list[str]] = {}
        for name, target in sorted(self._mapping.items()):
            names.setdefault(target, []).append(name)
        self._names = names

    def names(self, computer_id: str) -> list[str]:
        return list(self._names.get(computer_id, ()))

    def computer(self, value: str) -> str:
        if re.fullmatch(COMPUTER_ID, value):
            return value
        try:
            return self._mapping[domain(value)]
        except KeyError:
            raise ValueError("unknown computer name") from None

    def agent(self, value: str) -> str:
        computer, sep, alias = value.rpartition("/")
        if not re.fullmatch("[a-z][a-z0-9_]{0,31}", alias):
            raise ValueError("invalid agent alias")
        return f"{self.computer(computer)}/{alias}" if sep else alias


def validate_connect_path(path: str) -> str:
    if (
        not isinstance(path, str)
        or len(path) > 1024
        or not re.fullmatch(r"/[A-Za-z0-9/_~.-]*", path)
        or any(part in {".", ".."} for part in path.split("/"))
        or "//" in path
    ):
        raise ValueError("connection path must be an absolute URL path without query or traversal")
    return path


def validate_url(url: str):
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in {"ws", "wss"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or any(c.isspace() for c in url)
            or (parts.port is not None and not 1 <= parts.port <= 65535)
        ):
            raise ValueError
        validate_connect_path(parts.path or "/")
    except ValueError:
        raise ValueError(
            "dispatcher URL must be ws:// or wss://host[:port][/path] without credentials or query"
        ) from None
    return parts


def public_endpoint(value: str, connect_path: str) -> str:
    """Canonical advertised WSS address. A reverse proxy may rewrite the path."""
    try:
        if (
            not isinstance(value, str)
            or not value.isascii()
            or not value.isprintable()
            or any(c in value for c in "?#%\\")
            or len(value) > 1400
        ):
            raise ValueError
        parts = validate_url(value if "://" in value else "wss://" + value)
        if parts.scheme != "wss":
            raise ValueError
        host = parts.hostname
        port = f":{parts.port}" if parts.port is not None else ""
        literal = f"[{host}]" if ":" in host else host
        if parts.netloc.lower() != literal + port:
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            literal = domain(host)
        else:
            literal = f"[{address}]" if address.version == 6 else str(address)
        return f"wss://{literal}{port}{validate_connect_path(parts.path or connect_path)}"
    except ValueError:
        raise ValueError(
            "use a domain or wss://host[:port][/path] without credentials, query or fragment"
        ) from None


def client_endpoint(value: str) -> str:
    """Support bare destinations without changing existing explicit WS(S) recipes."""
    if "://" not in value:
        return public_endpoint(value, "/connect")
    validate_url(value)
    return value


def mesh_endpoint(value: str) -> str:
    """Preserve the exact registration path when opting in to mesh.

    A bare domain is shorthand for /connect. An explicit wss://host always
    meant the root resource, even before mesh was enabled.
    """
    return public_endpoint(client_endpoint(value), "/")
