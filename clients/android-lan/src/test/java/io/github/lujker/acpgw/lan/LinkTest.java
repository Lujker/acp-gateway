package io.github.lujker.acpgw.lan;

import static org.junit.Assert.*;

import org.junit.Test;

import java.io.IOException;
import java.net.*;

import javax.crypto.spec.SecretKeySpec;

public final class LinkTest {
    @Test
    public void missingLatencyHintLeavesTheOriginalSocketAlone() throws IOException {
        boolean[] tried = {false};
        try (Socket socket =
                new Socket(Proxy.NO_PROXY) {
                    @Override
                    public void setTcpNoDelay(boolean flag) throws SocketException {
                        tried[0] = flag;
                        throw new SocketException("optional setting unsupported");
                    }
                }) {
            LocalExchange.preferImmediateWrites(socket);
            assertTrue(tried[0]);
            assertFalse(socket.isClosed());
            assertFalse(socket.isConnected());
        }
    }

    @Test
    public void absoluteDeadlineClosesTheSocketEvenWithABlockedWorker() throws Exception {
        ClientIdentity local = PairTest.device("phone");
        java.util.concurrent.atomic.AtomicLong elapsed =
                new java.util.concurrent.atomic.AtomicLong();
        java.util.concurrent.atomic.AtomicBoolean interrupted =
                new java.util.concurrent.atomic.AtomicBoolean();
        Gone blocked =
                new Gone() {
                    @Override
                    public void check() {}

                    @Override
                    public void bind(MulticastSocket socket) {
                        long start = System.nanoTime();
                        while (!socket.isClosed() && System.nanoTime() - start < 2_000_000_000L) {
                            java.util.concurrent.locks.LockSupport.parkNanos(2_000_000L);
                        }
                        interrupted.set(socket.isClosed());
                    }
                };
        // Load the provider outside the small remaining window.
        local.sockets("mini", new byte[32]);
        ReportSession session = new ReportSession(ReportTest.ID, elapsed::get);
        try (LocalExchange e =
                new LocalExchange(
                        blocked,
                        local,
                        binding(local),
                        "mini",
                        8769,
                        session.read(),
                        elapsed::get)) {
            elapsed.set(13500);
            assertThrows(IOException.class, e::exchange);
            assertTrue(interrupted.get());
            assertFalse(session.busy());
            assertFalse(session.uncertain());
        }
    }

    @Test
    public void timingAlwaysHasAnOrderedPrefixAndANonemptySearch() {
        int[] values = {-2, -1, 0, 1, 200, 13999, 14000};
        for (int q = 0; q <= 3; q++)
            for (int first : values)
                for (int second : values)
                    for (int third : values) {
                        int prior = 0;
                        boolean missing = false, valid = q == 1 || q == 2;
                        for (int ms : new int[] {first, second, third}) {
                            if (ms == -1) missing = true;
                            else {
                                if (missing || ms < prior || ms >= 14000) valid = false;
                                prior = ms;
                            }
                        }
                        assertEquals(
                                valid, ReportChannel.Timing.of(q, first, second, third) != null);
                    }
    }

    @Test
    public void incompleteByteCountsDoNotFabricateAZeroOrHideValidTimes() {
        for (int[] pair :
                new int[][] {
                    {-1, -1},
                    {-1, 183},
                    {101, -1},
                    {0, 0},
                    {85, 183},
                    {101, 138},
                    {101, 182},
                    {101, 184},
                    {153, 183},
                    {Integer.MAX_VALUE, Integer.MAX_VALUE}
                }) {
            ReportChannel.Timing measured =
                    ReportChannel.Timing.of(1, 10, 11, 12, pair[0], pair[1]);
            assertEquals(12, measured.reply);
            assertEquals(-1, measured.sentBytes);
            assertEquals(-1, measured.receivedBytes);
        }
        assertEquals(-1, ReportChannel.Timing.of(1, 1, 2, 3).sentBytes);
        assertEquals(0, ReportChannel.Timing.of(2, -1, -1, -1, 104, 0).receivedBytes);
        assertEquals(57, ReportChannel.Timing.of(1, 1, -1, -1, 52, 57).receivedBytes);
        assertEquals(85, ReportChannel.Timing.of(1, 1, 2, -1, 101, 85).receivedBytes);
        assertEquals(183, ReportChannel.Timing.of(1, 1, 2, -1, 101, 183).receivedBytes);
        assertEquals(85, ReportChannel.Timing.of(1, 1, 2, 3, 85, 138).sentBytes);
        assertEquals(153, ReportChannel.Timing.of(2, 1, 2, 3, 153, 183).sentBytes);
    }

    static class Gone implements LocalExchange.Route {
        int uses;

        @Override
        public void check() throws IOException {
            uses++;
            throw new IOException("link ended");
        }

        @Override
        public InetAddress destination() {
            throw new AssertionError();
        }

        @Override
        public boolean permits(InetAddress host) {
            throw new AssertionError();
        }

        @Override
        public void bind(MulticastSocket socket) {
            throw new AssertionError();
        }

        @Override
        public void bind(Socket socket) {
            throw new AssertionError();
        }
    }

    private static LanPair binding(ClientIdentity local) throws IOException {
        return new LanPair(
                local.pin(), new byte[32], new SecretKeySpec(new byte[32], "HmacSHA256"));
    }

    @Test
    public void brokenNetworkCannotFallBackToAnotherInterfaceOrReuseThisCall() throws Exception {
        ClientIdentity local = PairTest.device("phone");
        Gone wifi = new Gone();
        ReportSession session = new ReportSession(ReportTest.ID, () -> 100L);
        try (LocalExchange e =
                new LocalExchange(
                        wifi, local, binding(local), "mini", 8769, session.read(), () -> 100L)) {
            assertThrows(IOException.class, e::exchange);
            assertFalse(session.busy());
            assertTrue(session.stale());
            assertThrows(IOException.class, e::exchange);
            assertEquals(1, wifi.uses);
        }
    }

    @Test
    public void aClosedAttemptCannotSendDiscovery() throws Exception {
        ClientIdentity local = PairTest.device("phone");
        Gone wifi = new Gone();
        ReportSession session = new ReportSession(ReportTest.ID, () -> 100L);
        LocalExchange e =
                new LocalExchange(
                        wifi, local, binding(local), "mini", 8769, session.read(), () -> 100L);
        e.close();
        assertThrows(IOException.class, e::exchange);
        assertFalse(session.busy());
        assertEquals(0, wifi.uses);
    }

    @Test
    public void malformedEndpointsAndUnrelatedKeysStopBeforeNetworking() throws Exception {
        ClientIdentity local = PairTest.device("phone");
        Gone wifi = new Gone();
        Object[][] cases = {
            {"phone", 8769, binding(local)},
            {"Bad", 8769, binding(local)},
            {"pc", 443, binding(local)},
            {"pc", 65536, binding(local)},
            {"pc", 8769, binding(PairTest.device("unrelated"))}
        };
        for (Object[] test : cases) {
            ReportSession session = new ReportSession(ReportTest.ID, () -> 100L);
            assertThrows(
                    IOException.class,
                    () -> {
                        try (LocalExchange e =
                                new LocalExchange(
                                        wifi,
                                        local,
                                        (LanPair) test[2],
                                        (String) test[0],
                                        (int) test[1],
                                        session.read(),
                                        () -> 100L)) {
                            e.exchange();
                        }
                    });
            assertFalse(session.busy());
            assertEquals(0, wifi.uses);
        }
    }
}
