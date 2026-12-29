-- Jobs already carry submission and terminal times. Record only missing facts.
-- seq, not wall time, orders transitions that fall in the same second.
ALTER TABLE jobs ADD COLUMN activity_truncated INTEGER NOT NULL DEFAULT 0;
CREATE TABLE job_activity (
    seq INTEGER PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+00:00','now')),
    kind TEXT NOT NULL CHECK(kind IN (
        'relay_queued', 'relay_parked', 'relay_resumed',
        'approval_requested', 'approval_resolved',
        'delivery_pending', 'delivery_sending', 'delivery_delivered',
        'delivery_unknown', 'delivery_failed'
    )),
    hops INTEGER CHECK(hops IS NULL OR (hops BETWEEN 0 AND 3 AND kind IN ('relay_queued','relay_resumed'))),
    approval_id TEXT,
    CHECK((kind IN ('approval_requested','approval_resolved')) = (approval_id IS NOT NULL))
);
CREATE INDEX activity_by_job ON job_activity(job_id, seq);
CREATE INDEX activity_by_approval ON job_activity(approval_id) WHERE approval_id IS NOT NULL;

-- Persist the gap on the job itself. Expiring decisions cannot undo eviction.
CREATE TRIGGER bound_activity AFTER INSERT ON job_activity
WHEN EXISTS (SELECT 1 FROM job_activity WHERE job_id = NEW.job_id LIMIT 1 OFFSET 64)
BEGIN
    UPDATE jobs SET activity_truncated=1 WHERE id=NEW.job_id AND activity_truncated=0;
    DELETE FROM job_activity WHERE job_id = NEW.job_id AND seq <= (
        SELECT seq FROM job_activity WHERE job_id = NEW.job_id
        ORDER BY seq DESC LIMIT 1 OFFSET 64
    );
END;

-- The outcome lives only in the audit. No copy of an actor, tool or decision.
CREATE TRIGGER activity_decided AFTER INSERT ON approvals_audit
WHEN NEW.job_id IS NOT NULL
BEGIN
    INSERT INTO job_activity(job_id, at, kind, approval_id)
        VALUES(NEW.job_id, NEW.resolved_at, 'approval_resolved', NEW.id);
END;
CREATE TRIGGER expire_decision_activity AFTER DELETE ON approvals_audit
BEGIN
    DELETE FROM job_activity WHERE approval_id = OLD.id;
END;

-- A long answer may be split into many chunks. Retain the first send and
-- actual retries, without pushing the original turn out of the window.
CREATE TRIGGER activity_delivery AFTER UPDATE OF state ON outbound_deliveries
WHEN OLD.state <> NEW.state AND NEW.state <> 'waiting'
    AND (NEW.state <> 'pending' OR NEW.next_chunk = OLD.next_chunk)
    AND (NEW.state <> 'sending' OR OLD.next_chunk = 0 OR OLD.retry_at <> 0)
BEGIN
    INSERT INTO job_activity(job_id, kind) VALUES(NEW.job_id, 'delivery_' || NEW.state);
END;
