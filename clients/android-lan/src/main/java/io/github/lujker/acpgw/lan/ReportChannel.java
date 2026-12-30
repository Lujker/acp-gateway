package io.github.lujker.acpgw.lan;

import java.io.Closeable;
import java.io.IOException;
import java.security.GeneralSecurityException;

/** A single request. Closing before or during exchange must cancel the call. */
interface ReportChannel extends Closeable {
    long TOTAL_MS = 14_000;

    /** Display-only measurements for one read. No task or peer identity. */
    final class Timing {
        final int queries, contact, connected, reply;

        // Payload accepted by writes and returned by reads. Neither is proof of delivery.
        final int sentBytes, receivedBytes;

        private Timing(int queries, int contact, int connected, int reply, int sent, int received) {
            this.queries = queries;
            this.contact = contact;
            this.connected = connected;
            this.reply = reply;
            boolean measured = plausibleCounts(sent, received);
            sentBytes = measured ? sent : -1;
            receivedBytes = measured ? received : -1;
        }

        private boolean plausibleCounts(int sent, int received) {
            int discovery = queries * LanPair.PACKET_BYTES;
            if (sent < discovery || received < 0) return false;
            if (contact < 0) return sent == discovery && received == 0;
            if (received < LanPair.PACKET_BYTES) return false;
            int challenged = LanPair.PACKET_BYTES + 16;
            if (connected < 0) return sent == discovery && received <= challenged;
            if (sent == discovery) return reply < 0 && received == challenged;
            int frame;
            if (sent == discovery + Report.PREFIX) frame = Report.LEGACY_SIZE;
            else if (sent == discovery + Report.PREFIX + 16) frame = Report.SIZE;
            else return false;
            // A complete frame can still fail verification. Never infer a stage from length.
            return received == challenged + frame
                    || (reply < 0 && received >= challenged && received < challenged + frame);
        }

        static Timing of(int queries, int contact, int connected, int reply) {
            return of(queries, contact, connected, reply, -1, -1);
        }

        static Timing of(
                int queries, int contact, int connected, int reply, int sent, int received) {
            if (queries < 1 || queries > 2) return null;
            int previous = 0;
            for (int stage : new int[] {contact, connected, reply}) {
                if (stage == -1) previous = (int) TOTAL_MS;
                else if (stage < previous || stage >= TOTAL_MS) return null;
                else previous = stage;
            }
            return new Timing(queries, contact, connected, reply, sent, received);
        }
    }

    default Timing timing() {
        return null;
    }

    Report exchange() throws IOException, GeneralSecurityException;

    @Override
    void close();
}
