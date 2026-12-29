"""A connector's untrusted, diagnostic-only route report inside its WSS session."""

import re
from dataclasses import dataclass

from acp_gateway.connectors.addresses import COMPUTER_ID
from acp_gateway.connectors.mesh_config import MAX_RELAYS, MAX_ROUTES


@dataclass(frozen=True)
class ReportedRoute:
    via: tuple[str, ...]
    unavailable: int

    @classmethod
    def parse(cls, computer: str, header: str | None):
        if header is None:
            return None  # Older connector or a proxy stripped the optional report.
        number, _, nodes = header.partition(";")
        path = nodes.split(",")
        if (
            number not in {str(n) for n in range(MAX_ROUTES + 1)}
            or len(path) > MAX_RELAYS + 1
            or path[0] != computer
            or bool(int(number)) != (len(path) > 1)
            or len(set(path)) != len(path)
            or not all(re.fullmatch(COMPUTER_ID, node) for node in path)
        ):
            raise ValueError("invalid connection route report")
        return cls(tuple(path[1:]), int(number))

    def export(self):
        return {"via": list(self.via), "unavailable": self.unavailable}
