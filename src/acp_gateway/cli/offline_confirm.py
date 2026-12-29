"""An optional one-shot question in the owner's foreground terminal.

The terminal is never a network endpoint. Only an opaque question belonging
to this live share can reach the local decision method. No input thread is
left running when the session is revoked or the owner closes the terminal.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import sys

from acp_gateway.cli.console import print_line
from acp_gateway.cli.offline import _print_task, _stamp


def require_terminal():
    if not (sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("--confirm-run requires an interactive terminal on this computer")


class Terminal:
    def __init__(self):
        self._text = ""

    def poll(self):
        """Read one short line without changing the terminal mode."""
        if sys.platform == "win32":
            import msvcrt

            for _ in range(64):
                if not msvcrt.kbhit():
                    break
                key = msvcrt.getwch()
                if key in ("\r", "\n"):
                    return self._text
                if key == "\b":
                    self._text = self._text[:-1]
                elif key in "0123456789abcdef" and len(self._text) < 6:
                    self._text += key
                else:
                    return ""
            return None

        import select

        fd = sys.stdin.fileno()
        if not select.select([fd], [], [], 0)[0]:
            return None
        raw = os.read(fd, 64)
        if not raw.endswith(b"\n"):
            return ""
        return raw[:-1].decode("ascii", errors="replace")


async def _answer(active, question):
    grant = active.grant
    challenge = secrets.token_hex(3)
    label = f"check agent {question.alias}" if question.alias is not None else "read test counters"
    print_line(f"Request from {question.peer} on {question.computer}: {label}.")
    print_line(f"Task {question.task_id}. No model call. No shell.")
    print_line(
        f"To approve once before {_stamp(question.expires)}, type {challenge} and press Enter."
    )
    print_line(
        "Any other answer or timeout declines. A disconnected peer may still read the result later."
    )
    sys.stdout.flush()
    terminal = Terminal()
    try:
        while grant.decision_live(question):
            answer = terminal.poll()
            if answer is not None:
                return answer == challenge and grant.decision_live(question)
            await asyncio.sleep(0.1)
    except (OSError, ValueError):
        pass
    return False


async def serve(active):
    """Continue watching for revocation even while the owner is reading."""
    closed = asyncio.create_task(active.wait_closed())
    try:
        while not closed.done() and active.grant.live():
            question = active.grant.pending
            if question is None:
                await asyncio.sleep(0.1)
                continue
            approve = await _answer(active, question)
            if active.grant.pending is not question:
                print_line("Task changed before approval. Use show for this ID.")
                break
            try:
                result = await active.decide(question, approve=approve)
            except (OSError, ValueError):
                print_line(
                    "No verified result. Check this ID on this computer before any new action."
                )
            else:
                if result is None:
                    print_line("Not approved. This share cannot request another run.")
                else:
                    _print_task(result)
            break
        await closed
    finally:
        closed.cancel()
        await asyncio.gather(closed, return_exceptions=True)
