"""Private, bounded connector receipts. A receipt can never execute a command."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from acp_gateway.connectors.protocol import (
    MAX_RECEIPT_BYTES,
    RECEIPT_TTL,
    Hello,
    ProtocolError,
    ReceiptReply,
    ReceiptRequest,
    TurnTicket,
)
from acp_gateway.log import get_logger, redact_text


def session_tag(session: str) -> str:
    return hashlib.sha256(session.encode()).hexdigest()


def _prepare(path: Path) -> None:
    directory = path.parent
    if os.name == "nt":
        from acp_gateway.windows_acl import check_private_paths, ensure_private_directory

        check_private_paths([], directories=[directory.parent], purpose="Turn recovery")
        ensure_private_directory(directory)
    else:
        # A writable parent would allow replacement of the whole database.
        parent = directory.parent.lstat()
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or parent.st_mode & 0o022
        ):
            raise ValueError("receipt data directory must not allow shared writes")
        directory.mkdir(mode=0o700, exist_ok=True)
        owner = directory.lstat()
        if not stat.S_ISDIR(owner.st_mode) or owner.st_uid != os.getuid() or owner.st_mode & 0o077:
            raise ValueError("receipt directory must be private")
    files = []
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        if candidate.is_symlink():
            raise ValueError("unsafe receipt file")
        if not candidate.exists():
            if suffix:
                continue
            candidate.touch(mode=0o600, exist_ok=False)
        info = candidate.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe receipt file")
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("receipt file must be private")
        files.append(candidate)
    if os.name == "nt":
        check_private_paths(
            files, directories=[directory, directory.parent], purpose="Turn recovery"
        )


class ReceiptJournal:
    """One writer under the connector process lock. Never retain prompts or raw RPCs."""

    def __init__(self, path: Path, *, capacity: int = 4096):
        if type(capacity) is not int or not 1 <= capacity <= 4096:
            raise ValueError("invalid receipt capacity")
        path = path.absolute()
        _prepare(path)
        self.capacity = capacity
        self.conn = sqlite3.connect(path, timeout=0, isolation_level=None)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode=DELETE")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.execute("PRAGMA secure_delete=ON")
            self.conn.execute("PRAGMA max_page_count=12288")
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS receipts (
                    attempt TEXT PRIMARY KEY, binding BLOB NOT NULL, owner_job BLOB UNIQUE NOT NULL,
                    expires INTEGER NOT NULL, answer_until INTEGER NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending','unknown','ready','acked')),
                    answer TEXT, CHECK((state='ready')=(answer IS NOT NULL))
                );
                CREATE INDEX IF NOT EXISTS expire_receipts ON receipts(expires);
            """)
            self.expire()
            self.conn.execute("UPDATE receipts SET state='unknown' WHERE state='pending'")
        except BaseException:
            self.close()
            raise

    def close(self):
        self.conn.close()

    def expire(self, *, now=None):
        now = now if now is not None else time.time()
        # A clock difference must never reopen admission for a ticket whose
        # local answer has already expired. Keep the marker until ticket expiry.
        self.conn.execute(
            "UPDATE receipts SET state='unknown', answer=NULL WHERE answer_until<=? "
            "AND state IN ('pending','ready')",
            (now,),
        )
        self.conn.execute("DELETE FROM receipts WHERE expires<=?", (now,))

    async def cleanup(self):
        while True:
            await asyncio.sleep(300)
            try:
                self.expire()
            except sqlite3.Error:
                get_logger(__name__).warning("receipt cleanup deferred")

    def bind(self, hello: Hello, url: str, credential: str) -> LocalReceipts:
        return LocalReceipts(self, hello, url, credential)


