package io.github.lujker.acpgw.lan;

import static org.junit.Assert.*;

import org.junit.Test;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyPair;
import java.util.Arrays;

import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.SecretKeySpec;

public final class PhoneStoreTest {
    static final class Memory implements PhoneStore.Keys, PhoneStore.Journal {
        KeyPair signing;
        SecretKey storage, discovery;
        byte[] file;
        boolean drop, reject;
        int writes;

        @Override
        public boolean empty() {
            return signing == null && storage == null && discovery == null;
        }

        @Override
        public KeyPair signing(boolean create) throws GeneralSecurityException {
            if (create) {
                assertNull(signing);
                signing = PairTest.keys("secp256r1");
            }
            if (signing == null) throw new GeneralSecurityException();
            return signing;
        }

        @Override
        public SecretKey storage(boolean create) throws GeneralSecurityException {
            if (create) {
                assertNull(storage);
                KeyGenerator gen = KeyGenerator.getInstance("AES");
                gen.init(256);
                storage = gen.generateKey();
            }
            if (storage == null) throw new GeneralSecurityException();
            return storage;
        }

        @Override
        public SecretKey discovery() {
            return discovery;
        }

        @Override
        public void install(SecretKey key) {
            assertNull(discovery);
            discovery = new SecretKeySpec(key.getEncoded(), "HmacSHA256");
        }

        @Override
        public void erase() {
            signing = null;
            storage = discovery = null;
        }

        @Override
        public byte[] read() {
            return file == null ? null : file.clone();
        }

        @Override
        public void write(byte[] record) throws IOException {
            writes++;
            if (reject) throw new IOException();
            if (!drop) file = record.clone();
        }

        @Override
        public void delete() {
            file = null;
        }
    }

    @Test
    public void obsoleteConfirmationCannotEraseANewPair() throws Exception {
        PhoneStore.Profile old = linked(store);
        PhoneStore.Erase stale = store.requestErase(old);
        org.junit.function.ThrowingRunnable delayed = () -> store.forget(stale);
        store.forget(store.requestErase(old));
        PhoneStore.Profile fresh = linked(store);
        assertThrows(IOException.class, delayed);
        assertArrayEquals(fresh.self.pin(), store.open().self.pin());
        assertFalse(Arrays.equals(old.self.pin(), fresh.self.pin()));
    }

    @Test
    public void eraseAfterFailedOpenMustReferToThatFailure() throws Exception {
        assertThrows(IOException.class, () -> store.requestErase(null));
        assertNull(store.open());
        assertThrows(IOException.class, () -> store.requestErase(null));
        PhoneStore.Profile first = store.create();
        byte[] intact = device.read();
        device.file[1] ^= 1;
        assertThrows(IOException.class, store::open);
        PhoneStore.Erase recovery = store.requestErase(null);
        device.file = intact;
        PhoneStore.Profile healthy = store.open();
        assertThrows(IOException.class, () -> store.requestErase(first));
        assertThrows(IOException.class, () -> store.forget(recovery));
        assertThrows(IOException.class, () -> store.forget(null));
        PhoneStore.Erase obsolete = store.requestErase(healthy);
        PhoneStore.Erase current = store.requestErase(healthy);
        assertThrows(IOException.class, () -> store.forget(obsolete));
        store.forget(current);
        assertThrows(IOException.class, () -> store.forget(current));
        assertTrue(device.empty());
    }

    private final Memory device = new Memory();
    private final PhoneStore store = new PhoneStore(device, device);
    static final Ipv4Lan HOME = Ipv4Lan.parse("192.168.10.0/24");
    static final long RECEIVED = 1_800_000_123_000L;

    static PhoneStore.Profile start(PhoneStore vault) throws Exception {
        assertNull(vault.open());
        return vault.create();
    }

    static byte[] input(PhoneStore.Profile phone) {
        byte[] key = new byte[32];
        Arrays.fill(key, (byte) 0x3c);
        return ByteBuffer.allocate(LanPair.FILE_BYTES)
                .put("acpgw-lan-key-v1\n".getBytes(StandardCharsets.US_ASCII))
                .put(new byte[32])
                .put(phone.self.pin())
                .put(key)
                .array();
    }

    static PairOffer offer(PhoneStore.Profile phone) throws IOException {
        return PairOffer.read(phone.self, new ByteArrayInputStream(input(phone)));
    }

    static PhoneStore.Profile linked(PhoneStore store) throws Exception {
        PhoneStore.Profile phone = start(store);
        try (PairOffer file = offer(phone)) {
            return store.pair(phone, file, "desk", HOME, 8769, "00000000");
        }
    }

    static Report seen(int state) throws IOException {
        byte[] request = ReportTest.view();
        return Report.parse(request, ReportTest.sample(request, state, state == 0 ? 7 : 1));
    }

