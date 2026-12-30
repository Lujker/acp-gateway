package io.github.lujker.acpgw.lan;

import static org.junit.Assert.*;

import org.junit.Before;
import org.junit.Test;

import java.io.IOException;
import java.net.*;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.LongSupplier;

public final class ReportControllerTest {
    private static final String TASK = ReportTest.ID;
    private static final String OTHER = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

    static final class Path implements LocalExchange.Route {
        boolean down;

        @Override
        public void check() throws IOException {
            if (down) throw new IOException();
        }

        @Override
        public InetAddress destination() {
            throw new AssertionError();
        }

        @Override
        public boolean permits(InetAddress ip) {
            throw new AssertionError();
        }

        @Override
        public void bind(MulticastSocket udp) {
            throw new AssertionError();
        }

        @Override
        public void bind(Socket tcp) {
            throw new AssertionError();
        }
    }

    static final class Script implements ReportController.Factory {
        final PhoneStoreTest.Memory disk;
        final List<Report.Op> sent = new ArrayList<>();
        int flags = 7, state;
        boolean lose;
        int opened, closed;
        ReportChannel.Timing timing;
        CountDownLatch arrived, released;
        Runnable afterReply, beforeWrite;

        Script(PhoneStoreTest.Memory disk) {
            this.disk = disk;
        }

        @Override
        public ReportChannel open(
                PhoneStore.Profile profile,
                LocalExchange.Route network,
                ReportSession.Call call,
                LongSupplier clock) {
            opened++;
            return new ReportChannel() {
                private boolean ended;

                @Override
                public Timing timing() {
                    return timing;
                }

                @Override
                public Report exchange() throws IOException {
                    network.check();
                    if (beforeWrite != null) beforeWrite.run();
                    byte[] wire = call.take(ReportTest.CHALLENGE, Report.V2);
                    Report.Op op = Report.Op.values()[wire[32]];
                    if (op != Report.Op.SHOW) {
                        PhoneStore.Profile durable = new PhoneStore(disk, disk).open();
                        assertTrue("The durable marker must precede sending", durable.needsCheck);
                        assertEquals(TASK, durable.last.task);
                    }
                    sent.add(op);
                    if (arrived != null) {
                        arrived.countDown();
                        try {
                            assertTrue(released.await(4, TimeUnit.SECONDS));
                        } catch (InterruptedException stopped) {
                            throw new IOException(stopped);
                        }
                    }
                    if (lose) throw new IOException("lost reply");
                    Report answer = call.finish(ReportTest.sample(wire, state, flags));
                    if (afterReply != null) afterReply.run();
                    return answer;
                }

                @Override
                public synchronized void close() {
                    if (!ended) {
                        ended = true;
                        closed++;
                        call.fail();
                        if (released != null) released.countDown();
                    }
                }
            };
        }
    }

    private final PhoneStoreTest.Memory disk = new PhoneStoreTest.Memory();
    private final PhoneStore vault = new PhoneStore(disk, disk);
    private final Script pc = new Script(disk);
    private final AtomicLong elapsed = new AtomicLong(100);
    private final AtomicLong wall = new AtomicLong(PhoneStoreTest.RECEIVED);
    private final Path link = new Path();
    private ReportController panel;

    private ReportController open(PhoneStore store) throws Exception {
        return new ReportController(store, store.open(), elapsed::get, wall::get, pc);
    }

    @Before
    public void setup() throws Exception {
        PhoneStoreTest.linked(vault);
        panel = open(vault);
    }

    @Test
    public void aMeasurementOnlyDescribesTheFinishedRead() throws Exception {
        pc.timing = ReportChannel.Timing.of(1, 0, 3, 10);
        ReportController.Job read = panel.read(TASK, link);
        assertNull(read.timing());
        read.execute();
        Report answer = panel.live();
        assertSame(pc.timing, read.timing());
        ReportController.Job action = panel.action(Report.Op.RUN, answer, link);
        assertNull(action.timing());
        pc.state = 2;
        pc.flags = 1;
        action.execute();
        assertNull(action.timing());
        assertNull(read.timing());
        panel.close();
        assertNull(read.timing());
    }

