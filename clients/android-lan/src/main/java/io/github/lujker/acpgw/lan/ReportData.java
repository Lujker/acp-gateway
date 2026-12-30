package io.github.lujker.acpgw.lan;

import java.io.IOException;
import java.nio.ByteBuffer;

/** A display-only observation. No session label, grants, operation or pending request. */
class ReportData {
    static final int BYTES = 37;
    static final long YEAR_10000 = 253402300800L;

    final String task;
    final Report.State state;
    final long created, deadline, updated;
    final int passed, failed, skipped;

    ReportData(String task, ByteBuffer data) throws IOException {
        require(Report.validId(task) && data.remaining() >= BYTES);
        this.task = task;
        int index = data.get() & 255;
        require(index < Report.State.values().length);
        state = Report.State.values()[index];
        created = data.getLong();
        deadline = data.getLong();
        updated = data.getLong();
        require(
                0 < created
                        && created < deadline
                        && deadline < YEAR_10000
                        && deadline - created <= 900
                        && created <= updated
                        && updated < YEAR_10000);
        passed = count(data);
        failed = count(data);
        skipped = count(data);
        require(state == Report.State.SUCCEEDED || (passed == 0 && failed == 0 && skipped == 0));
    }

    private static int count(ByteBuffer data) throws IOException {
        int value = data.getInt();
        require(0 <= value && value <= 1_000_000_000);
        return value;
    }

    private static void require(boolean valid) throws IOException {
        if (!valid) throw new IOException("Invalid report data");
    }

    final byte[] fields() {
        return ByteBuffer.allocate(BYTES)
                .put((byte) state.ordinal())
                .putLong(created)
                .putLong(deadline)
                .putLong(updated)
                .putInt(passed)
                .putInt(failed)
                .putInt(skipped)
                .array();
    }

    final boolean same(ReportData next) {
        return next != null
                && task.equals(next.task)
                && created == next.created
                && deadline == next.deadline
                && updated == next.updated
                && state == next.state
                && passed == next.passed
                && failed == next.failed
                && skipped == next.skipped;
    }

    /** Do not regress after restart or replace a terminal result under the same ID. */
    final void requireSuccessor(ReportData next) throws IOException {
        require(
                task.equals(next.task)
                        && created == next.created
                        && deadline == next.deadline
                        && next.updated >= updated);
        if (state == Report.State.PREPARED) return;
        if (state == Report.State.QUEUED && next.state != Report.State.PREPARED) return;
        require(same(next));
    }
}
