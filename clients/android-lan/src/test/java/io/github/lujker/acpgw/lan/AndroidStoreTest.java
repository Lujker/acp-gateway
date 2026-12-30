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
import java.util.Arrays;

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
    public void actualAtomicRecordReopensWithNoOperationAndUnknownOutcome() throws Exception {
        File dir = folder();
        PhoneStoreTest.Memory simulatedKeys = new PhoneStoreTest.Memory();
        PhoneStore vault = new PhoneStore(simulatedKeys, new AndroidFiles(dir));
        PhoneStore.Profile paired = PhoneStoreTest.linked(vault);
        Report report = PhoneStoreTest.seen(0);
        PhoneStore.Profile seen = vault.observe(paired, report, PhoneStoreTest.RECEIVED);
        vault.mark(seen, report);
        PhoneStore other = new PhoneStore(simulatedKeys, new AndroidFiles(dir));
        PhoneStore.Profile read = other.open();
        assertTrue(read.needsCheck);
        assertEquals(ReportTest.ID, read.last.task);
        assertEquals(ReportData.class, read.last.getClass());
        assertEquals(5, read.age(PhoneStoreTest.RECEIVED + 5_910));
        other.forget(other.requestErase(read));
        assertNull(new AndroidFiles(dir).read());
        assertTrue(simulatedKeys.empty());
    }

    @Test
    public void priorBytesSurviveFailedWriteAndOversizedDataIsNeverRead() throws Exception {
        File dir = folder();
        AndroidFiles journal = new AndroidFiles(dir);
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
        PhoneStore vault = new PhoneStore(new AndroidKeys(), new AndroidFiles(folder()));
        assertThrows(IOException.class, vault::open);
        assertThrows(IOException.class, vault::create);
        assertNull(new AndroidFiles(folder()).read());
    }
}
