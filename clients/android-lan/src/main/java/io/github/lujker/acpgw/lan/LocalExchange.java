package io.github.lujker.acpgw.lan;

import java.io.Closeable;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.net.DatagramPacket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.MulticastSocket;
import java.net.Proxy;
import java.net.Socket;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.security.GeneralSecurityException;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;

import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/** One foreground operation. Only discovery may make a second attempt. */
final class LocalExchange implements ReportChannel {
    private static final long SAMPLE_MS = 200;
    private static final int CANDIDATES = 16;

    interface Route {
        void check() throws IOException;

        InetAddress destination();

        boolean permits(InetAddress host);

        void bind(MulticastSocket udp) throws IOException;

        void bind(Socket tcp) throws IOException;
    }

    private final Route route;
    private final ClientIdentity identity;
    private final LanPair pair;
    private final String computer;
    private final int port;
    private final ReportSession.Call call;
    private final LongSupplier clock;
    private final long started;
    private boolean used, closed;
    private Closeable current;
    private int questions, contact = -1, connected = -1, reply = -1;
    private int sentBytes, receivedBytes;
    private boolean writing, ambiguous;

    @Override
    public Timing timing() {
        if (!call.reading()) return null;
        if (writing || ambiguous) return Timing.of(questions, contact, connected, reply);
        return Timing.of(questions, contact, connected, reply, sentBytes, receivedBytes);
    }

    LocalExchange(
            Route route,
            ClientIdentity identity,
            LanPair pair,
            String computer,
            int port,
            ReportSession.Call call,
            LongSupplier clock)
            throws IOException {
        if (route == null
                || identity == null
                || pair == null
                || !pair.belongsTo(identity)
                || !ClientIdentity.validName(computer)
                || identity.name.equals(computer)
                || port < 1024
                || port > 65535) {
            call.fail();
            throw unavailable();
        }
        this.route = route;
        this.identity = identity;
        this.pair = pair;
        this.computer = computer;
        this.port = port;
        this.call = call;
        this.clock = clock;
        this.started = clock.getAsLong();
    }

    private synchronized void monitor(Closeable socket) throws IOException {
        if (closed) throw unavailable();
        current = socket;
    }

    @Override
    public void close() {
        Closeable socket;
        synchronized (this) {
            if (closed) return;
            closed = true;
            socket = current;
            current = null;
        }
        call.fail();
        if (socket != null) {
            try {
                socket.close();
            } catch (IOException ignored) {
                /* Already closing. */
            }
        }
    }

    private synchronized int left(long budget) throws IOException {
        long current = clock.getAsLong();
        if (closed || current < started || current - started >= budget) throw unavailable();
        return (int) (budget - (current - started));
    }

    private int check() throws IOException {
        left(TOTAL_MS);
        route.check();
        // Reuse the deadline check's elapsed clock. Observation never extends the budget.
        return (int) TOTAL_MS - left(TOTAL_MS);
    }

    @Override
    public Report exchange() throws IOException, GeneralSecurityException {
        synchronized (this) {
            if (used || closed) throw unavailable();
            used = true;
        }
        // A per-read timeout does not bound a blocked TLS write or a fragmented record.
        ScheduledExecutorService deadline =
                Executors.newSingleThreadScheduledExecutor(
                        task -> {
                            Thread guard = new Thread(task, "acpgw-link-timeout");
                            guard.setDaemon(true);
                            return guard;
                        });
        try {
            deadline.schedule(this::close, left(TOTAL_MS), TimeUnit.MILLISECONDS);
            check();
            SSLSocketFactory tls = identity.sockets(computer, pair.peer());
            InetAddress peer = discover();
            contact = check();
            try (Socket socket = new Socket(Proxy.NO_PROXY)) {
                monitor(socket);
                route.bind(socket);
                check();
                if (!socket.isBound() || !route.permits(peer)) throw unavailable();
                socket.connect(new InetSocketAddress(peer, port), Math.min(600, left(TOTAL_MS)));
                preferImmediateWrites(socket);
                check();
                try (SSLSocket secure =
                        (SSLSocket) tls.createSocket(socket, peer.getHostAddress(), port, true)) {
                    return exchangeReport(secure);
                }
            }
        } finally {
            deadline.shutdownNow();
            close();
        }
    }

    static void preferImmediateWrites(Socket socket) {
        try {
            // Small TLS records can otherwise wait for an ACK from the PC.
            socket.setTcpNoDelay(true);
        } catch (SocketException ignored) {
            // Optional latency hint. Continue with the same bound socket and deadline.
        }
    }

