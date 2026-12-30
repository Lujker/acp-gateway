"""Cross-check the real Python report encoder and Java wire reader without an SDK."""

import base64
import itertools
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

from acp_gateway.connectors import offline_access, offline_wire

ROOT = Path(__file__).resolve().parent
PACKAGE = "io.github.lujker.acpgw.lan"
PATH = Path(*PACKAGE.split("."))
STATES = (
    "prepared",
    "queued",
    "succeeded",
    "failed",
    "cancelled",
    "expired",
    "unknown",
)
NAMES = {"show": "SHOW", "run": "RUN", "cancel": "CANCEL", "request": "ASK"}
COUNT = {"passed": 1_000_000_000, "failed": 7, "skipped": 0}
NOW = 1_798_000_000


def observations():
    for state in STATES:
        yield state, "show", None, 0, None, 1
        for actions, ttl, generation in itertools.product(
            (1, 3, 5, 7, 9, 13), (60, 300, 600), (1, 2)
        ):
            if state == "prepared":
                buttons = actions
            elif state == "queued":
                buttons = actions & 5
            else:
                buttons = 1
            yield state, "show", actions, ttl, generation, buttons
    for status in ("succeeded", "failed", "unknown", "cancelled"):
        yield status, "run", 3, 300, 3, 1
    yield "cancelled", "cancel", 5, 300, 3, 1
    yield "prepared", "request", 9, 300, 3, 17


def vector(number, sample):
    state, command, rights, ttl, generation, flags = sample
    key = f"{number:032x}"
    task = dict(
        task_id=key,
        action="test-report",
        state=state,
        created_at=NOW - 90,
        expires_at=NOW + 90,
        updated_at=NOW,
    )
    counts = COUNT if state == "succeeded" else dict.fromkeys(COUNT, 0)
    if state == "succeeded":
        task["result"] = counts
    if command == "request":
        task["confirmation"] = "requested"
    nonce = number.to_bytes(16, "little")
    packet = offline_wire.request(nonce, command, key)
    if rights is None:
        reply = offline_wire.response(packet, task)
        left = (0, 0)
    else:
        tag = bytes([generation]) * 16
        left = (ttl - 15, 75)
        grant = SimpleNamespace(
            issued=NOW - 10,
            expires=NOW - 10 + ttl,
            permissions={name for bit, name in enumerate(NAMES) if rights & (1 << bit)},
            confirmation="pending" if command == "request" else None,
            remaining=lambda now, end: left,
        )
        packet += bytes(16) if command == "show" else tag
        reply = offline_access.response(packet, task, tag, grant, now=NOW)
    summary = ",".join(
        map(str, (key, state, NOW - 90, NOW + 90, NOW, *counts.values(), flags, *left))
    )
    return " ".join(
        (
            key,
            NAMES[command],
            base64.b64encode(packet).decode("ascii"),
            base64.b64encode(reply).decode("ascii"),
            summary,
        )
    )


def main():
    javac, java = shutil.which("javac"), shutil.which("java")
    if not javac or not java:
        raise SystemExit("A JDK with Java 11 support is required")
    with tempfile.TemporaryDirectory() as output:
        subprocess.run(  # noqa: S603 - fixed sources in this checkout, no shell
            [
                javac,
                "--release",
                "11",
                "-encoding",
                "UTF-8",
                "-proc:none",
                "-d",
                output,
                ROOT / "src/main/java" / PATH / "ReportData.java",
                ROOT / "src/main/java" / PATH / "Report.java",
                ROOT / "src/test/java" / PATH / "DesktopAnswers.java",
            ],
            check=True,
            timeout=60,
        )
        lines = [vector(i, x) for i, x in enumerate(observations(), 1)]
        subprocess.run(  # noqa: S603 - only the compiled test driver and synthetic lines
            [java, "-cp", output, PACKAGE + ".DesktopAnswers"],
            input="\n".join(lines) + "\n",
            check=True,
            text=True,
            timeout=30,
        )


if __name__ == "__main__":
    main()
