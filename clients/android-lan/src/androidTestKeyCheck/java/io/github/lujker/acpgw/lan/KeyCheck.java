package io.github.lujker.acpgw.lan;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Bundle;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyPair;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.Signature;
import java.util.Arrays;

import javax.crypto.spec.SecretKeySpec;

/**
 * Device-only, no-network smoke test. Never run against the user's app or reuse a profile. The
 * target has its own UID, and even there a nonempty Keystore or journal is a hard stop.
 */
public final class KeyCheck extends Instrumentation {
    private static final String TARGET = "io.github.lujker.acpgw.lan.keycheck";
    private String phase = "target";

    @Override
    public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        start();
    }

    @Override
    public void onStart() {
        super.onStart();
        Bundle result = new Bundle();
        int code = Activity.RESULT_CANCELED;
        try {
            runProbe(getTargetContext());
            result.putString("stream", "\nACP_KEYCHECK PASS\n");
            code = Activity.RESULT_OK;
        } catch (Exception | AssertionError failure) {
            // Report only a bounded stage name and exception type, never keys or device IDs.
            result.putString(
                    "stream",
                    "\nACP_KEYCHECK FAIL "
                            + phase
                            + " "
                            + failure.getClass().getSimpleName()
                            + "\n");
        }
        finish(code, result);
    }

    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    private void runProbe(Context target) throws Exception {
        check(TARGET.equals(target.getPackageName()));
        check((TARGET + ".test").equals(getContext().getPackageName()));
        check((target.getApplicationInfo().flags & ApplicationInfo.FLAG_TEST_ONLY) != 0);
        check(
                target.checkSelfPermission("android.permission.INTERNET")
                        == PackageManager.PERMISSION_DENIED);
        phase = "empty";
        AndroidKeys keys = new AndroidKeys();
        AndroidFiles files = AndroidDirectory.journal(target.getNoBackupFilesDir());
        check(keys.empty() && files.read() == null);
        try {
            phase = "create";
            PhoneStore vault = new PhoneStore(keys, files);
            check(vault.open() == null);
            PhoneStore.Profile phone = vault.create();
            phase = "sign";
            KeyPair pair = keys.signing(false);
            check(pair.getPrivate().getEncoded() == null);
            check(keys.storage(false).getEncoded() == null);
            testSignature(pair, phone.self.pin(), "SHA256withECDSA");
            testSignature(pair, phone.self.pin(), "NONEwithECDSA");
            phase = "pair";
            PhoneStore.Profile paired = pair(vault, phone);
            check(keys.discovery().getEncoded() == null);

            phase = "reopen";
            PhoneStore other =
                    new PhoneStore(
                            new AndroidKeys(),
                            AndroidDirectory.journal(target.getNoBackupFilesDir()));
            PhoneStore.Profile saved = other.open();
            check(saved.pc != null && saved.pc.name.equals("mini") && saved.pc.port == 8769);
            check(Arrays.equals(saved.self.pin(), paired.self.pin()));
            check(Arrays.equals(saved.pc.pair.peer(), paired.pc.pair.peer()));
            check(Arrays.equals(query(saved.pc.pair), query(paired.pc.pair)));
            phase = "integrity";
            byte[] copy = files.read();
            copy[copy.length - 1] ^= 1;
            try {
                PhoneRecord.open(keys, copy);
                throw new AssertionError();
            } catch (GeneralSecurityException | IOException expected) {
                // Only the in-memory copy was changed. Reopen the original before forgetting it.
            }
            phase = "forget";
            other.forget(other.requestErase(other.open()));
            check(new AndroidKeys().empty() && files.read() == null);
        } finally {
            // The namespace and the initial absence of all three aliases were checked above.
            try {
                keys.erase();
            } finally {
                files.delete();
            }
        }
    }

    private static void testSignature(KeyPair pair, byte[] challenge, String algorithm)
            throws Exception {
        Signature signer = Signature.getInstance(algorithm);
        signer.initSign(pair.getPrivate());
        signer.update(
                algorithm.equals("NONEwithECDSA")
                        ? MessageDigest.getInstance("SHA-256").digest(challenge)
                        : challenge);
        Signature verifier = Signature.getInstance("SHA256withECDSA");
        verifier.initVerify(pair.getPublic());
        verifier.update(challenge);
        check(verifier.verify(signer.sign()));
    }

    private static byte[] query(LanPair pair) throws Exception {
        InetAddress local = InetAddress.getByAddress(new byte[] {127, 0, 0, 1});
        return pair.query(new InetSocketAddress(local, 12345), 8769, new byte[16]);
    }

    private static PhoneStore.Profile pair(PhoneStore vault, PhoneStore.Profile phone)
            throws Exception {
        byte[] key = new byte[32], peer = new byte[32], file = new byte[LanPair.FILE_BYTES];
        new SecureRandom().nextBytes(key);
        try {
            ByteBuffer.wrap(file)
                    .put("acpgw-lan-key-v1\n".getBytes(StandardCharsets.US_ASCII))
                    .put(peer)
                    .put(phone.self.pin())
                    .put(key);
            try (PairOffer offer = PairOffer.read(phone.self, new ByteArrayInputStream(file))) {
                PhoneStore.Profile paired =
                        vault.pair(
                                phone,
                                offer,
                                "mini",
                                Ipv4Lan.parse("192.168.10.0/24"),
                                8769,
                                "00000000");
                LanPair expected =
                        new LanPair(phone.self.pin(), peer, new SecretKeySpec(key, "HmacSHA256"));
                check(Arrays.equals(query(expected), query(paired.pc.pair)));
                return paired;
            }
        } finally {
            Arrays.fill(key, (byte) 0);
            Arrays.fill(file, (byte) 0);
        }
    }
}
