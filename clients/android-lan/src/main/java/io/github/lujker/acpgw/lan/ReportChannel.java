package io.github.lujker.acpgw.lan;

import java.io.Closeable;
import java.io.IOException;
import java.security.GeneralSecurityException;

/** A single request. Closing before or during exchange must cancel the call. */
interface ReportChannel extends Closeable {
    long TOTAL_MS = 14_000;

    /** Display-only times since the user started this read. No task or peer identity. */
    final class Timing {
        final int queries, contact, connected, reply;

        private Timing(int queries, int contact, int connected, int reply) {
            this.queries = queries;
            this.contact = contact;
            this.connected = connected;
            this.reply = reply;
        }

        static Timing of(int queries, int contact, int connected, int reply) {
            if (queries < 1 || queries > 2) return null;
            int previous = 0;
            for (int stage : new int[] {contact, connected, reply}) {
                if (stage == -1) previous = (int) TOTAL_MS;
                else if (stage < previous || stage >= TOTAL_MS) return null;
                else previous = stage;
            }
            return new Timing(queries, contact, connected, reply);
        }
    }

    default Timing timing() {
        return null;
    }

    Report exchange() throws IOException, GeneralSecurityException;

    @Override
    void close();
}
