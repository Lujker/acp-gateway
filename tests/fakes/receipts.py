"""Only the committed projection, for channel access tests without network replay."""

from acp_gateway.storage import Conversation, JobStatus
from acp_gateway.storage.records import utcnow


def recovered(store, channel, key, agent):
    session = store.add_session(Conversation(channel, key, agent), "settled", "/private")
    job = store.add_job("restored", session.id, prompt="original question")
    store.finish_job(job.id, JobStatus.INTERRUPTED, error="dispatcher stopped")
    store._conn.execute(
        "INSERT INTO job_recovery(job_id,computer_id,generation,ticket,owner_tag,expires,acked,"
        "answer,recovered_at,after_seq) VALUES(?,?,?,?,?,?,1,?,?,0)",
        (
            job.id,
            "home",
            1,
            "internal-ticket",
            "internal-owner",
            0,
            "answer from PC",
            utcnow().isoformat(),
        ),
    )
    return job.id
