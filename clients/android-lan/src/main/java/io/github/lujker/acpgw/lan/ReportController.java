package io.github.lujker.acpgw.lan;

import java.io.Closeable;
import java.io.IOException;
import java.security.GeneralSecurityException;
import java.util.function.LongSupplier;

/**
 * Foreground controls for one already paired phone. Reserve a job on the UI thread, then call
 * execute once on the same worker as the store. Pausing never waits for a disk or network
 * operation.
 */
final class ReportController implements Closeable {
    interface Factory {
        ReportChannel open(
                PhoneStore.Profile profile,
                LocalExchange.Route path,
                ReportSession.Call call,
                LongSupplier clock)
                throws IOException;
    }

    private final PhoneStore store;
    private final LongSupplier elapsed, wall;
    private final Factory links;
    private PhoneStore.Profile profile;
    private String task;
    private ReportSession session;
    private LocalExchange.Route authorized;
    private Report saved;
    private boolean closed, reopen;
    private Job active;
    // Ignore a posted result if another call or a pause intervened before the UI drew it.
    private long observation;

    ReportController(
            PhoneStore store, PhoneStore.Profile profile, LongSupplier elapsed, LongSupplier wall) {
        this(
                store,
                profile,
                elapsed,
                wall,
                (p, path, call, clock) ->
                        new LocalExchange(
                                path, p.self, p.pc.pair, p.pc.name, p.pc.port, call, clock));
    }

    ReportController(
            PhoneStore store,
            PhoneStore.Profile profile,
            LongSupplier elapsed,
            LongSupplier wall,
            Factory links) {
        if (profile == null || profile.pc == null)
            throw new IllegalArgumentException("Pair the phone first");
        this.store = store;
        this.profile = profile;
        this.elapsed = elapsed;
        this.wall = wall;
        this.links = links;
    }

    synchronized PhoneStore.Profile profile() {
        return profile;
    }

    synchronized boolean busy() {
        return active != null;
    }

    synchronized boolean reopenRequired() {
        return reopen;
    }

    synchronized long age() {
        if (saved != null && saved == session.last()) return session.ageSeconds();
        return profile.age(wall.getAsLong());
    }

    synchronized Report live() {
        if (closed
                || reopen
                || active != null
                || authorized == null
                || saved == null
                || profile.needsCheck) return null;
        if (session.ageSeconds() < 0
                || session.stale()
                || session.uncertain()
                || saved != session.last()) return null;
        return saved;
    }

    synchronized long seconds() {
        return live() == null ? 0 : session.actionSeconds();
    }

    synchronized boolean allows(Report.Op op, Report screen) {
        return screen != null && screen == live() && session.allows(op, screen);
    }

    private void ready(LocalExchange.Route path) throws IOException {
        if (closed || reopen || active != null || path == null) throw unavailable();
    }

    synchronized Job read(String id, LocalExchange.Route path) throws IOException {
        ready(path);
        if (!profile.mayRead(id)) throw unavailable();
        if (!id.equals(task)) {
            if (session != null) session.close();
            task = id;
            session = new ReportSession(id, elapsed);
            saved = null;
        }
        authorized = null;
        session.pause();
        return start(path, session.read(), null);
    }

    synchronized Job action(Report.Op op, Report screen, LocalExchange.Route path)
            throws IOException {
        ready(path);
        if (authorized != path) {
            observation++;
            authorized = null;
            if (session != null) session.pause();
            throw unavailable();
        }
        if (!allows(op, screen)) throw unavailable();
        return start(path, session.act(op, screen), screen);
    }

    private Job start(LocalExchange.Route path, ReportSession.Call call, Report seen)
            throws IOException {
        observation++;
        try {
            ReportChannel link = links.open(profile, path, call, elapsed);
            return active = new Job(profile, path, call, seen, link);
        } catch (IOException | RuntimeException error) {
            call.fail();
            authorized = null;
            throw error;
        }
    }

