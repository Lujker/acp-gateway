"""Recovery never turns control frames into a second agent request."""

import os
import sqlite3
import time
from contextlib import closing
from uuid import uuid4

import pytest

from acp_gateway.config import ConnectorSettings
from acp_gateway.connectors.protocol import (
    AgentManifest,
    Hello,
    ProtocolError,
    ReceiptReply,
    ReceiptRequest,
    TurnTicket,
    decode_frame,
    encode_frame,
)
from acp_gateway.connectors.receipts import ReceiptJournal, session_tag
from acp_gateway.storage import Conversation, JobStatus, Store
from acp_gateway.storage.task_feed import TaskScope

URL = "wss://desk.example.org/connect"
KEY = "test-enrollment-value"
PROFILE = AgentManifest(alias="echo", display_name="Test")
HELLO = Hello(computer_id="pc", agents=[PROFILE])
SCOPE = TaskScope(frozenset({"cli"}), frozenset(), "pc")
EPOCH = uuid4()


def ticket(**kwargs):
    return TurnTicket(
        **(
            {
                "attempt": uuid4(),
                "job_id": "job_a",
                "alias": "echo",
                "origin": EPOCH,
                "stream": uuid4(),
                "session_tag": session_tag("native"),
                "until": int(time.time()) + 86400,
            }
            | kwargs
        )
    )


def prompt(session="native"):
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "session/prompt",
        "params": {
            "sessionId": session,
            "prompt": [{"type": "text", "text": "private prompt"}],
        },
    }


def update(text, session="native", kind="agent_message_chunk"):
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": session,
            "update": {"sessionUpdate": kind, "content": {"type": "text", "text": text}},
        },
    }


def terminal(**kwargs):
    return {"jsonrpc": "2.0", "id": 1, "result": {"stopReason": "end_turn", **kwargs}}


def request(ref, action="read"):
    return ReceiptRequest(epoch=EPOCH, request=uuid4(), ticket=ref, action=action)


def capture(local, ref):
    stream = local.capture("echo", ref.stream)
    stream.start(prompt(), ref)
    stream.observe(update("private thoughts", kind="agent_thought_chunk"))
    stream.observe(update("other answer", session="other"))
    stream.observe(
        {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "session/request_permission",
            "params": {"rawInput": "private input"},
        }
    )
    stream.observe(update("recov"))
    stream.observe(update("ered"))
    stream.observe(terminal())


def test_opt_in_and_control_roundtrip():
    assert ConnectorSettings().result_recovery is False
    ref = ticket()
    frame = request(ref)
    assert decode_frame(encode_frame(frame)) == frame
    with pytest.raises(ValueError):
        ReceiptReply(epoch=EPOCH, request=uuid4(), ticket=ref, state="missing", answer="unexpected")
    with pytest.raises(ValueError):
        ReceiptReply(epoch=EPOCH, request=uuid4(), ticket=ref, state="ready", answer="я" * 5000)
    with pytest.raises(ProtocolError):
        decode_frame(encode_frame(frame).replace('"read"', '"execute"'))


def test_private_bounded_journal_survives_restart_and_erases_answer_on_ack(tmp_path):
    path = tmp_path / "receipts" / "turns.db"
    ref = ticket()
    with closing(ReceiptJournal(path)) as journal:
        local = journal.bind(HELLO, URL, KEY)
        capture(local, ref)
        assert local.reply(request(ref)).answer == "recovered"
        with pytest.raises(ProtocolError):
            capture(local, ref)
        with pytest.raises(ProtocolError):
            capture(local, ticket())
    if os.name == "nt":
        from acp_gateway.windows_acl import check_private_paths

        check_private_paths([path], directories=[path.parent], purpose="Turn recovery")
    else:
        assert path.stat().st_mode & 0o077 == 0 and path.parent.stat().st_mode & 0o077 == 0
    data = path.read_bytes()
    for private in (
        KEY,
        "private prompt",
        "private input",
        "private thoughts",
        "other answer",
        "native",
    ):
        assert private.encode() not in data
    with closing(ReceiptJournal(path)) as journal:
        local = journal.bind(HELLO, URL, KEY)
        for credentials in (
            (HELLO, URL, "rotated"),
            (HELLO, URL + "/new", KEY),
            (Hello(computer_id="new", agents=[PROFILE]), URL, KEY),
            (
                Hello(computer_id="pc", agents=[AgentManifest(alias="echo", display_name="New")]),
                URL,
                KEY,
            ),
        ):
            wrong = journal.bind(*credentials)
            assert wrong.reply(request(ref)).state == "missing"
            assert wrong.reply(request(ref, "ack")).state == "missing"
        for key, changed in (
            ("job_id", "other"),
            ("attempt", uuid4()),
            ("origin", uuid4()),
            ("stream", uuid4()),
            ("session_tag", session_tag("other")),
            ("alias", "other"),
        ):
            altered = ref.model_copy(update={key: changed})
            assert local.reply(request(altered)).state == "missing"
        assert local.reply(request(ref)).answer == "recovered"
        assert local.reply(request(ref, "ack")).state == "acked"
        assert local.reply(request(ref, "ack")).state == "acked"
        assert local.reply(request(ref)).answer is None
        with pytest.raises(ProtocolError):
            capture(local, ref)
    assert b"recovered" not in path.read_bytes()


