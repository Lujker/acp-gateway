"""A connector's untrusted, diagnostic-only route report inside its WSS session."""

import re
from dataclasses import dataclass
from typing import get_args

from acp_gateway.connectors.addresses import COMPUTER_ID
from acp_gateway.connectors.mesh_config import MAX_RELAYS, MAX_ROUTES
from acp_gateway.connectors.mesh_selection import OrderReason


@dataclass(frozen=True)
class ReportedRoute:
    via: tuple[str, ...]
    unavailable: int
    order_reason: OrderReason | None = None

    @classmethod
    def parse(cls, computer: str, header: str | None, order_reason: str | None = None):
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
            or (
                order_reason is not None
                and (len(path) < 2 or order_reason not in get_args(OrderReason))
            )
            or not all(re.fullmatch(COMPUTER_ID, node) for node in path)
        ):
            raise ValueError("invalid connection route report")
        return cls(tuple(path[1:]), int(number), order_reason)

    def export(self):
        result = {"via": list(self.via), "unavailable": self.unavailable}
        if self.order_reason is not None:
            result["order_reason"] = self.order_reason
        return result
