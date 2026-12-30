package io.github.lujker.acpgw.lan;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.Arrays;
import java.util.regex.Pattern;

/** A single response from the pinned PC. No human text or paths are accepted. */
final class Report {
    static final String V1 = "acpgw-offline-task/1";
    static final String V2 = "acpgw-offline-task/2";
    static final int PREFIX = 33;
    static final int LEGACY_SIZE = 70;
    static final int SIZE = 115;
    private static final Pattern ID = Pattern.compile("[0-9a-f]{32}");
    private static final byte[] EMPTY = new byte[16];
    private static final long YEAR_10000 = 253402300800L;

    enum Op {
        SHOW(0),
        RUN(1),
        CANCEL(2),
        ASK(3);
        final int code;

        Op(int code) {
            this.code = code;
        }
    }

    // Indices on the wire. Append only.
    enum State {
        PREPARED,
        QUEUED,
        SUCCEEDED,
        FAILED,
        CANCELLED,
        EXPIRED,
        UNKNOWN
    }

    final String task;
    final State state;
    final long created, deadline, updated;
    final int passed, failed, skipped;
    final boolean legacy;
    final int accessLeft, taskLeft;
    private final byte[] session;
    private final int flags;

    static boolean validId(String value) {
        return value != null && ID.matcher(value).matches();
    }

    static byte[] request(String id, Op op, byte[] challenge, boolean legacy, byte[] label)
            throws IOException {
        require(validId(id) && op != null && challenge != null && challenge.length == 16);
        if (op == Op.SHOW) {
            require(label == null);
        } else {
            require(!legacy && label != null && label.length == 16 && !Arrays.equals(label, EMPTY));
        }
        ByteBuffer data = ByteBuffer.allocate(legacy ? PREFIX : PREFIX + 16);
        data.put(challenge);
        for (int i = 0; i < id.length(); i += 2) {
            data.put((byte) Integer.parseInt(id.substring(i, i + 2), 16));
        }
        data.put((byte) op.code);
        if (!legacy) data.put(op == Op.SHOW ? EMPTY : label);
        return data.array();
    }

    static Report parse(byte[] packet, byte[] answer) throws IOException {
        require(packet != null && answer != null);
        boolean old = packet.length == PREFIX;
        require(old || packet.length == PREFIX + 16);
        require(answer.length == (old ? LEGACY_SIZE : SIZE));
        for (int i = 0; i < PREFIX; i++) require(answer[i] == packet[i]);
        return new Report(packet, ByteBuffer.wrap(answer), old);
    }

    private Report(byte[] packet, ByteBuffer data, boolean old) throws IOException {
        StringBuilder id = new StringBuilder(32);
        for (int i = 16; i < 32; i++) {
            id.append(Character.forDigit((packet[i] & 255) >>> 4, 16));
            id.append(Character.forDigit(packet[i] & 15, 16));
        }
        task = id.toString();
        int op = packet[32] & 255;
        require(op <= Op.ASK.code);
        data.position(PREFIX);
        int index = data.get() & 255;
        require(index < State.values().length);
        state = State.values()[index];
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
        require(state == State.SUCCEEDED || (passed == 0 && failed == 0 && skipped == 0));

        legacy = old;
        if (legacy) {
            require(op == Op.SHOW.code);
            session = null;
            flags = 1;
            accessLeft = taskLeft = 0;
            return;
        }

        session = new byte[16];
        data.get(session);
        require(!Arrays.equals(session, EMPTY));
        byte[] sent = Arrays.copyOfRange(packet, PREFIX, PREFIX + 16);
        require(Arrays.equals(sent, op == Op.SHOW.code ? EMPTY : session));
        flags = data.get() & 255;
        long issued = data.getLong();
        long expires = data.getLong();
        long observed = data.getLong();
        accessLeft = data.getShort() & 65535;
        taskLeft = data.getShort() & 65535;
        require(
                created <= issued
                        && issued <= observed
                        && observed < expires
                        && expires < YEAR_10000
                        && expires - issued <= 600
                        && updated <= observed);
        require(accessLeft <= expires - observed && taskLeft <= Math.max(0, deadline - observed));
        require((flags & 1) != 0 && (flags & ~31) == 0);
        // Run, ask and awaiting a decision are mutually exclusive.
        require(Integer.bitCount(flags & (2 | 8 | 16)) <= 1);
        if (flags != 1) {
            require(accessLeft > 0 && taskLeft > 0);
            require(state == State.PREPARED || (state == State.QUEUED && flags == 5));
        }
        if (op == Op.ASK.code) {
            require(state == State.PREPARED && (pending() || flags == 1));
        }
        if (op == Op.RUN.code || op == Op.CANCEL.code) {
            require(state != State.PREPARED);
        }
    }

    byte[] label() {
        return session == null ? null : session.clone();
    }

    boolean pending() {
        return (flags & 16) != 0;
    }

    boolean permits(Op op) {
        return (flags & (1 << op.code)) != 0;
    }

    private static int count(ByteBuffer data) throws IOException {
        int value = data.getInt();
        require(0 <= value && value <= 1_000_000_000);
        return value;
    }

    private static void require(boolean valid) throws IOException {
        if (!valid) throw new IOException("Unverified local report");
    }
}
