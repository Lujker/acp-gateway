package io.github.lujker.acpgw.lan;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertThrows;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.Arrays;

public final class ReportTest {
    static final String ID = "0123456789abcdef0123456789abcdef";
    static final byte[] CHALLENGE = new byte[16];
    static final byte[] LABEL = new byte[16];

    static {
        CHALLENGE[0] = 23;
        LABEL[0] = 42;
    }

    static byte[] view() throws IOException {
        return Report.request(ID, Report.Op.SHOW, CHALLENGE, false, null);
    }

    static byte[] sample(byte[] request, int state, int flags) {
        ByteBuffer data = ByteBuffer.allocate(request.length == 49 ? 115 : 70);
        data.put(request, 0, 33).put((byte) state).putLong(100).putLong(350).putLong(110);
        if (state == 2) {
            data.putInt(47).putInt(1).putInt(2);
        } else {
            data.put(new byte[12]);
        }
        if (request.length == 49) {
            data.put(LABEL)
                    .put((byte) flags)
                    .putLong(101)
                    .putLong(161)
                    .putLong(120)
                    .putShort((short) 5)
                    .putShort((short) 80);
        }
        return data.array();
    }

    @Test
    public void requestMatchesDesktopLayoutAndNeverDowngradesActions() throws Exception {
        byte[] read = view();
        assertEquals(49, read.length);
        assertArrayEquals(CHALLENGE, Arrays.copyOf(read, 16));
        assertEquals(1, read[16]);
        assertEquals((byte) 0xef, read[31]);
        assertArrayEquals(new byte[17], Arrays.copyOfRange(read, 32, 49));
        for (Report.Op op : Report.Op.values()) {
            if (op == Report.Op.SHOW) continue;
            byte[] command = Report.request(ID, op, CHALLENGE, false, LABEL);
            assertEquals(op.code, command[32]);
            assertArrayEquals(LABEL, Arrays.copyOfRange(command, 33, 49));
            assertThrows(IOException.class, () -> Report.request(ID, op, CHALLENGE, true, LABEL));
            for (byte[] bad : new byte[][] {null, new byte[16], new byte[15], new byte[17]}) {
                assertThrows(
                        IOException.class, () -> Report.request(ID, op, CHALLENGE, false, bad));
            }
        }
        assertThrows(
                IOException.class,
                () -> Report.request(ID, Report.Op.SHOW, CHALLENGE, false, LABEL));
        for (String id :
                new String[] {
                    null, "", ID + " ", ID.substring(1), ID.toUpperCase(java.util.Locale.ROOT)
                }) {
            assertThrows(
                    IOException.class,
                    () -> Report.request(id, Report.Op.SHOW, CHALLENGE, false, null));
        }
    }

    @Test
    public void legacyViewCanNeverAuthorizeAnAction() throws Exception {
        byte[] old = Report.request(ID, Report.Op.SHOW, CHALLENGE, true, null);
        assertEquals(33, old.length);
        for (int state = 0; state < 7; state++) {
            Report report = Report.parse(old, sample(old, state, 0));
            assertTrue(report.legacy);
            assertEquals(ID, report.task);
            assertEquals(Report.State.values()[state], report.state);
            assertNull(report.label());
            assertEquals(0, report.accessLeft);
            assertFalse(report.permits(Report.Op.RUN));
            assertFalse(report.permits(Report.Op.CANCEL));
            assertFalse(report.permits(Report.Op.ASK));
        }
        assertThrows(IOException.class, () -> Report.parse(view(), sample(old, 0, 0)));
        assertThrows(IOException.class, () -> Report.parse(old, sample(view(), 0, 1)));
    }

    @Test
    public void readAndMutationCarryTheSameSession() throws Exception {
        Report first = Report.parse(view(), sample(view(), 0, 7));
        assertArrayEquals(LABEL, first.label());
        first.label()[0] = 9;
        assertArrayEquals(LABEL, first.label());
        assertTrue(first.permits(Report.Op.RUN));
        assertTrue(first.permits(Report.Op.CANCEL));
        assertFalse(first.permits(Report.Op.ASK));
        assertEquals(5, first.accessLeft);
        assertEquals(80, first.taskLeft);
        byte[] command = Report.request(ID, Report.Op.RUN, CHALLENGE, false, first.label());
        byte[] result = sample(command, 2, 1);
        Report report = Report.parse(command, result);
        assertEquals(Report.State.SUCCEEDED, report.state);
        assertEquals(47, report.passed);
        assertEquals(1, report.failed);
        assertEquals(2, report.skipped);
        assertFalse(report.permits(Report.Op.RUN));
        result[70] ^= 1;
        assertThrows(IOException.class, () -> Report.parse(command, result));
        byte[] question = Report.request(ID, Report.Op.ASK, CHALLENGE, false, first.label());
        assertTrue(Report.parse(question, sample(question, 0, 17)).pending());
        assertThrows(IOException.class, () -> Report.parse(question, sample(question, 2, 1)));
    }

    @Test
    public void rejectMalformedRepliesRatherThanShowingAnInventedResult() throws Exception {
        byte[] request = view();
        byte[] ok = sample(request, 0, 3);
        for (int i = 0; i < ok.length + 2; i++) {
            if (i == ok.length) continue;
            byte[] wrong = Arrays.copyOf(ok, i);
            assertThrows(IOException.class, () -> Report.parse(request, wrong));
        }
        for (int i = 0; i < 33; i++) {
            byte[] bad = ok.clone();
            bad[i] ^= 1;
            assertThrows(IOException.class, () -> Report.parse(request, bad));
        }
        for (int offset : new int[] {33, 34, 42, 50, 58, 62, 66, 86, 87, 95, 103, 111, 113}) {
            byte[] bad = ok.clone();
            bad[offset] = (byte) 0xff;
            assertThrows(IOException.class, () -> Report.parse(request, bad));
        }
        byte[] empty = ok.clone();
        Arrays.fill(empty, 70, 86, (byte) 0);
        assertThrows(IOException.class, () -> Report.parse(request, empty));
        for (byte[] bad :
                new byte[][] {
                    ByteBuffer.wrap(ok.clone()).putLong(42, 1001).array(),
                    ByteBuffer.wrap(ok.clone()).putLong(50, 121).array(),
                    ByteBuffer.wrap(ok.clone()).putLong(95, 702).array(),
                    ByteBuffer.wrap(ok.clone()).putShort(111, (short) 42).array(),
                    ByteBuffer.wrap(ok.clone()).putShort(113, (short) 231).array(),
                    ByteBuffer.wrap(ok.clone()).putShort(111, (short) 0).array(),
                    ByteBuffer.wrap(ok.clone()).putShort(113, (short) 0).array(),
                    ByteBuffer.wrap(sample(request, 2, 1)).putInt(58, 1_000_000_001).array()
                }) {
            assertThrows(IOException.class, () -> Report.parse(request, bad));
        }
    }

    @Test
    public void allStateAndFlagCombinationsAreExplicit() throws Exception {
        int accepted = 0;
        for (int state = 0; state < 7; state++) {
            for (int flags = 0; flags < 256; flags++) {
                byte[] request = view();
                byte[] response = sample(request, state, flags);
                boolean valid =
                        flags == 1
                                || (flags == 5 && state == 1)
                                || (state == 0
                                        && Arrays.asList(3, 5, 7, 9, 13, 17, 21).contains(flags));
                if (!valid) {
                    assertThrows(IOException.class, () -> Report.parse(request, response));
                    continue;
                }
                Report.parse(request, response);
                accepted++;
            }
        }
        assertEquals(15, accepted);
    }
}
