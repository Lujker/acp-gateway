package io.github.lujker.acpgw.lan;

import static org.junit.Assert.*;

import android.content.Context;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.security.keystore.KeyProtection;

import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.security.Security;
import java.security.spec.ECGenParameterSpec;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

@RunWith(RobolectricTestRunner.class)
@Config(sdk = 35)
public final class AndroidStoreTest {
    private static File folder() {
        Context context = RuntimeEnvironment.getApplication();
        File dir = context.getNoBackupFilesDir();
        assertNotNull(dir);
        assertNotEquals(context.getFilesDir(), dir);
        return dir;
    }

    @Test
    public void directoryCommitFollowsBothAtomicReplacementAndRemoval() throws Exception {
        File dir = folder();
        List<Integer> events = new ArrayList<>();
        AndroidFiles journal =
                new AndroidFiles(
                        dir,
                        parent -> {
                            assertEquals(dir.toPath(), parent);
                            assertFalse(Files.exists(parent.resolve(AndroidFiles.NEXT)));
                            java.nio.file.Path record = parent.resolve(AndroidFiles.NAME);
                            events.add(
                                    Files.exists(record)
                                            ? (int) Files.readAllBytes(record)[0]
                                            : -1);
                        });
        journal.write(new byte[] {1});
        journal.write(new byte[] {2});
        assertThrows(IOException.class, () -> journal.write(new byte[0]));
        journal.delete();
        assertEquals(Arrays.asList(1, 2, -1), events);
    }

    @Test
    public void failedDirectoryCommitAfterEraseIsReportedAndInvalidatesTheScreen()
            throws Exception {
        AtomicBoolean reject = new AtomicBoolean();
        AndroidFiles journal =
                new AndroidFiles(
                        folder(),
                        parent -> {
                            if (reject.getAndSet(false))
                                throw new IOException("Cannot flush directory");
                        });
        PhoneStoreTest.Memory disk = new PhoneStoreTest.Memory();
        PhoneStore store = new PhoneStore(disk, journal);
        PhoneStore.Profile phone = PhoneStoreTest.linked(store);
        PhoneStore.Erase choice = store.requestErase(phone);
        reject.set(true);
        assertThrows(IOException.class, () -> store.forget(choice));
        assertThrows(IOException.class, () -> store.check(phone));
        assertThrows(IOException.class, () -> store.forget(choice));
        assertTrue(disk.empty());
        assertNull(store.open());
    }

    @Test
    public void failedDirectoryCommitPreventsSendingAndRetainsIdForInspection() throws Exception {
        directoryFault(false);
    }

    @Test
    public void failedDirectoryCommitAfterReplyDoesNotPromoteOrReplayTheAction() throws Exception {
        directoryFault(true);
    }

    private void directoryFault(boolean afterReply) throws Exception {
        AtomicBoolean reject = new AtomicBoolean();
        PhoneStoreTest.Memory disk = new PhoneStoreTest.Memory();
        AndroidFiles journal =
                new AndroidFiles(
                        folder(),
                        parent -> {
                            if (reject.getAndSet(false))
                                throw new IOException("Cannot flush directory");
                            // Mirror only successfully committed bytes for the channel's pre-send
                            // check.
                            disk.file = Files.readAllBytes(parent.resolve(AndroidFiles.NAME));
                        });
        PhoneStore store = new PhoneStore(disk, journal);
        PhoneStore.Profile phone = PhoneStoreTest.linked(store);
        ReportControllerTest.Script pc = new ReportControllerTest.Script(disk);
        ReportControllerTest.Path path = new ReportControllerTest.Path();
        Report viewed;
        try (ReportController app =
                new ReportController(store, phone, () -> 100L, () -> PhoneStoreTest.RECEIVED, pc)) {
            app.read(ReportTest.ID, path).execute();
            viewed = app.live();
            if (afterReply) {
                pc.state = 2;
                pc.flags = 1;
                pc.afterReply = () -> reject.set(true);
            } else {
                reject.set(true);
                pc.beforeWrite = () -> fail("action reached channel before sync");
            }
            ReportController.Job job = app.action(Report.Op.RUN, viewed, path);
            assertThrows(IOException.class, job::execute);
            assertTrue(app.reopenRequired());
            assertNull(app.live());
            assertThrows(IOException.class, job::execute);
            assertThrows(IOException.class, () -> app.action(Report.Op.RUN, viewed, path));
        }
        assertEquals(pc.opened, pc.closed);
        assertFalse(reject.get());
        // After a failed sync the next process could see either the rename or its predecessor.
        PhoneStore current = new PhoneStore(disk, journal);
        PhoneStore previous = new PhoneStore(disk, disk);
        for (PhoneStore vault : new PhoneStore[] {current, previous}) {
            PhoneStore.Profile recovered = vault.open();
            assertEquals(ReportTest.ID, recovered.last.task);
            assertEquals(vault == current ? !afterReply : afterReply, recovered.needsCheck);
            try (ReportController app =
                    new ReportController(
                            vault, recovered, () -> 101L, () -> PhoneStoreTest.RECEIVED, pc)) {
                assertNull(app.live());
                assertThrows(IOException.class, () -> app.action(Report.Op.RUN, viewed, path));
            }
        }
        assertEquals(
                afterReply
                        ? Arrays.asList(Report.Op.SHOW, Report.Op.RUN)
                        : Arrays.asList(Report.Op.SHOW),
                pc.sent);
    }

