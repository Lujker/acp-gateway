package io.github.lujker.acpgw.lan;

import java.io.Closeable;
import java.io.DataInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Arrays;

import javax.crypto.SecretKey;

/** One transient local file. It grants no trust until the user compares the PC pin. */
final class PairOffer implements Closeable {
    private byte[] contents;
    private final byte[] peer;
    private final String suffix;

    private PairOffer(byte[] file, byte[] remote) {
        contents = file;
        peer = remote;
        String hex = fingerprint().replace(":", "");
        suffix = hex.substring(hex.length() - 8);
    }

    static PairOffer read(ClientIdentity self, InputStream input) throws IOException {
        if (input == null) throw new IOException("No pair file");
        byte[] file = new byte[LanPair.FILE_BYTES];
        try {
            new DataInputStream(input).readFully(file);
            if (input.read() != -1) throw new IOException("Unexpected bytes after the key");
            return new PairOffer(file, LanPair.other(file, self.pin()));
        } catch (IOException | RuntimeException failure) {
            Arrays.fill(file, (byte) 0);
            throw failure;
        }
    }

    String fingerprint() {
        return ClientIdentity.display(peer);
    }

    byte[] peer() {
        return peer.clone();
    }

    synchronized boolean matches(String code) {
        return contents != null
                && code != null
                && code.matches("[a-fA-F0-9]{8}")
                && suffix.equalsIgnoreCase(code);
    }

    synchronized SecretKey confirm(ClientIdentity self, String code) throws IOException {
        if (!matches(code)) throw new IOException("Confirm the PC fingerprint");
        try {
            return LanPair.importKey(contents, self.pin(), peer);
        } finally {
            close();
        }
    }

    @Override
    public synchronized void close() {
        if (contents != null) Arrays.fill(contents, (byte) 0);
        contents = null;
    }
}