    @Test
    public void onlyTheLastReadCanSupplyTheTimingAfterAnotherAttempt() throws Exception {
        pc.timing = ReportChannel.Timing.of(1, 0, 3, 10);
        ReportController.Job first = panel.read(TASK, link);
        first.execute();
        ReportController.Job second = panel.read(TASK, link);
        assertNull(first.timing());
        pc.lose = true;
        pc.timing = ReportChannel.Timing.of(2, -1, -1, -1);
        assertThrows(IOException.class, second::execute);
        assertNull(first.timing());
        assertSame(pc.timing, second.timing());
        assertNull(panel.live());
    }

    @Test
    public void timingCannotClaimAReplyAfterTheRouteWasLost() throws Exception {
        pc.timing = ReportChannel.Timing.of(2, 200, 250, 300);
        pc.afterReply = panel::pause;
        ReportController.Job read = panel.read(TASK, link);
        assertThrows(IOException.class, read::execute);
        assertNull(read.timing());
        assertNull(panel.live());
    }

    @Test
    public void interruptedTimingHasNoAnswerOrAuthority() throws Exception {
        pc.timing = ReportChannel.Timing.of(1, 12, 72, -1);
        pc.lose = true;
        ReportController.Job read = panel.read(TASK, link);
        assertThrows(IOException.class, read::execute);
        assertEquals(-1, read.timing().reply);
        assertNull(panel.live());
        assertNull(panel.profile().last);
        panel.pause();
        assertNull(read.timing());
    }

    private Report show() throws Exception {
        panel.read(TASK, link).execute();
        Report result = panel.live();
        assertNotNull(result);
        assertEquals(result.task, panel.profile().last.task);
        return result;
    }

    @Test
    public void visibleChoicesExpireAndAreBoundToOneScreenAndOneWifi() throws Exception {
        assertNull(panel.live());
        assertFalse(panel.busy());
        assertEquals(-1, panel.age());
        Report initial = show();
        assertFalse(panel.allows(Report.Op.ASK, initial));
        assertTrue(panel.allows(Report.Op.RUN, initial));
        assertTrue(panel.allows(Report.Op.CANCEL, initial));
        assertThrows(IOException.class, () -> panel.action(Report.Op.ASK, initial, link));
        Report fresh = show();
        assertNotSame(initial, fresh);
        assertThrows(IOException.class, () -> panel.action(Report.Op.RUN, initial, link));
        assertThrows(IOException.class, () -> panel.action(Report.Op.RUN, fresh, new Path()));
        assertNull(panel.live());
        Report last = show();
        wall.addAndGet(181_000);
        elapsed.addAndGet(1_200);
        assertEquals(1, panel.age());
        assertEquals(3, panel.seconds());
        elapsed.addAndGet(2_800);
        assertEquals(0, panel.seconds());
        assertFalse(panel.allows(Report.Op.RUN, last));
        assertThrows(IOException.class, () -> panel.action(Report.Op.RUN, last, link));
        assertEquals(Arrays.asList(Report.Op.SHOW, Report.Op.SHOW, Report.Op.SHOW), pc.sent);
    }

    @Test
    public void noSendUntilTheMarkerIsDurableAndNoPermissionOnReopen() throws Exception {
        Report seen = show();
        disk.drop = true;
        ReportController.Job work = panel.action(Report.Op.RUN, seen, link);
        assertTrue(panel.busy());
        assertNull(panel.live());
        assertThrows(IOException.class, work::execute);
        assertTrue(panel.reopenRequired());
        assertFalse(panel.busy());
        assertThrows(IOException.class, () -> panel.read(TASK, link));
        disk.drop = false;
        panel.close();
        panel = open(new PhoneStore(disk, disk));
        assertNull(panel.live());
        assertFalse(panel.profile().needsCheck);
        assertThrows(IOException.class, () -> panel.action(Report.Op.RUN, seen, link));
        assertEquals(Arrays.asList(Report.Op.SHOW), pc.sent);
    }

