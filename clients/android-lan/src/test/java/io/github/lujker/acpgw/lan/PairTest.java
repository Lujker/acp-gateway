package io.github.lujker.acpgw.lan;

import static org.junit.Assert.*;

import org.junit.Test;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.security.cert.*;
import java.security.spec.ECGenParameterSpec;
import java.util.Arrays;

import javax.crypto.SecretKey;
import javax.crypto.spec.SecretKeySpec;

public final class PairTest {
    static KeyPair keys(String curve) throws GeneralSecurityException {
        KeyPairGenerator generator = KeyPairGenerator.getInstance("EC");
        generator.initialize(new ECGenParameterSpec(curve));
        return generator.generateKeyPair();
    }

    static ClientIdentity device(String name) throws Exception {
        KeyPair pair = keys("secp256r1");
        return ClientIdentity.create(name, pair, System.currentTimeMillis());
    }

    private static byte[] repeat(int value) {
        byte[] array = new byte[32];
        Arrays.fill(array, (byte) value);
        return array;
    }

    private static byte[] header(int a, int b) {
        return ByteBuffer.allocate(LanPair.FILE_BYTES)
                .put("acpgw-lan-key-v1\n".getBytes(StandardCharsets.US_ASCII))
                .put(repeat(a))
                .put(repeat(b))
                .put(repeat(3))
                .array();
    }

    @Test
    public void exportContainsOnlyThePublicCertificateAndRoundTrips() throws Exception {
        ClientIdentity identity = device("phone_4e6d");
        String pem = new String(identity.publicPem(), StandardCharsets.US_ASCII);
        assertTrue(pem.startsWith("-----BEGIN CERTIFICATE-----\n"));
        assertTrue(pem.endsWith("-----END CERTIFICATE-----\n"));
        assertFalse(pem.contains("PRIVATE"));
        X509Certificate parsed =
                (X509Certificate)
                        CertificateFactory.getInstance("X.509")
                                .generateCertificate(
                                        new ByteArrayInputStream(identity.publicPem()));
        parsed.verify(parsed.getPublicKey());
        parsed.checkValidity();
        assertArrayEquals(
                MessageDigest.getInstance("SHA-256").digest(parsed.getEncoded()), identity.pin());
        ClientIdentity.verifyPeer(new X509Certificate[] {parsed}, "phone_4e6d", identity.pin());
        assertTrue(ClientIdentity.display(identity.pin()).matches("([0-9A-F]{2}:){31}[0-9A-F]{2}"));
        byte[] copy = identity.pin();
        copy[2] ^= 1;
        assertFalse(Arrays.equals(copy, identity.pin()));
    }

    @Test
    public void eachSideChecksNameExactCertificateAndLifetime() throws Exception {
        ClientIdentity pc = device("desk");
        ClientIdentity other = device("desk");
        X509Certificate[] chain = {pc.certificate};
        assertThrows(
                CertificateException.class,
                () -> ClientIdentity.verifyPeer(chain, "other", pc.pin()));
        assertThrows(
                CertificateException.class,
                () -> ClientIdentity.verifyPeer(chain, "desk", other.pin()));
        assertThrows(
                CertificateException.class,
                () -> ClientIdentity.verifyPeer(null, "desk", pc.pin()));
        assertThrows(
                CertificateException.class,
                () -> ClientIdentity.verifyPeer(new X509Certificate[0], "desk", pc.pin()));
        assertThrows(
                CertificateException.class,
                () ->
                        ClientIdentity.verifyPeer(
                                new X509Certificate[] {pc.certificate, other.certificate},
                                "desk",
                                pc.pin()));
        assertThrows(
                GeneralSecurityException.class,
                () -> ClientIdentity.create("desk", keys("secp256r1"), 1_500_000_000_000L));
        assertThrows(
                GeneralSecurityException.class,
                () -> ClientIdentity.create("desk", keys("secp384r1"), System.currentTimeMillis()));
        for (String invalid :
                new String[] {"", "name,OU=x", "X", "5a", "л", "desk.example", "a".repeat(65)}) {
            assertFalse(ClientIdentity.validName(invalid));
        }
    }

    @Test
    public void restoredCertificateMustStillBelongToThisDeviceKey() throws Exception {
        KeyPair key = keys("secp256r1");
        ClientIdentity identity = ClientIdentity.create("phone", key, System.currentTimeMillis());
        assertArrayEquals(
                identity.pin(),
                ClientIdentity.restore("phone", key, identity.certificate.getEncoded()).pin());
        assertThrows(
                GeneralSecurityException.class,
                () ->
                        ClientIdentity.restore(
                                "phone", keys("secp256r1"), identity.certificate.getEncoded()));
        assertThrows(
                GeneralSecurityException.class,
                () -> ClientIdentity.restore("other", key, identity.certificate.getEncoded()));
        assertThrows(
                GeneralSecurityException.class,
                () -> ClientIdentity.restore("phone", key, identity.publicPem()));
    }