    void pause() {
        Job work;
        synchronized (this) {
            observation++;
            authorized = null;
            if (session != null) session.pause();
            work = active;
            if (work != null) work.cancelled = true;
        }
        if (work != null) work.link.close();
    }

    @Override
    public void close() {
        synchronized (this) {
            closed = true;
            saved = null;
        }
        pause();
        synchronized (this) {
            if (session != null) session.close();
        }
    }

    private static IOException unavailable() {
        return new IOException("Read the selected report again");
    }

    final class Job {
        private final PhoneStore.Profile initial;
        private final LocalExchange.Route path;
        private final ReportSession.Call call;
        private final Report seen;
        private final ReportChannel link;
        private final long observationAtStart = observation;
        private PhoneStore.Mark mark;
        private boolean used, cancelled, answered;

        ReportChannel.Timing timing() {
            synchronized (ReportController.this) {
                if (observationAtStart != observation
                        || !used
                        || active != null
                        || closed
                        || reopen
                        || cancelled
                        || !call.reading()) return null;
                ReportChannel.Timing sample = link.timing();
                if (sample == null || answered != (sample.reply >= 0)) return null;
                return sample;
            }
        }

        private Job(
                PhoneStore.Profile profile,
                LocalExchange.Route path,
                ReportSession.Call call,
                Report seen,
                ReportChannel link) {
            this.initial = profile;
            this.path = path;
            this.call = call;
            this.seen = seen;
            this.link = link;
        }

        private void check() throws IOException {
            if (closed || reopen || active != this || cancelled) throw unavailable();
        }

        private void persist(Report answer) throws IOException {
            PhoneStore.Profile before;
            synchronized (ReportController.this) {
                check();
                before = profile;
                if (answer == null && before != initial) throw unavailable();
            }
            PhoneStore.Profile after;
            try {
                if (answer == null) {
                    mark = store.mark(before, seen);
                    after = mark.pending;
                } else after = store.observe(before, answer, wall.getAsLong());
            } catch (IOException | RuntimeException failure) {
                synchronized (ReportController.this) {
                    reopen = true;
                }
                throw failure;
            }
            synchronized (ReportController.this) {
                // Even if the screen just closed, retain the durable uncertainty marker.
                profile = after;
                check();
                if (answer != null) {
                    saved = answer;
                    authorized = path;
                }
            }
        }

        private void verifyScreen() throws IOException {
            try {
                store.check(initial);
            } catch (IOException stale) {
                synchronized (ReportController.this) {
                    reopen = true;
                }
                throw stale;
            }
        }

        private void rollbackUnsent() {
            if (mark == null || !call.stoppedBeforeWrite(seen)) return;
            try {
                PhoneStore.Profile restored = store.unsent(mark, call);
                synchronized (ReportController.this) {
                    profile = restored;
                }
            } catch (IOException | RuntimeException failure) {
                // Failed rollback is conservative. Reopen to inspect the durable record.
                synchronized (ReportController.this) {
                    reopen = true;
                }
            }
        }

        void execute() throws IOException {
            synchronized (ReportController.this) {
                if (used) throw unavailable();
                used = true;
            }
            boolean finished = false;
            try {
                synchronized (ReportController.this) {
                    check();
                }
                verifyScreen();
                path.check();
                call.preflight();
                if (!call.reading()) persist(null);
                synchronized (ReportController.this) {
                    check();
                }
                Report answer = link.exchange();
                path.check();
                synchronized (ReportController.this) {
                    check();
                    if (answer == null
                            || answer != session.last()
                            || session.busy()
                            || session.stale()) throw unavailable();
                }
                persist(answer);
                finished = true;
            } catch (GeneralSecurityException error) {
                throw new IOException("Cannot authenticate the paired computer", error);
            } finally {
                link.close();
                if (!finished) {
                    call.fail();
                    rollbackUnsent();
                }
                synchronized (ReportController.this) {
                    if (!finished) {
                        session.pause();
                        authorized = null;
                    }
                    answered = finished;
                    active = null;
                }
            }
        }
    }
}
