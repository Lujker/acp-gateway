-- Only an audit fact. Restart never reconstructs an authorization from this.
-- The source is the creating grant in the existing web conversation.
CREATE TABLE approval_handoffs (
    approval_id TEXT PRIMARY KEY NOT NULL,
    job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
    target TEXT NOT NULL CHECK (length(target)=24 AND target NOT GLOB '*[^a-f0-9]*'),
    at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
);
CREATE INDEX handoffs_by_job ON approval_handoffs(job_id);
ALTER TABLE job_activity ADD COLUMN is_handoff INTEGER NOT NULL DEFAULT 0
    CHECK (is_handoff=0 OR (is_handoff=1 AND kind='approval_requested'));

-- A rolling timeline can discard the event without discarding the audit.
CREATE TRIGGER handoff_activity AFTER INSERT ON approval_handoffs
BEGIN
    INSERT INTO job_activity(job_id,at,kind,approval_id,is_handoff)
        VALUES(NEW.job_id, NEW.at, 'approval_requested', NEW.approval_id, 1);
END;
CREATE TRIGGER expire_handoff AFTER DELETE ON approvals_audit
BEGIN
    DELETE FROM approval_handoffs WHERE approval_id=OLD.id;
END;
-- A crash may leave a transfer without a settled decision. In that case the
-- owning job's lifetime bounds the record. Never synthesize an outcome.
CREATE TRIGGER expire_unsettled_handoff BEFORE DELETE ON jobs
BEGIN
    DELETE FROM approval_handoffs WHERE job_id=OLD.id AND NOT EXISTS (
        SELECT 1 FROM approvals_audit WHERE id=approval_handoffs.approval_id
    );
END;
