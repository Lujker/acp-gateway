-- Keep one immutable outcome per enrollment and ID, across both kinds.
-- Existing rows contain only test counters. No payloads are rewritten.
ALTER TABLE offline_reports ADD COLUMN kind TEXT NOT NULL DEFAULT 'test-report'
    CHECK(kind IN ('test-report', 'agent-check'));
