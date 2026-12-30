"""Closed set of local queues shared by the publisher and the elapsed clock."""

from enum import StrEnum
from typing import LiteralString


class Queue(StrEnum):
    REPORTS = "offline_publication"
    CHECKS = "offline_agent_publication"

    def sql(self, template: LiteralString) -> str:
        """Only these built-in identifiers vary. All data uses bound parameters."""
        agent = self is Queue.CHECKS
        return template.format(
            queue=self.value,
            jobs="offline_agent_checks" if agent else "tasks",
            prefix="agent_" if agent else "",
        )