class LocalReceipts:
    def __init__(self, journal: ReceiptJournal, hello: Hello, url: str, credential: str):
        self.journal = journal
        self._scope = hmac.digest(
            credential.encode(),
            json.dumps(["acpgw.receipts.v1", hello.computer_id, url]).encode(),
            "sha256",
        )
        self.update_profiles(hello.agents)

    def update_profiles(self, agents):
        self._profiles = {a.alias: a.model_dump_json() for a in agents}

    def _binding(self, ticket):
        profile = self._profiles.get(ticket.alias)
        if profile is None:
            return None
        return hmac.digest(
            self._scope, (profile + "\n" + ticket.model_dump_json()).encode(), "sha256"
        )

    def capture(self, alias, stream):
        return Capture(self, alias, stream)

    def reserve(self, ticket):
        now = int(time.time())
        binding = self._binding(ticket)
        if binding is None or not now < ticket.until <= now + RECEIPT_TTL + 300:
            raise ProtocolError("invalid result ticket")
        try:
            self.journal.expire(now=now)
            # Retain spent markers through expiry. Even a changed attempt ID
            # must not make the same job executable again.
            cursor = self.journal.conn.execute(
                "INSERT INTO receipts (attempt, binding, owner_job, expires, answer_until, state) "
                "SELECT ?,?,?,?,?,'pending' WHERE (SELECT count(*) FROM receipts) < ?",
                (
                    ticket.attempt.hex,
                    binding,
                    hmac.digest(self._scope, ticket.job_id.encode(), "sha256"),
                    ticket.until,
                    min(ticket.until, now + RECEIPT_TTL),
                    self.journal.capacity,
                ),
            )
        except sqlite3.Error:
            raise ProtocolError("cannot reserve result receipt") from None
        if not cursor.rowcount:
            raise ProtocolError("receipt capacity reached")
        return binding

    def finish(self, ticket, binding, answer):
        try:
            self.journal.conn.execute(
                "UPDATE receipts SET state=?, answer=? WHERE attempt=? AND binding=? "
                "AND answer_until>? AND state='pending'",
                (
                    "ready" if answer else "unknown",
                    answer or None,
                    ticket.attempt.hex,
                    binding,
                    time.time(),
                ),
            )
        except sqlite3.Error:
            # The agent may already have run. Keep the ordinary live response
            # flowing, and never retry the turn to compensate for a lost receipt.
            get_logger(__name__).warning("could not save final result receipt")

    def reply(self, request: ReceiptRequest) -> ReceiptReply:
        ticket = request.ticket
        key = (ticket.attempt.hex, self._binding(ticket), time.time())
        answer, state = None, "missing"
        try:
            if request.action == "ack":
                self.journal.conn.execute(
                    "UPDATE receipts SET state='acked',answer=NULL "
                    "WHERE attempt=? AND binding=? AND expires>?",
                    key,
                )
            row = self.journal.conn.execute(
                "SELECT state, answer FROM receipts WHERE attempt=? AND binding=? "
                "AND answer_until>?",
                key,
            ).fetchone()
            if row:
                state, answer = row["state"], row["answer"]
        except sqlite3.Error:
            state = "unknown"
        return ReceiptReply(
            epoch=request.epoch, request=request.request, ticket=ticket, state=state, answer=answer
        )


@dataclass
class _Turn:
    ref: TurnTicket
    session: str
    binding: bytes = field(repr=False)
    content: bytearray | None = field(default_factory=bytearray, repr=False)

    def add(self, content):
        if self.content is None:
            return
        text = (
            content.get("text")
            if isinstance(content, dict) and content.get("type") == "text"
            else None
        )
        if not isinstance(text, str) or len(text) > MAX_RECEIPT_BYTES:
            self.content = None
            return
        raw = text.encode("utf-8")
        if len(raw) + len(self.content) > MAX_RECEIPT_BYTES:
            self.content = None
        else:
            self.content.extend(raw)

    def final_text(self, message):
        result = message.get("result")
        if not self.content or "error" in message or not isinstance(result, dict):
            return None
        meta = result.get("_meta") or {}
        flags = meta.get("acp-gateway", {}) if isinstance(meta, dict) else None
        if (
            result.get("stopReason") != "end_turn"
            or not isinstance(flags, dict)
            or flags.get("turnFailed")
        ):
            return None
        text = redact_text(self.content.decode())
        return text if len(text.encode()) <= MAX_RECEIPT_BYTES else None


class Capture:
    """Correlate only in-flight ACP prompts on this exact stream, in memory."""

    def __init__(self, owner: LocalReceipts, alias: str, stream: UUID):
        self._owner, self._alias, self._stream = owner, alias, stream
        self._requests: dict[int | str, _Turn] = {}
        self._sessions: dict[str, _Turn] = {}

    def start(self, message, ticket: TurnTicket):
        request = message.get("id")
        params = message.get("params")
        session = params.get("sessionId") if isinstance(params, dict) else None
        if (
            message.get("method") != "session/prompt"
            or message.get("jsonrpc") != "2.0"
            or type(request) not in (int, str)
            or not isinstance(session, str)
            or self._stream != ticket.stream
            or self._alias != ticket.alias
            or session_tag(session) != ticket.session_tag
            or request in self._requests
            or session in self._sessions
        ):
            raise ProtocolError("invalid result ticket binding")
        binding = self._owner.reserve(ticket)
        self._requests[request] = self._sessions[session] = _Turn(ticket, session, binding)

    def observe(self, message):
        if not self._requests or message.get("jsonrpc") != "2.0":
            return
        if message.get("method") == "session/update":
            params = message.get("params")
            if not isinstance(params, dict):
                return
            session, update = params.get("sessionId"), params.get("update")
            turn = self._sessions.get(session) if isinstance(session, str) else None
            if (
                turn
                and isinstance(update, dict)
                and update.get("sessionUpdate") == "agent_message_chunk"
            ):
                turn.add(update.get("content"))
            return
        request = message.get("id")
        if "method" in message or type(request) not in (int, str):
            return
        turn = self._requests.pop(request, None)
        if turn:
            self._sessions.pop(turn.session)
            self._owner.finish(turn.ref, turn.binding, turn.final_text(message))