@pytest.mark.parametrize(
    "final",
    [
        None,
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -1}},
        terminal(stopReason="cancelled"),
        terminal(stopReason="max_tokens"),
        terminal(_meta={"acp-gateway": {"turnFailed": True}}),
        {"jsonrpc": "2.0", "id": "1", "result": {"stopReason": "end_turn"}},
    ],
)
def test_unsettled_failed_or_cancelled_turns_yield_no_result(tmp_path, final):
    path = tmp_path / "local" / "turns.db"
    ref = ticket()
    with closing(ReceiptJournal(path)) as journal:
        local = journal.bind(HELLO, URL, KEY)
        stream = local.capture("echo", ref.stream)
        stream.start(prompt(), ref)
        stream.observe(update("partial"))
        if final:
            stream.observe(final)
        assert local.reply(request(ref)).answer is None
    with closing(ReceiptJournal(path)) as journal:
        assert journal.bind(HELLO, URL, KEY).reply(request(ref)).answer is None
    assert b"partial" not in path.read_bytes()


def test_expiry_capacity_binding_and_write_failure_are_fail_closed(tmp_path):
    path = tmp_path / "local" / "turns.db"
    ref = ticket()
    with closing(ReceiptJournal(path, capacity=1)) as journal:
        local = journal.bind(HELLO, URL, KEY)
        stream = local.capture("echo", ref.stream)
        with pytest.raises(ProtocolError):
            stream.start(prompt("different"), ref)
        stream.start(prompt(), ref)
        stream.observe(update("я" * 4200))
        stream.observe(terminal())
        assert local.reply(request(ref)).answer is None
        with pytest.raises(ProtocolError):
            capture(local, ticket(job_id="next"))
        journal.expire(now=ref.until + 1)
        assert local.reply(request(ref)).state == "missing"
        journal.conn.execute("PRAGMA query_only=ON")
        with pytest.raises(ProtocolError):
            capture(local, ticket(job_id="next"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode")
def test_public_directory_links_and_hardlinks_are_rejected(tmp_path):
    folder = tmp_path / "receipts"
    folder.mkdir(mode=0o700)
    path = folder / "turns.db"
    folder.chmod(0o755)
    with pytest.raises(ValueError):
        ReceiptJournal(path)
    folder.chmod(0o700)
    target = tmp_path / "other"
    target.write_bytes(b"untouched")
    target.chmod(0o600)
    path.symlink_to(target)
    with pytest.raises(ValueError):
        ReceiptJournal(path)
    path.unlink()
    path.hardlink_to(target)
    with pytest.raises(ValueError):
        ReceiptJournal(path)
    assert target.read_bytes() == b"untouched"


def register(store, key):
    store.computers.issue("pc", key, display_name="PC")
    store.computers.connection_opened("pc", EPOCH, ["echo"])
    session = store.add_session(Conversation("cli", "owner", "pc/echo"), "native", "/work")
    store.add_job("job_a", session.id, delivery_namespace="bot", prompt="private prompt")
    return store.recovery.reserve("pc", 1, EPOCH, uuid4(), "echo", "native", "job_a")


def test_durable_commit_before_ack_lost_receipt_can_only_be_acked_again(tmp_path):
    path = tmp_path / "dispatcher.db"
    with closing(Store.open(path)) as store:
        ref = register(store, tmp_path / "key")
        assert not store.recovery.due("pc", 1)
        assert not store.recovery.accept("pc", 1, EPOCH, ref, "too early")
    with closing(Store.open(path)) as store:
        assert store.interrupt_running_jobs() == 1
        assert store.deliveries.claim("bot", "job_a")
        store.deliveries.recover("bot")
        assert store.recovery.due("pc", 1) == [(ref, "read")]
        for altered in (
            ticket(),
            ref.model_copy(update={"origin": uuid4()}),
            ref.model_copy(update={"session_tag": session_tag("different")}),
        ):
            assert not store.recovery.accept("pc", 1, EPOCH, altered, "wrong")
        assert not store.recovery.accept("other", 1, EPOCH, ref, "wrong")
        assert not store.recovery.accept("pc", 1, uuid4(), ref, "wrong")
        store._conn.execute("PRAGMA query_only=ON")
        with pytest.raises(sqlite3.Error):
            store.recovery.accept("pc", 1, EPOCH, ref, "wrong")
        store._conn.execute("PRAGMA query_only=OFF")
        assert store.recovery.accept("pc", 1, EPOCH, ref, "confirmed")
        assert not store.recovery.accept("pc", 1, EPOCH, ref, "conflict")
    with closing(Store.open(path)) as store:
        # Simulate another crash immediately after commit and before ACK.
        assert store.recovery.due("pc", 1) == [(ref, "ack")]
        assert store.recovery.acknowledged("pc", 1, EPOCH, ref)
        assert store.recovery.due("pc", 1) == []
        assert store.job("job_a").status is JobStatus.INTERRUPTED
        assert store.deliveries.get("bot", "job_a")["state"] == "unknown"
        assert not store.deliveries.due("bot")
        result = store.task_feed.result(SCOPE, "job_a")
        assert result["answer"] == "confirmed" and result["recovered_at"]
        assert store.task_feed.result(TaskScope(frozenset({"web"}), frozenset()), "job_a") is None
        trail = store.task_feed.timeline(SCOPE, "job_a")
        assert trail["events"][-1]["kind"] == "result_recovered"
        assert "confirmed" not in repr(trail) and str(ref.attempt) not in repr(trail)


def test_rotated_owner_revoked_epoch_conflict_and_expiry_cannot_restore(tmp_path):
    with closing(Store.open(tmp_path / "gateway.db")) as store:
        ref = register(store, tmp_path / "key")
        store.interrupt_running_jobs()
        assert not store.recovery.accept("pc", 2, EPOCH, ref, "wrong")
        assert not store.recovery.accept("pc", 1, EPOCH, ref, "wrong", now=ref.until + 1)
        with closing(Store.open(tmp_path / "gateway.db")) as external:
            external.computers.issue("pc", tmp_path / "new")
        assert not store.recovery.accept("pc", 1, EPOCH, ref, "wrong")
        assert store.task_feed.result(SCOPE, "job_a")["answer"] is None
        assert not store.recovery.due("pc", 2)


def test_clock_skew_never_allows_the_same_ticket_to_run_twice(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from acp_gateway.connectors import receipts

    now = int(time.time())
    ref = ticket(until=now + 86400 + 120)
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(receipts, "time", clock)
    with closing(ReceiptJournal(tmp_path / "local" / "results.db")) as journal:
        local = journal.bind(HELLO, URL, KEY)
        capture(local, ref)
        now += 86401
        journal.expire()
        assert local.reply(request(ref)).answer is None
        with pytest.raises(ProtocolError):
            capture(local, ref)
        now += 120
        journal.expire()
        assert not journal.conn.execute("SELECT 1 FROM receipts").fetchone()
        with pytest.raises(ProtocolError):
            capture(local, ref)


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode")
def test_parent_cannot_redirect_recovery_store(tmp_path):
    data = tmp_path / "unsafe"
    data.mkdir()
    data.chmod(0o770)
    with pytest.raises(ValueError):
        ReceiptJournal(data / "private" / "db")
    assert not (data / "private").exists()


async def test_new_profile_and_changed_profile_are_bound_to_actual_manifest(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from acp_gateway.connectors.protocol import ProfilesResult
    from acp_gateway.connectors.relay import RelayPeer

    added = AgentManifest(alias="other", display_name="Other")
    changed = AgentManifest(alias="echo", display_name="Changed")

    async def profiles(_):
        return ProfilesResult(status="ok", agents=[added, changed])

    async def send(_):
        pass

    with closing(ReceiptJournal(tmp_path / "local" / "results.db")) as journal:
        local = journal.bind(HELLO, URL, KEY)
        peer = RelayPeer(None, EPOCH, ["echo"], local_receipts=local, profiles_handler=profiles)
        monkeypatch.setattr(peer, "send", send)
        old = ticket()
        stream = local.capture("echo", old.stream)
        stream.start(prompt(), old)
        await peer._operate_profiles(SimpleNamespace(request=uuid4()))
        stream.observe(update("original"))
        stream.observe(terminal())
        assert local.reply(request(old)).answer is None
        assert journal.bind(HELLO, URL, KEY).reply(request(old)).answer == "original"
        another = ticket(alias="other", job_id="other")
        new = local.capture("other", another.stream)
        new.start(prompt(), another)
        new.observe(update("second"))
        new.observe(terminal())
        assert local.reply(request(another)).answer == "second"