    @Test
    public void setupIsExplicitAndASecondPairCannotReplaceTheFirst() throws Exception {
        assertNull(store.open());
        assertTrue(device.empty());
        assertNull(device.file);
        PhoneStore.Profile ready = linked(store);
        assertTrue(ready.self.name.matches("phone_[0-9a-f]{12}"));
        assertTrue(ready.pc.pair.belongsTo(ready.self));
        assertNull(ready.last);
        assertFalse(ready.needsCheck);
        int writes = device.writes;
        assertThrows(IOException.class, store::create);
        try (PairOffer file = offer(ready)) {
            assertThrows(
                    IOException.class,
                    () -> store.pair(ready, file, "mini", HOME, 8769, "00000000"));
        }
        assertEquals(writes, device.writes);
        PhoneStore.Profile loaded = new PhoneStore(device, device).open();
        assertArrayEquals(ready.self.publicPem(), loaded.self.publicPem());
        assertEquals(ready.self.name, loaded.self.name);
        assertEquals("desk", loaded.pc.name);
        assertEquals(8769, loaded.pc.port);
        assertEquals(HOME.toString(), loaded.pc.lan.toString());
        assertArrayEquals(new byte[32], loaded.pc.pair.peer());
        assertTrue(loaded.pc.pair.belongsTo(loaded.self));
    }

    @Test
    public void onlyOneExactLocalFileAndOneExplicitConfirmation() throws Exception {
        PhoneStore.Profile phone = start(store);
        byte[] contents = input(phone);
        for (int size : new int[] {0, contents.length - 1, contents.length + 1, 8192}) {
            ByteArrayInputStream stream = new ByteArrayInputStream(Arrays.copyOf(contents, size));
            assertThrows(IOException.class, () -> PairOffer.read(phone.self, stream));
            assertTrue(size - stream.available() <= LanPair.FILE_BYTES + 1);
        }
        byte[] unknown = contents.clone();
        unknown[unknown.length - 33] ^= 1;
        assertThrows(
                IOException.class,
                () -> PairOffer.read(phone.self, new ByteArrayInputStream(unknown)));
        try (PairOffer file = offer(phone)) {
            assertEquals(ClientIdentity.display(new byte[32]), file.fingerprint());
            assertThrows(
                    IOException.class, () -> store.pair(phone, file, "desk", HOME, 8769, "0000"));
            assertThrows(
                    IOException.class,
                    () -> store.pair(phone, file, "desk", HOME, 8769, "00000001"));
            assertThrows(
                    IOException.class,
                    () -> store.pair(phone, file, phone.self.name, HOME, 8769, "00000000"));
            assertThrows(
                    IOException.class,
                    () -> store.pair(phone, file, "bad/path", HOME, 8769, "00000000"));
            assertThrows(
                    IOException.class,
                    () -> store.pair(phone, file, "desk", HOME, 1023, "00000000"));
            assertThrows(
                    IOException.class,
                    () -> store.pair(phone, file, "desk", HOME, 65536, "00000000"));
        }
        PairOffer cancelled = offer(phone);
        cancelled.close();
        assertThrows(
                IOException.class,
                () -> store.pair(phone, cancelled, "desk", HOME, 8769, "00000000"));
        assertNull(device.discovery);
        assertNull(store.open().pc);
    }

    @Test
    public void savedObservationHasNoActionsAndTimeCanBeUnknown() throws Exception {
        PhoneStore.Profile pc = linked(store);
        PhoneStore.Profile viewed = store.observe(pc, seen(0), RECEIVED);
        assertEquals(0, viewed.age(RECEIVED));
        assertEquals(9, viewed.age(RECEIVED + 9_999));
        assertEquals(-1, viewed.age(RECEIVED - 1));
        assertEquals(-1, pc.age(RECEIVED));
        assertEquals(ReportData.class, viewed.last.getClass());
        PhoneStore.Profile last = new PhoneStore(device, device).open();
        assertEquals(ReportData.class, last.last.getClass());
        assertEquals(ReportTest.ID, last.last.task);
        assertEquals(Report.State.PREPARED, last.last.state);
        assertEquals(120, last.age(RECEIVED + 120_500));
        assertNull(new ReportSession(last.last.task, () -> 10).last());
        assertFalse(new String(device.file, StandardCharsets.ISO_8859_1).contains(ReportTest.ID));
        assertFalse(new String(device.file, StandardCharsets.ISO_8859_1).contains(pc.self.name));
    }

    @Test
    public void recordBeforeSendingSurvivesProcessDeathUntilThatExactIdIsRead() throws Exception {
        PhoneStore.Profile pc = linked(store);
        Report report = seen(0);
        PhoneStore.Profile before = store.observe(pc, report, RECEIVED);
        PhoneStore.Profile pending = store.mark(before, report).pending;
        assertTrue(pending.needsCheck);
        assertThrows(IOException.class, () -> store.mark(pending, report));
        assertThrows(IOException.class, () -> store.observe(before, seen(2), RECEIVED));
        PhoneStore newProcess = new PhoneStore(device, device);
        PhoneStore.Profile interrupted = newProcess.open();
        assertTrue(interrupted.needsCheck);
        assertTrue(interrupted.mayRead(ReportTest.ID));
        String other = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        assertFalse(interrupted.mayRead(other));
        byte[] request = Report.request(other, Report.Op.SHOW, ReportTest.CHALLENGE, false, null);
        Report different = Report.parse(request, ReportTest.sample(request, 0, 3));
        assertThrows(IOException.class, () -> newProcess.observe(interrupted, different, RECEIVED));
        PhoneStore.Profile actual = newProcess.observe(interrupted, seen(2), RECEIVED + 10_000);
        assertFalse(actual.needsCheck);
        assertTrue(actual.mayRead(other));
        assertThrows(IOException.class, () -> newProcess.observe(actual, seen(0), RECEIVED));
        PhoneStore.Profile loaded = new PhoneStore(device, device).open();
        assertFalse(loaded.needsCheck);
        assertEquals(47, loaded.last.passed);
        assertEquals(1, loaded.last.failed);
        assertEquals(2, loaded.last.skipped);
    }

