package io.github.lujker.acpgw.lan;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.*;
import java.security.cert.Certificate;
import java.security.spec.ECGenParameterSpec;
import java.util.Arrays;
import java.util.Base64;

import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;

/**
 * JVM-only test peer for check_recovery.py. Two processes share a disposable PKCS12 fixture in the
 * private test directory. Android never uses this provider or receives this code.
 */
public final class DesktopRecovery {
    static AndroidFiles files(Path dir) {
        return new AndroidFiles(
                dir.toFile(),
                parent -> {
                    // The Windows JDK cannot open a directory channel. This host fixture tests
                    // recovery,
                    // not the Android directory syscall or power loss.
                    if (File.separatorChar == '\\') return;
                    try (java.nio.channels.FileChannel folder =
                            java.nio.channels.FileChannel.open(parent, StandardOpenOption.READ)) {
                        folder.force(true);
                    }
                });
    }

    static final class TestKeys implements PhoneStore.Keys {
        private KeyPair phone;
        private SecretKey data, key;

        void load(Path path, char[] password) throws Exception {
            KeyStore keys = KeyStore.getInstance("PKCS12");
            try (InputStream in = Files.newInputStream(path)) {
                keys.load(in, password);
            }
            phone =
                    new KeyPair(
                            keys.getCertificate("phone").getPublicKey(),
                            (PrivateKey) keys.getKey("phone", password));
            data = (SecretKey) keys.getKey("data", password);
            key = (SecretKey) keys.getKey("search", password);
        }

        void save(Path path, char[] password, Certificate certificate) throws Exception {
            KeyStore keys = KeyStore.getInstance("PKCS12");
            keys.load(null, password);
            keys.setKeyEntry(
                    "phone", phone.getPrivate(), password, new Certificate[] {certificate});
            keys.setKeyEntry("data", data, password, null);
            keys.setKeyEntry("search", key, password, null);
            try (OutputStream out =
                    Files.newOutputStream(
                            path, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE)) {
                keys.store(out, password);
            }
        }

        @Override
        public boolean empty() {
            return phone == null && data == null && key == null;
        }

        @Override
        public KeyPair signing(boolean create) throws GeneralSecurityException {
            if (create) {
                KeyPairGenerator generator = KeyPairGenerator.getInstance("EC");
                generator.initialize(new ECGenParameterSpec("secp256r1"));
                phone = generator.generateKeyPair();
            }
            return phone;
        }

        @Override
        public SecretKey storage(boolean create) throws GeneralSecurityException {
            if (create) {
                KeyGenerator generator = KeyGenerator.getInstance("AES");
                generator.init(256);
                data = generator.generateKey();
            }
            return data;
        }

        @Override
        public SecretKey discovery() {
            return key;
        }

        @Override
        public void install(SecretKey secret) {
            key = secret;
        }

        @Override
        public void erase() {
            throw new AssertionError();
        }
    }

    private static void say(String answer) {
        System.out.println(answer);
        System.out.flush();
    }

    private static String snapshot(ReportController app) {
        PhoneStore.Profile profile = app.profile();
        ReportData data = profile.last;
        if (data == null) return "paired";
        return String.join(
                " ",
                data.task,
                data.state.name(),
                Integer.toString(data.passed),
                Integer.toString(data.failed),
                Integer.toString(data.skipped),
                profile.needsCheck ? "verify" : "settled",
                app.live() == null ? "cached" : "fresh");
    }

    public static void main(String[] args) throws Exception {
        BufferedReader in =
                new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
        Path dir = Path.of(args[0]);
        Path data = dir.resolve("simulation.p12");
        TestKeys keys = new TestKeys();
        char[] password = in.readLine().toCharArray();
        if (Files.exists(data)) keys.load(data, password);
        PhoneStore vault = new PhoneStore(keys, files(dir));
        PhoneStore.Profile phone = vault.open();
        if (phone == null) {
            phone = vault.create();
            say(
                    phone.self.name
                            + " "
                            + ClientIdentity.display(phone.self.pin())
                            + " "
                            + Base64.getEncoder().encodeToString(phone.self.publicPem()));
            String[] config = in.readLine().split(" ");
            byte[] file = Base64.getDecoder().decode(config[0]);
            try (PairOffer offer = PairOffer.read(phone.self, new ByteArrayInputStream(file))) {
                if (!config[1].equals(offer.fingerprint())) throw new IOException("Wrong PC");
                String hex = config[1].replace(":", "");
                phone =
                        vault.pair(
                                phone,
                                offer,
                                "mini",
                                Ipv4Lan.parse("192.168.10.0/24"),
                                Integer.parseInt(args[3]),
                                hex.substring(hex.length() - 8));
            } finally {
                Arrays.fill(file, (byte) 0);
            }
            keys.save(data, password, phone.self.certificate);
        }
        Arrays.fill(password, '\0');
        DesktopLink.Loopback path =
                new DesktopLink.Loopback(Integer.parseInt(args[1]), Integer.parseInt(args[2]));
        try (ReportController app =
                new ReportController(
                        vault,
                        phone,
                        () -> System.nanoTime() / 1_000_000,
                        System::currentTimeMillis)) {
            say(snapshot(app));
            ReportChannel.Timing timing = null;
            String line;
            while ((line = in.readLine()) != null) {
                if (line.equals("TIMING")) {
                    if (timing == null) say("none");
                    else
                        say(
                                timing.queries
                                        + " "
                                        + timing.contact
                                        + " "
                                        + timing.connected
                                        + " "
                                        + timing.reply
                                        + " "
                                        + timing.sentBytes
                                        + " "
                                        + timing.receivedBytes);
                    continue;
                }
                timing = null;
                String[] parts = line.split(" ");
                try {
                    if (parts[0].equals("SHOW")) {
                        if (!app.profile().mayRead(parts[1])) {
                            say("disabled");
                            continue;
                        }
                        ReportController.Job read = app.read(parts[1], path);
                        try {
                            read.execute();
                        } finally {
                            timing = read.timing();
                        }
                    } else if (parts[0].equals("RUN")) {
                        Report shown = app.live();
                        if (!app.allows(Report.Op.RUN, shown)) {
                            say("disabled");
                            continue;
                        }
                        app.action(Report.Op.RUN, shown, path).execute();
                    } else if (!line.equals("SNAPSHOT")) throw new AssertionError();
                    say(snapshot(app));
                } catch (IOException unavailable) {
                    if (app.reopenRequired()) throw unavailable;
                    say("interrupted " + snapshot(app));
                }
            }
        }
    }
}