    @Test
    public void lostActionProcessRestartAndOnlySameIdCanClearUnknownOutcome() throws Exception {
        Report viewed = show();
        pc.lose = true;
        ReportController.Job action = panel.action(Report.Op.RUN, viewed, link);
        assertThrows(IOException.class, action::execute);
        assertThrows(IOException.class, action::execute);
        assertTrue(panel.profile().needsCheck);
        assertNull(panel.live());
        panel.close();
        wall.addAndGet(12_000);
        panel = open(new PhoneStore(disk, disk));
        assertEquals(12, panel.age());
        assertTrue(panel.profile().needsCheck);
        assertThrows(IOException.class, () -> panel.action(Report.Op.RUN, viewed, link));
        assertThrows(IOException.class, () -> panel.read(OTHER, link));
        assertThrows(IOException.class, () -> panel.read(TASK, link).execute());
        assertTrue(panel.profile().needsCheck);
        pc.lose = false;
        pc.state = 2;
        pc.flags = 1;
        Report result = show();
        assertEquals(47, result.passed);
        assertFalse(panel.profile().needsCheck);
        assertEquals(
                Arrays.asList(Report.Op.SHOW, Report.Op.RUN, Report.Op.SHOW, Report.Op.SHOW),
                pc.sent);
        assertEquals(pc.opened, pc.closed);
    }

    @Test
    public void leavingBeforeStartOrNetworkLossBeforeActionNeverWrites() throws Exception {
        Report viewed = show();
        ReportController.Job job = panel.action(Report.Op.CANCEL, viewed, link);
        assertThrows(IOException.class, () -> panel.read(TASK, link));
        assertThrows(IOException.class, () -> panel.action(Report.Op.CANCEL, viewed, link));
        int writes = disk.writes;
        panel.pause();
        assertThrows(IOException.class, job::execute);
        assertEquals(writes, disk.writes);
        assertFalse(panel.busy());
        assertNull(panel.live());
        Report more = show();
        link.down = true;
        assertThrows(IOException.class, () -> panel.action(Report.Op.CANCEL, more, link).execute());
        assertFalse(panel.profile().needsCheck);
        assertEquals(Arrays.asList(Report.Op.SHOW, Report.Op.SHOW), pc.sent);
        panel.close();
        assertThrows(IOException.class, () -> panel.read(TASK, link));
    }

    @Test
    public void delayedUntilExpiredDoesNotLeaveAFalseUnknownOutcome() throws Exception {
        Report read = show();
        ReportController.Job action = panel.action(Report.Op.RUN, read, link);
        int writes = disk.writes;
        elapsed.addAndGet(4_000);
        assertThrows(IOException.class, action::execute);
        assertEquals(writes, disk.writes);
        assertFalse(panel.profile().needsCheck);
        assertTrue(open(new PhoneStore(disk, disk)).profile().mayRead(OTHER));
        assertEquals(Arrays.asList(Report.Op.SHOW), pc.sent);
    }

    @Test
    public void expiredDuringSetupReleasesOnlyThisUnsentMarker() throws Exception {
        Report read = show();
        pc.beforeWrite = () -> elapsed.addAndGet(4000);
        ReportController.Job action = panel.action(Report.Op.RUN, read, link);
        assertThrows(IOException.class, action::execute);
        assertFalse(panel.profile().needsCheck);
        assertFalse(panel.reopenRequired());
        assertNull(panel.live());
        assertEquals(Arrays.asList(Report.Op.SHOW), pc.sent);
        PhoneStore.Profile recovered = new PhoneStore(disk, disk).open();
        assertTrue(recovered.mayRead(OTHER));
        assertEquals(TASK, recovered.last.task);
        assertEquals(PhoneStoreTest.RECEIVED, recovered.checkedMillis);
    }

    @Test
    public void anUnwritableRollbackFailsClosedWithoutSending() throws Exception {
        Report read = show();
        pc.beforeWrite =
                () -> {
                    elapsed.addAndGet(4000);
                    disk.reject = true;
                };
        ReportController.Job action = panel.action(Report.Op.RUN, read, link);
        assertThrows(IOException.class, action::execute);
        assertTrue(panel.reopenRequired());
        assertNull(panel.live());
        assertEquals(Arrays.asList(Report.Op.SHOW), pc.sent);
        assertTrue(new PhoneStore(disk, disk).open().needsCheck);
    }

    @Test
    public void obsoleteQueuedReadDoesNotContactThePreviousRoute() throws Exception {
        ReportController.Job queued = panel.read(TASK, link);
        PhoneStore.Profile moved =
                vault.network(panel.profile(), Ipv4Lan.parse("10.2.0.0/16"), 9876);
        assertThrows(IOException.class, queued::execute);
        assertTrue(pc.sent.isEmpty());
        assertTrue(panel.reopenRequired());
        assertNull(panel.live());
        assertEquals(moved.pc.port, vault.open().pc.port);
    }

