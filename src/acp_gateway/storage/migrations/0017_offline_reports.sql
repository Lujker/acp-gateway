-- Terminal counters are local evidence, never work or a conversation.
-- Only this credential generation may send or read the same task again.
CREATE TABLE offline_reports (
    computer_id TEXT NOT NULL REFERENCES computers(computer_id) ON DELETE CASCADE,
    generation INTEGER NOT NULL CHECK (generation > 0),
    task_id TEXT NOT NULL CHECK (length(task_id)=32 AND task_id NOT GLOB '*[^0-9a-f]*'),
    outcome TEXT NOT NULL CHECK (length(outcome) BETWEEN 1 AND 512),
    received_at INTEGER NOT NULL CHECK (received_at>0),
    purge_after INTEGER NOT NULL CHECK (purge_after>received_at AND purge_after-received_at<=86400),
    PRIMARY KEY (computer_id, generation, task_id)
);
CREATE INDEX offline_reports_expiry ON offline_reports(purge_after);
CREATE TRIGGER offline_reports_invalidate AFTER UPDATE OF generation,enabled,credential_digest
ON computers WHEN NEW.generation != OLD.generation OR NEW.enabled != OLD.enabled
    OR NEW.credential_digest != OLD.credential_digest
BEGIN
    DELETE FROM offline_reports WHERE computer_id=OLD.computer_id;
END;
