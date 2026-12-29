"""An owner's answer stays on their own foreground terminal."""

from argparse import ArgumentParser
from types import SimpleNamespace

import pytest

from acp_gateway.cli import offline
from acp_gateway.cli.offline_confirm import Terminal, require_terminal, serve
from acp_gateway.connectors.offline_grant import Request

JOB = "ab" * 16


@pytest.mark.parametrize("agent", [False, True])
def test_no_implicit_consent_or_combined_run_modes(agent, capsys):
    parser = ArgumentParser()
    offline.add_commands(parser.add_subparsers())
    prefix = ["offline"] + (["agent"] if agent else [])
    args = [
        *prefix,
        "share",
        JOB,
        "--with",
        "home",
        "--link",
        "lo",
        "192.168.10.0/24",
        "--fingerprint",
        "AA" * 32,
    ]
    base = parser.parse_args(args)
    assert not base.allow_run and not base.confirm_run
    with pytest.raises(SystemExit):
        parser.parse_args([*args, "--allow-run", "--confirm-run"])
    pending = parser.parse_args([*args, "--confirm-run", "--allow-cancel"])
    assert pending.confirm_run and pending.allow_cancel and not pending.allow_run
    with pytest.raises(ValueError, match="terminal"):
        require_terminal()
    # Must refuse pipes before opening a listener or invalidating an existing share.
    with pytest.raises(ValueError, match="terminal"):
        offline.run(None, pending)
    for name in ("approve", "decide"):
        with pytest.raises(SystemExit):
            parser.parse_args(
                [*prefix, "remote", "mini", name, JOB, "--link", "lo", "192.168.10.0/24"]
            )
    remote = parser.parse_args(
        [*prefix, "remote", "mini", "request", JOB, "--link", "lo", "192.168.10.0/24"]
    )
    assert remote.operation == "request"
    offline._print_task(
        {
            "computer": "mini",
            "task_id": JOB,
            "state": "prepared",
            "confirmation": "requested",
            "action": "agent-check" if agent else "test-report",
            "expires_at": 100,
        },
        remote=True,
    )
    answer = capsys.readouterr().out
    assert "confirmation" in answer and "show" in answer and JOB in answer


@pytest.mark.parametrize(
    "answer", ["match", "enter", "extra", "unknown", "timeout", "input-error", "cancelled"]
)
async def test_exact_fresh_local_answer_only(monkeypatch, answer, capsys):
    import asyncio

    from acp_gateway.cli import offline_confirm

    received = []
    req = Request("target", "my-remote", JOB, "myagent", 1_800_000_000, None)
    closed = asyncio.Event()
    calls = 0

    def poll(self):
        nonlocal calls
        calls += 1
        if answer == "input-error":
            raise OSError("private-terminal")
        if answer == "timeout":
            return None
        return {
            "match": "a234bc",
            "enter": "",
            "unknown": "yes",
            "extra": "a234bc1",
            "cancelled": "a234bc",
        }[answer]

    async def decide(q, *, approve):
        received.append((q, approve))
        closed.set()
        if approve:
            return {
                "task_id": JOB,
                "computer": "target",
                "state": "succeeded",
                "action": "agent-check",
                "updated_at": 1_798_588_800,
                "result": {"endpoint": "reachable", "model": "unverified"},
            }

    def live(q):
        return not (calls and answer in ("timeout", "cancelled"))

    monkeypatch.setattr(offline_confirm.secrets, "token_hex", lambda n: "a234bc")
    monkeypatch.setattr(Terminal, "poll", poll)
    grant = SimpleNamespace(pending=req, decision_live=live, live=lambda: not closed.is_set())
    active = SimpleNamespace(grant=grant, wait_closed=closed.wait, decide=decide)
    await asyncio.wait_for(serve(active), timeout=2)
    assert received == [(req, answer == "match")]
    out = capsys.readouterr().out
    assert all(t in out for t in (JOB, "target", "my-remote", "myagent", "a234bc"))
    assert "private-terminal" not in out
    assert ("succeeded" in out) == (answer == "match")


@pytest.mark.skipif(__import__("sys").platform != "linux", reason="Linux pseudo-terminal")
def test_terminal_reads_only_a_complete_line_from_an_isolated_tty(monkeypatch):
    import os
    import sys

    master, client = os.openpty()
    try:
        with os.fdopen(client, "r", encoding="utf-8") as tty:
            monkeypatch.setattr(sys, "stdin", tty)
            poll = Terminal().poll
            assert poll() is None
            os.write(master, b"fe")
            assert poll() is None
            os.write(master, b"1034\n")
            assert poll() == "fe1034"
            assert poll() is None
    finally:
        os.close(master)


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ("a20b3c\r", "a20b3c"),
        ("a2X", ""),
        ("af\b1\r", "a1"),
        ("\r", ""),
        ("\x00", ""),
        ("a" * 7, ""),
    ],
)
def test_windows_keys_without_reading_the_real_keyboard(monkeypatch, keys, expected):
    import sys
    from collections import deque

    from acp_gateway.cli import offline_confirm

    queue = deque(keys)
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(kbhit=lambda: len(queue), getwch=queue.popleft)
    )
    monkeypatch.setattr(offline_confirm, "sys", SimpleNamespace(platform="win32"))
    assert Terminal().poll() == expected
