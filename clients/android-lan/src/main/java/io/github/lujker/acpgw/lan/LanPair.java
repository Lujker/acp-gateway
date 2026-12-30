package io.github.lujker.acpgw.lan;

import java.io.IOException;
import java.net.Inet4Address;
import java.net.InetSocketAddress;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.Arrays;

import javax.crypto.Mac;
import javax.crypto.SecretKey;
import javax.crypto.spec.SecretKeySpec;

/** Existing desktop pair file. An authenticated address hint is never a TLS identity. */
final class LanPair {
    private static final byte[] MAGIC = "acpgw-lan-key-v1\n".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] QUERY = {'A', 'C', 'Q', '1'};
    private static final byte[] ANSWER = {'A', 'C', 'R', '1'};
    private static final String HMAC = "HmacSHA256";
    static final int FILE_BYTES = MAGIC.length + 96;
    static final int PACKET_BYTES = 52;

    private final byte[] local, remote;
    private final SecretKey key;

    LanPair(byte[] local, byte[] remote, SecretKey key) throws IOException {
        if (local.length != 32
                || remote.length != 32
                || Arrays.equals(local, remote)
                || key == null
                || !HMAC.equalsIgnoreCase(key.getAlgorithm())) throw invalid();
        this.local = local.clone();
        this.remote = remote.clone();
        this.key = key;
    }

    boolean belongsTo(ClientIdentity identity) {
        return Arrays.equals(local, identity.pin());
    }

    byte[] peer() {
        return remote.clone();
    }

    static byte[] other(byte[] file, byte[] self) throws IOException {
        if (file.length != FILE_BYTES || !Arrays.equals(MAGIC, Arrays.copyOf(file, MAGIC.length)))
            throw invalid();
        byte[] left = Arrays.copyOfRange(file, MAGIC.length, MAGIC.length + 32);
        byte[] right = Arrays.copyOfRange(file, MAGIC.length + 32, MAGIC.length + 64);
        int i = 0;
        while (i < left.length && left[i] == right[i]) i++;
        if (i == left.length || (left[i] & 255) > (right[i] & 255)) throw invalid();
        if (Arrays.equals(left, self)) return right;
        if (Arrays.equals(right, self)) return left;
        throw invalid();
    }

    static SecretKey importKey(byte[] file, byte[] self, byte[] confirmedPeer) throws IOException {
        if (!MessageDigest.isEqual(other(file, self), confirmedPeer)) throw invalid();
        return new SecretKeySpec(file, FILE_BYTES - 32, 32, HMAC);
    }

    byte[] query(InetSocketAddress from, int port, byte[] nonce)
            throws GeneralSecurityException, IOException {
        if (port < 1024 || port > 65535 || nonce.length != 16) throw invalid();
        ByteBuffer packet = ByteBuffer.allocate(PACKET_BYTES).put(QUERY).put(nonce);
        Mac mac = Mac.getInstance(HMAC);
        mac.init(key);
        mac.update(packet.array(), 0, 20);
        mac.update(local);
        mac.update(remote);
        mac.update(endpoint(from));
        mac.update(ByteBuffer.allocate(2).putShort((short) port).array());
        return packet.put(mac.doFinal()).array();
    }

    boolean matches(byte[] query, byte[] response, InetSocketAddress from)
            throws GeneralSecurityException, IOException {
        if (query.length != PACKET_BYTES || response.length != PACKET_BYTES) return false;
        ByteBuffer packet = ByteBuffer.allocate(PACKET_BYTES).put(ANSWER).put(query, 4, 16);
        Mac mac = Mac.getInstance(HMAC);
        mac.init(key);
        mac.update(packet.array(), 0, 20);
        mac.update(local);
        mac.update(remote);
        mac.update(query, 20, 32);
        mac.update(endpoint(from));
        return MessageDigest.isEqual(packet.put(mac.doFinal()).array(), response);
    }

    private static byte[] endpoint(InetSocketAddress address) throws IOException {
        if (!(address.getAddress() instanceof Inet4Address) || address.getPort() < 1024)
            throw invalid();
        return ByteBuffer.allocate(6)
                .put(address.getAddress().getAddress())
                .putShort((short) address.getPort())
                .array();
    }

    private static IOException invalid() {
        return new IOException("Invalid LAN pair");
    }
}