    @Test
    public void actualAtomicRecordReopensWithNoOperationAndUnknownOutcome() throws Exception {
        File dir = folder();
        PhoneStoreTest.Memory simulatedKeys = new PhoneStoreTest.Memory();
        PhoneStore vault = new PhoneStore(simulatedKeys, DesktopRecovery.files(dir.toPath()));
        PhoneStore.Profile paired = PhoneStoreTest.linked(vault);
        Report report = PhoneStoreTest.seen(0);
        PhoneStore.Profile seen = vault.observe(paired, report, PhoneStoreTest.RECEIVED);
        vault.mark(seen, report);
        PhoneStore other = new PhoneStore(simulatedKeys, DesktopRecovery.files(dir.toPath()));
        PhoneStore.Profile read = other.open();
        assertTrue(read.needsCheck);
        assertEquals(ReportTest.ID, read.last.task);
        assertEquals(ReportData.class, read.last.getClass());
        assertEquals(5, read.age(PhoneStoreTest.RECEIVED + 5_910));
        other.forget(other.requestErase(read));
        assertNull(DesktopRecovery.files(dir.toPath()).read());
        assertTrue(simulatedKeys.empty());
    }

    @Test
    public void priorBytesSurviveFailedWriteAndOversizedDataIsNeverRead() throws Exception {
        File dir = folder();
        AndroidFiles journal = DesktopRecovery.files(dir.toPath());
        assertNull(journal.read());
        byte[] first = new byte[137];
        Arrays.fill(first, (byte) 47);
        journal.write(first);
        assertArrayEquals(first, journal.read());
        // A partial, uncommitted file must never replace a complete record.
        File staged = new File(dir, AndroidFiles.NEXT);
        Files.write(staged.toPath(), new byte[178]);
        assertArrayEquals(first, journal.read());
        assertThrows(IOException.class, () -> journal.write(new byte[PhoneStore.MAX_FILE + 1]));
        assertThrows(IOException.class, () -> journal.write(new byte[0]));
        assertArrayEquals(first, journal.read());
        journal.write(new byte[442]);
        assertFalse(staged.exists());
        assertEquals(442, journal.read().length);
        try (FileOutputStream direct = new FileOutputStream(new File(dir, AndroidFiles.NAME))) {
            direct.write(new byte[PhoneStore.MAX_FILE + 1]);
        }
        assertThrows(IOException.class, journal::read);
        journal.delete();
        assertNull(journal.read());
        Files.write(staged.toPath(), first);
        assertThrows(IOException.class, journal::read);
        journal.delete();
        assertFalse(staged.exists());
    }

    @Test
    public void platformPoliciesArePurposeSpecificAndNeverExportAnAppKey() throws Exception {
        KeyGenParameterSpec signing = AndroidKeys.signingSpec();
        assertEquals(KeyProperties.PURPOSE_SIGN, signing.getPurposes());
        assertEquals(
                "secp256r1", ((ECGenParameterSpec) signing.getAlgorithmParameterSpec()).getName());
        assertEquals(2, signing.getDigests().length);
        assertTrue(Arrays.asList(signing.getDigests()).contains(KeyProperties.DIGEST_SHA256));
        assertTrue(Arrays.asList(signing.getDigests()).contains(KeyProperties.DIGEST_NONE));
        KeyGenParameterSpec storage = AndroidKeys.storageSpec();
        assertNotEquals(signing.getKeystoreAlias(), storage.getKeystoreAlias());
        assertEquals(
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT,
                storage.getPurposes());
        assertEquals(256, storage.getKeySize());
        assertTrue(storage.isRandomizedEncryptionRequired());
        assertArrayEquals(new String[] {KeyProperties.BLOCK_MODE_GCM}, storage.getBlockModes());
        assertArrayEquals(
                new String[] {KeyProperties.ENCRYPTION_PADDING_NONE},
                storage.getEncryptionPaddings());
        KeyProtection hmac = AndroidKeys.discoverySpec();
        assertEquals(KeyProperties.PURPOSE_SIGN, hmac.getPurposes());
        assertArrayEquals(new String[] {KeyProperties.DIGEST_SHA256}, hmac.getDigests());
    }

    @Test
    public void profileDoesNotTravelWithDeviceRestore() throws Exception {
        android.app.Application context = RuntimeEnvironment.getApplication();
        assertEquals(
                0,
                context.getApplicationInfo().flags
                        & android.content.pm.ApplicationInfo.FLAG_ALLOW_BACKUP);
        java.util.Set<String> sections = new java.util.HashSet<>();
        try (android.content.res.XmlResourceParser parser =
                context.getResources().getXml(R.xml.backup_rules)) {
            String section = null;
            while (parser.next() != org.xmlpull.v1.XmlPullParser.END_DOCUMENT) {
                if (parser.getEventType() != org.xmlpull.v1.XmlPullParser.START_TAG) continue;
                if (parser.getDepth() == 2) section = parser.getName();
                if (parser.getDepth() != 3) continue;
                assertEquals("exclude", parser.getName());
                assertEquals(".", parser.getAttributeValue(null, "path"));
                sections.add(section + "/" + parser.getAttributeValue(null, "domain"));
            }
        }
        for (String scope : new String[] {"device-transfer", "cloud-backup"}) {
            for (String domain :
                    new String[] {"root", "file", "database", "sharedpref", "external"}) {
                assertTrue(sections.contains(scope + "/" + domain));
            }
        }
    }

    @Test
    public void missingDeviceProviderIsNeverReplacedWithAnExportableKey() throws Exception {
        assertNull(Security.getProvider("AndroidKeyStore"));
        PhoneStore vault =
                new PhoneStore(new AndroidKeys(), DesktopRecovery.files(folder().toPath()));
        assertThrows(IOException.class, vault::open);
        assertThrows(IOException.class, vault::create);
        assertNull(DesktopRecovery.files(folder().toPath()).read());
    }
}