    @Test
    public void onlyOneCanonicalDiscoveryFileForThisPair() throws Exception {
        byte[] file = header(1, 2);
        assertArrayEquals(repeat(2), LanPair.other(file, repeat(1)));
        assertArrayEquals(repeat(1), LanPair.other(file, repeat(2)));
        assertArrayEquals(repeat(240), LanPair.other(header(1, 240), repeat(1)));
        assertThrows(IOException.class, () -> LanPair.other(file, repeat(9)));
        for (byte[] bad :
                new byte[][] {
                    header(2, 1),
                    header(1, 1),
                    header(2, 3),
                    Arrays.copyOf(file, file.length - 1),
                    Arrays.copyOf(file, file.length + 1),
                    new byte[file.length]
                }) {
            assertThrows(IOException.class, () -> LanPair.other(bad, repeat(1)));
        }
        byte[] remote = repeat(2);
        assertThrows(IOException.class, () -> LanPair.importKey(file, repeat(1), repeat(3)));
        SecretKey key = LanPair.importKey(file, repeat(1), remote);
        assertEquals("HmacSHA256", key.getAlgorithm());
        assertArrayEquals(repeat(3), key.getEncoded());
    }

    static byte[] hex(String s) {
        byte[] value = new byte[s.length() / 2];
        for (int i = 0; i < value.length; i++)
            value[i] = (byte) Integer.parseInt(s.substring(2 * i, 2 * i + 2), 16);
        return value;
    }

    @Test
    public void pairMatchesTheDesktopOnTheSameEndpoint() throws Exception {
        LanPair pair =
                new LanPair(repeat(1), repeat(2), new SecretKeySpec(repeat(3), "HmacSHA256"));
        InetAddress local = InetAddress.getByAddress(new byte[] {(byte) 192, (byte) 168, 14, 6});
        InetAddress desk = InetAddress.getByAddress(new byte[] {(byte) 192, (byte) 168, 14, 14});
        InetSocketAddress source = new InetSocketAddress(desk, 18188);
        byte[] expected =
                hex(
                        "4143513100000000000000000000000000000000e9bbe5e2f56e60939395108025f474ea2622102b5b05bbb064bdad2ccf1dd095");
        byte[] response =
                hex(
                        "41435231000000000000000000000000000000003c458860e5bc2e1601f36031c63eb50cb401e21f2e236efd7f88b0d7bd3ace5e");
        byte[] actual = pair.query(new InetSocketAddress(local, 17000), 8769, new byte[16]);
        assertArrayEquals(expected, actual);
        assertTrue(pair.matches(actual, response, source));
        assertFalse(pair.matches(actual, response, new InetSocketAddress(desk, 18187)));
        assertFalse(pair.matches(actual, response, new InetSocketAddress(local, 18188)));
        assertFalse(pair.matches(actual, Arrays.copyOf(response, 53), source));
        assertFalse(pair.matches(actual, Arrays.copyOf(response, 51), source));
        byte[] fresh = pair.query(new InetSocketAddress(local, 17001), 8769, new byte[16]);
        assertFalse(pair.matches(fresh, response, source));
    }

    @Test
    public void subnetMustBeExactAndPrivateWithoutAnyNameLookup() throws Exception {
        for (String cidr :
                new String[] {
                    "10.0.0.0/8", "172.16.0.0/12", "192.168.3.0/24", "169.254.0.0/16", "10.3.0.8/30"
                }) {
            assertEquals(cidr, Ipv4Lan.parse(cidr).toString());
        }
        for (String cidr :
                new String[] {
                    "",
                    "pc.local/24",
                    "127.0.0.0/8",
                    "0.0.0.0/0",
                    "224.0.0.0/4",
                    "10.0.0.0/7",
                    "192.168.0.1/24",
                    "172.15.0.0/16",
                    "10.1/16",
                    "10.0.0.0/31",
                    "2001:db8::/32",
                    "10.0.0.0/32",
                    "172.32.0.0/12",
                    "192.168.0.01/24",
                    "10.0.0.0/08",
                    "10.0.0.0/36",
                    "10.0.0.0/8\n"
                }) {
            assertThrows(IllegalArgumentException.class, () -> Ipv4Lan.parse(cidr));
        }
        Ipv4Lan lan = Ipv4Lan.parse("10.3.0.8/30");
        InetAddress here = InetAddress.getByAddress(new byte[] {10, 3, 0, 9});
        assertTrue(lan.member(here));
        assertFalse(lan.neighbor(here, here));
        assertTrue(lan.neighbor(here, InetAddress.getByAddress(new byte[] {10, 3, 0, 10})));
        for (int i : new int[] {0, 7, 8, 11, 12, 15, 255}) {
            assertFalse(
                    lan.neighbor(here, InetAddress.getByAddress(new byte[] {10, 3, 0, (byte) i})));
        }
    }
}