    private InetAddress discover() throws IOException, GeneralSecurityException {
        SecureRandom random = new SecureRandom();
        try (MulticastSocket socket = new MulticastSocket(null)) {
            monitor(socket);
            socket.setReuseAddress(false);
            route.bind(socket);
            if (!socket.isBound()
                    || !(socket.getLocalAddress() instanceof Inet4Address)
                    || socket.getLocalAddress().isAnyLocalAddress()) throw unavailable();
            socket.setTimeToLive(1);
            InetSocketAddress local = (InetSocketAddress) socket.getLocalSocketAddress();
            for (int attempt = 0; attempt < 2; attempt++) {
                check();
                byte[] nonce = new byte[16];
                random.nextBytes(nonce);
                byte[] question = pair.query(local, port, nonce);
                byte[] buffer = new byte[LanPair.PACKET_BYTES + 1];
                check();
                long sent = clock.getAsLong();
                writing = true;
                socket.send(
                        new DatagramPacket(question, question.length, route.destination(), port));
                writing = false;
                sentBytes += question.length;
                questions++;
                for (int i = 0; i < CANDIDATES; i++) {
                    long remaining = SAMPLE_MS - (clock.getAsLong() - sent);
                    if (remaining <= 0 || remaining > SAMPLE_MS) break;
                    socket.setSoTimeout((int) Math.min(remaining, left(TOTAL_MS)));
                    DatagramPacket packet = new DatagramPacket(buffer, buffer.length);
                    try {
                        socket.receive(packet);
                    } catch (SocketTimeoutException timeout) {
                        break;
                    }
                    // An unrelated, late or truncated datagram makes this count ambiguous.
                    // Keep the existing discovery rules even when we cannot show a count.
                    boolean prior = ambiguous;
                    ambiguous = true;
                    if (packet.getLength() != LanPair.PACKET_BYTES
                            || packet.getPort() < 1024
                            || !route.permits(packet.getAddress())) continue;
                    if (pair.matches(
                            question,
                            Arrays.copyOf(buffer, packet.getLength()),
                            (InetSocketAddress) packet.getSocketAddress())) {
                        check();
                        long age = clock.getAsLong() - sent;
                        if (age >= 0 && age < SAMPLE_MS) {
                            receivedBytes += packet.getLength();
                            ambiguous = prior;
                            return packet.getAddress();
                        }
                        break;
                    }
                }
            }
        }
        throw unavailable();
    }

    private Report exchangeReport(SSLSocket socket) throws IOException, GeneralSecurityException {
        socket.setEnabledProtocols(new String[] {"TLSv1.3"});
        SSLParameters params = socket.getSSLParameters();
        params.setApplicationProtocols(
                call.reading() ? new String[] {Report.V2, Report.V1} : new String[] {Report.V2});
        socket.setSSLParameters(params);
        socket.setSoTimeout(Math.min(left(TOTAL_MS), 2000));
        socket.startHandshake();
        check();
        String protocol = socket.getApplicationProtocol();
        if (!Report.V2.equals(protocol) && !(call.reading() && Report.V1.equals(protocol)))
            throw unavailable();
        byte[] nonce = receive(socket, 16);
        identity.certificate.checkValidity();
        connected = check();
        byte[] request = call.take(nonce, protocol);
        writing = true;
        socket.getOutputStream().write(request);
        socket.getOutputStream().flush();
        writing = false;
        sentBytes += request.length;
        byte[] answer =
                receive(socket, Report.V1.equals(protocol) ? Report.LEGACY_SIZE : Report.SIZE);
        // One answer per connection. Never expose controls from a valid prefix.
        socket.setSoTimeout(left(TOTAL_MS));
        if (socket.getInputStream().read() != -1) {
            ambiguous = true;
            throw new IOException("Unexpected bytes after the report");
        }
        int received = check();
        Report result = call.finish(answer);
        reply = received;
        return result;
    }

    private byte[] receive(SSLSocket socket, int length) throws IOException {
        byte[] result = new byte[length];
        InputStream input = socket.getInputStream();
        int offset = 0;
        while (offset < length) {
            socket.setSoTimeout(left(TOTAL_MS));
            int size = input.read(result, offset, length - offset);
            if (size < 0) throw new EOFException("Incomplete report");
            receivedBytes += size;
            offset += size;
        }
        return result;
    }

    private static IOException unavailable() {
        return new IOException("No verified connection to this PC");
    }
}
