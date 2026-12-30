package io.github.lujker.acpgw.lan;

import java.io.IOException;
import java.util.Objects;
import java.util.function.LongSupplier;

/**
 * One selected computer and report. Never serialize this object or a pending action. The clock is
 * Android elapsedRealtime, including sleep. No wall clock is needed.
 */
final class ReportSession {
    private static final long TIMEOUT_MS = 14_000;
    private static final long UNKNOWN = -1;
    private final String task;
    private final LongSupplier clock;
    private Call active;
    private Report last;
    private long checkedAt = UNKNOWN;
    private long requestedAt = UNKNOWN;
    private long observed = UNKNOWN;
    private boolean stale = true;
    private boolean uncertain;
    private boolean closed;

    ReportSession(String task, LongSupplier clock) {
        if (!Report.validId(task)) throw new IllegalArgumentException("Invalid report ID");
        this.task = task;
        this.clock = Objects.requireNonNull(clock);
    }

    private long now() {
        long current = clock.getAsLong();
        if (current < 0 || current < observed) {
            pause();
            checkedAt = UNKNOWN;
        }
        observed = current;
        return current;
    }

    synchronized Report last() {
        return last;
    }

    synchronized boolean busy() {
        return active != null;
    }

    synchronized boolean stale() {
        return stale;
    }

    synchronized boolean uncertain() {
        return uncertain;
    }

    synchronized long ageSeconds() {
        long current = now();
        if (current < 0 || checkedAt == UNKNOWN) return UNKNOWN;
        return (current - checkedAt) / 1000;
    }

    private long availableMillis(long current) {
        if (last == null || last.legacy || current < requestedAt || stale) return 0;
        // Count the full trip and reserve a second for integer UTC precision.
        long seconds = Math.min(last.accessLeft, last.taskLeft);
        return Math.max(0, (seconds - 1) * 1000 - (current - requestedAt));
    }

    synchronized long actionSeconds() {
        return (availableMillis(now()) + 999) / 1000;
    }

    private boolean permitted(Report.Op op, Report screen, long current) {
        return !closed
                && screen != null
                && screen == last
                && op != null
                && op != Report.Op.SHOW
                && current >= 0
                && !uncertain
                && availableMillis(current) > 0
                && screen.permits(op);
    }

    synchronized boolean allows(Report.Op op, Report screen) {
        long current = now();
        return active == null && permitted(op, screen, current);
    }

    synchronized Call read() throws IOException {
        long current = now();
        if (active != null || closed || current < 0) throw unavailable();
        return active = new Call(Report.Op.SHOW, null, current);
    }

    synchronized Call act(Report.Op op, Report screen) throws IOException {
        long current = now();
        if (active != null || !permitted(op, screen, current)) throw unavailable();
        return active = new Call(op, screen, current);
    }

    synchronized void pause() {
        stale = true;
        if (active != null) active.fail();
    }

    synchronized void close() {
        pause();
        closed = true;
        last = null;
        checkedAt = requestedAt = UNKNOWN;
        uncertain = false;
    }

    private void verifyContinuity(Report next) throws IOException {
        if (last == null) return;
        if (!next.task.equals(last.task)
                || next.created != last.created
                || next.deadline != last.deadline
                || next.updated < last.updated) throw unavailable();
        if (last.state == Report.State.PREPARED) return;
        if (last.state == Report.State.QUEUED && next.state != Report.State.PREPARED) return;
        if (last.state != next.state
                || next.updated != last.updated
                || last.passed != next.passed
                || last.failed != next.failed
                || last.skipped != next.skipped) throw unavailable();
    }

    private static IOException unavailable() {
        return new IOException("Read the same report before choosing an action");
    }

    /** Per-call identity prevents a late callback from affecting a newer screen. */
    final class Call {
        private final Report.Op op;
        private final Report screen;
        private final long started;
        private byte[] packet;

        private Call(Report.Op op, Report screen, long started) {
            this.op = op;
            this.screen = screen;
            this.started = started;
        }

        boolean reading() {
            return op == Report.Op.SHOW;
        }

        private long live() throws IOException {
            long current = now();
            if (active != this || closed || current < started || current - started >= TIMEOUT_MS) {
                throw unavailable();
            }
            return current;
        }

        /** Call exactly at the write boundary after verifying the pinned peer. */
        byte[] take(byte[] challenge, String protocol) throws IOException {
            synchronized (ReportSession.this) {
                if (packet != null) throw unavailable();
                try {
                    long current = live();
                    if (!reading() && !permitted(op, screen, current)) throw unavailable();
                    boolean legacy = Report.V1.equals(protocol);
                    if (!Report.V2.equals(protocol) && !(reading() && legacy)) throw unavailable();
                    packet =
                            Report.request(
                                    task, op, challenge, legacy, reading() ? null : screen.label());
                    return packet.clone();
                } catch (IOException failure) {
                    fail();
                    throw failure;
                }
            }
        }

        Report finish(byte[] reply) throws IOException {
            synchronized (ReportSession.this) {
                try {
                    long current = live();
                    Report verified = Report.parse(packet, reply);
                    verifyContinuity(verified);
                    last = verified;
                    requestedAt = started;
                    checkedAt = current;
                    active = null;
                    stale = uncertain = false;
                    return last;
                } catch (IOException failure) {
                    fail();
                    throw failure;
                }
            }
        }

        void fail() {
            synchronized (ReportSession.this) {
                if (active != this) return;
                active = null;
                stale = true;
                if (packet != null && !reading()) uncertain = true;
            }
        }
    }
}
