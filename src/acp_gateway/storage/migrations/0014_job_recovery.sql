-- Separate evidence. Never rewrite a completed turn, delivery state or audit.
CREATE TABLE job_recovery (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    computer_id TEXT NOT NULL,
    generation INTEGER NOT NULL,
    ticket TEXT NOT NULL,
    owner_tag TEXT NOT NULL,
    expires INTEGER NOT NULL,
    next_check INTEGER NOT NULL DEFAULT 0,
    acked INTEGER NOT NULL DEFAULT 0 CHECK(acked IN (0,1)),
    answer TEXT,
    recovered_at TEXT,
    after_seq INTEGER,
    CHECK((recovered_at IS NULL) = (answer IS NULL))
);
CREATE INDEX recovery_due ON job_recovery(computer_id, generation, next_check)
    WHERE acked=0;
CREATE INDEX recovery_expiry ON job_recovery(expires) WHERE acked=0;