    @Test
    public void pausingWhileWaitingForReplyClosesTheChannelAndKeepsTheMarker() throws Exception {
        Report viewed = show();
        pc.arrived = new CountDownLatch(1);
        pc.released = new CountDownLatch(1);
        ReportController.Job job = panel.action(Report.Op.CANCEL, viewed, link);
        AtomicReference<Throwable> outcome = new AtomicReference<>();
        Thread thread =
                new Thread(
                        () -> {
                            try {
                                job.execute();
                            } catch (Throwable failure) {
                                outcome.set(failure);
                            }
                        });
        thread.start();
        try {
            assertTrue(pc.arrived.await(3, TimeUnit.SECONDS));
            panel.pause();
            thread.join(2000);
            assertFalse(thread.isAlive());
            assertTrue(outcome.get() instanceof IOException);
            assertTrue(panel.profile().needsCheck);
            assertNull(panel.live());
            assertFalse(panel.busy());
            assertEquals(2, pc.closed);
        } finally {
            pc.released.countDown();
            thread.join(2000);
        }
    }

    @Test
    public void closingAfterVerificationButBeforeCommitCannotPublishFreshRights() throws Exception {
        Report before = show();
        pc.state = 2;
        pc.flags = 1;
        pc.afterReply = panel::close;
        assertThrows(IOException.class, () -> panel.action(Report.Op.RUN, before, link).execute());
        assertNull(panel.live());
        panel = open(new PhoneStore(disk, disk));
        assertNull(panel.live());
        assertTrue(panel.profile().needsCheck);
        assertEquals(Report.State.PREPARED, panel.profile().last.state);
    }

    @Test
    public void failedCommitAfterPeerRanKeepsMarkerAndCachedResultUnchanged() throws Exception {
        Report before = show();
        pc.state = 2;
        pc.flags = 1;
        pc.afterReply = () -> disk.reject = true;
        assertThrows(IOException.class, () -> panel.action(Report.Op.RUN, before, link).execute());
        assertTrue(panel.reopenRequired());
        assertNull(panel.live());
        assertEquals(Report.State.PREPARED, panel.profile().last.state);
        disk.reject = false;
        pc.afterReply = null;
        panel.close();
        panel = open(new PhoneStore(disk, disk));
        assertTrue(panel.profile().needsCheck);
        assertEquals(Report.State.SUCCEEDED, show().state);
        assertEquals(Arrays.asList(Report.Op.SHOW, Report.Op.RUN, Report.Op.SHOW), pc.sent);
    }

    @Test
    public void requestOnlyDoesNotBecomeExecutionOrACancelPermission() throws Exception {
        pc.flags = 9;
        Report answer = show();
        assertTrue(panel.allows(Report.Op.ASK, answer));
        assertFalse(panel.allows(Report.Op.RUN, answer));
        assertFalse(panel.allows(Report.Op.CANCEL, answer));
        pc.flags = 17;
        panel.action(Report.Op.ASK, answer, link).execute();
        Report awaiting = panel.live();
        assertNotNull(awaiting);
        assertTrue(awaiting.pending());
        assertFalse(panel.profile().needsCheck);
        assertFalse(panel.allows(Report.Op.ASK, awaiting));
        assertFalse(panel.allows(Report.Op.RUN, awaiting));
        panel.pause();
        assertNull(panel.live());
        pc.state = 4;
        pc.flags = 1;
        assertEquals(Report.State.CANCELLED, show().state);
        assertEquals(Arrays.asList(Report.Op.SHOW, Report.Op.ASK, Report.Op.SHOW), pc.sent);
    }

    @Test
    public void successfulReadOfADifferentIdIsRequiredBeforeReplacingTheSnapshot()
            throws Exception {
        show();
        int writes = disk.writes;
        pc.lose = true;
        assertThrows(IOException.class, () -> panel.read(OTHER, link).execute());
        assertEquals(TASK, panel.profile().last.task);
        assertNull(panel.live());
        assertEquals(writes, disk.writes);
        pc.lose = false;
        panel.read(OTHER, link).execute();
        assertEquals(OTHER, panel.profile().last.task);
        assertEquals(OTHER, panel.live().task);
        assertEquals(writes + 1, disk.writes);
    }
}
