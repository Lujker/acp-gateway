package io.github.lujker.acpgw.lan;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.security.spec.ECGenParameterSpec;
import java.util.Arrays;
import java.util.Base64;
import java.util.function.LongSupplier;

/** One transient test device. Only loopback addresses can be selected here. */
public final class DesktopLink {
    private static final LongSupplier CLOCK = () -> System.nanoTime() / 1_000_000;

    static final class Loopback implements LocalExchange.Route {
        final InetAddress local, remote;
        private Socket connecting;

        Loopback(int localLast, int remoteLast) throws IOException {
            local = InetAddress.getByAddress(new byte[] {127, 0, 0, (byte) localLast});
            remote = InetAddress.getByAddress(new byte[] {127, 0, 0, (byte) remoteLast});
        }

        @Override
        public void check() throws IOException {
            if (!local.isLoopbackAddress() || !remote.isLoopbackAddress()) throw new IOException();
            if (connecting != null && connecting.isConnected() && !connecting.isClosed()) {
                if (!connecting.getTcpNoDelay()) throw new AssertionError("Buffered report socket");
                connecting = null;
            }
        }

        @Override
        public InetAddress destination() {
            return remote;
        }

        @Override
        public boolean permits(InetAddress ip) {
            return remote.equals(ip);
        }

        @Override
        public void bind(MulticastSocket s) throws IOException {
            s.bind(new InetSocketAddress(local, 0));
        }

        @Override
        public void bind(Socket s) throws IOException {
            s.bind(new InetSocketAddress(local, 0));
            connecting = s;
        }
    }

    private static void say(String text) {
        System.out.println(text);
        System.out.flush();
    }

    public static void main(String[] args) throws Exception {
        BufferedReader in =
                new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
        KeyPairGenerator generator = KeyPairGenerator.getInstance("EC");
        generator.initialize(new ECGenParameterSpec("secp256r1"));
        ClientIdentity identity =
                ClientIdentity.create(
                        "phone", generator.generateKeyPair(), System.currentTimeMillis());
        say(
                ClientIdentity.display(identity.pin())
                        + " "
                        + Base64.getEncoder().encodeToString(identity.publicPem()));
        byte[] file = Base64.getDecoder().decode(in.readLine());
        byte[] peer = LanPair.other(file, identity.pin());
        LanPair pair =
                new LanPair(identity.pin(), peer, LanPair.importKey(file, identity.pin(), peer));
        Arrays.fill(file, (byte) 0);
        say(ClientIdentity.display(peer));
        ReportSession session = null;
        String task = null;
        String line;
        ReportChannel.Timing timing = null;
        while ((line = in.readLine()) != null) {
            if (line.equals("BYTES")) {
                say(timing == null ? "none" : timing.sentBytes + " " + timing.receivedBytes);
                continue;
            }
            timing = null;
            String[] fields = line.split(" ");
            if (!fields[0].equals(task)) {
                if (session != null) session.close();
                task = fields[0];
                session = new ReportSession(task, CLOCK);
            }
            Report.Op op = Report.Op.valueOf(fields[1]);
            Loopback route = new Loopback(Integer.parseInt(fields[2]), Integer.parseInt(fields[3]));
            int port = Integer.parseInt(fields[4]);
            if (op != Report.Op.SHOW && !session.allows(op, session.last())) {
                say("disabled");
                continue;
            }
            ReportSession.Call call =
                    op == Report.Op.SHOW ? session.read() : session.act(op, session.last());
            try (LocalExchange link =
                    new LocalExchange(route, identity, pair, fields[5], port, call, CLOCK)) {
                Report r;
                try {
                    r = link.exchange();
                } finally {
                    timing = link.timing();
                }
                if (op == Report.Op.SHOW) {
                    if (timing == null || timing.reply < 0)
                        throw new AssertionError("Missing complete read timing");
                    if (timing.sentBytes != timing.queries * 52 + (r.legacy ? 33 : 49)
                            || timing.receivedBytes != (r.legacy ? 138 : 183))
                        throw new AssertionError("Incorrect application byte counts");
                } else if (timing != null) throw new AssertionError("Measured an action");
                int flags = r.pending() ? 16 : 0;
                for (Report.Op action : Report.Op.values()) {
                    if (r.permits(action)) flags |= 1 << action.code;
                }
                say(
                        String.join(
                                " ",
                                r.task,
                                r.state.name(),
                                Integer.toString(flags),
                                r.legacy ? "v1" : "v2",
                                Integer.toString(r.passed),
                                Integer.toString(r.failed),
                                Integer.toString(r.skipped)));
            } catch (IOException | GeneralSecurityException rejected) {
                say(session.uncertain() ? "unconfirmed" : "unavailable");
            }
        }
        if (session != null) session.close();
    }
}