    @Test
    public void markingChecksTheScreenAndDoesNotSucceedOnAWriteFailure() throws Exception {
        PhoneStore.Profile pc = linked(store);
        Report report = seen(0);
        PhoneStore.Profile before = store.observe(pc, report, RECEIVED);
        assertThrows(IOException.class, () -> store.mark(before, seen(2)));
        device.drop = true;
        assertThrows(IOException.class, () -> store.mark(before, report));
        assertThrows(IOException.class, () -> store.mark(before, report));
        device.drop = false;
        PhoneStore.Profile resumed = store.open();
        device.reject = true;
        assertThrows(IOException.class, () -> store.mark(resumed, report));
        assertFalse(store.open().needsCheck);
    }

    @Test
    public void refreshRotatesIvAndChangedOrMissingMaterialCannotResetAPair() throws Exception {
        PhoneStore.Profile first = linked(store);
        PhoneStore.Profile same = store.observe(first, seen(2), RECEIVED);
        byte[] one = device.read();
        store.observe(same, seen(2), RECEIVED);
        byte[] two = device.read();
        assertEquals(one.length, two.length);
        assertFalse(Arrays.equals(one, two));
        assertTrue(one.length < PhoneStore.MAX_FILE);
        int writes = device.writes;
        for (int pos : new int[] {0, 6, one.length / 2, one.length - 1}) {
            device.file = one.clone();
            device.file[pos] ^= 1;
            assertThrows(IOException.class, () -> new PhoneStore(device, device).open());
        }
        for (int length :
                new int[] {0, 4, 19, one.length - 1, one.length + 1, PhoneStore.MAX_FILE + 1}) {
            device.file = Arrays.copyOf(one, length);
            assertThrows(IOException.class, () -> new PhoneStore(device, device).open());
        }
        device.file = null;
        assertThrows(IOException.class, store::open);
        assertThrows(IOException.class, store::create);
        device.file = two;
        device.discovery = null;
        assertThrows(IOException.class, store::open);
        device.erase();
        assertThrows(IOException.class, store::open);
        assertEquals(writes, device.writes);
        store.forget(store.requestErase(null));
        assertNull(store.open());
    }

    @Test
    public void halfWrittenSetupRequiresExplicitEraseNoImplicitRotation() throws Exception {
        assertNull(store.open());
        device.reject = true;
        assertThrows(IOException.class, store::create);
        assertFalse(device.empty());
        assertThrows(IOException.class, store::open);
        assertThrows(IOException.class, store::create);
        store.forget(store.requestErase(null));
        device.reject = false;
        PhoneStore.Profile empty = start(store);
        byte[] original = device.read();
        device.drop = true;
        try (PairOffer file = offer(empty)) {
            assertThrows(
                    IOException.class,
                    () -> store.pair(empty, file, "mini", HOME, 8769, "00000000"));
        }
        assertArrayEquals(original, device.file);
        assertNotNull(device.discovery);
        assertThrows(IOException.class, store::open);
        store.forget(store.requestErase(null));
        assertTrue(device.empty());
    }

    @Test
    public void changingLanPreservesUncertaintyAndRevokesTheOldScreen() throws Exception {
        PhoneStore.Profile pc = linked(store);
        Report report = seen(0);
        PhoneStore.Profile marked = store.mark(store.observe(pc, report, RECEIVED), report).pending;
        PhoneStore.Profile moved = store.network(marked, Ipv4Lan.parse("10.2.0.0/16"), 4000);
        assertTrue(moved.needsCheck);
        assertEquals(ReportTest.ID, moved.last.task);
        assertArrayEquals(marked.pc.pair.peer(), moved.pc.pair.peer());
        assertThrows(IOException.class, () -> store.observe(marked, seen(2), RECEIVED));
        assertEquals("10.2.0.0/16", new PhoneStore(device, device).open().pc.lan.toString());
        assertThrows(IOException.class, () -> store.network(moved, HOME, 80));
        store.forget(store.requestErase(moved));
        assertNull(device.file);
        assertTrue(device.empty());
        assertThrows(IOException.class, () -> store.observe(moved, seen(2), RECEIVED));
        PhoneStore.Profile fresh = start(store);
        assertFalse(Arrays.equals(fresh.self.pin(), moved.self.pin()));
        assertNull(fresh.pc);
        assertThrows(IOException.class, () -> store.network(moved, HOME, 8769));
    }
}
