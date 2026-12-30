package io.github.lujker.acpgw.lan;

import static org.junit.Assert.*;

import android.content.ClipData;
import android.content.ContentProvider;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;

import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;
import org.robolectric.shadows.ShadowContentResolver;

import java.io.File;
import java.io.FileNotFoundException;
import java.io.IOException;
import java.nio.file.Files;
import java.util.Arrays;

@RunWith(RobolectricTestRunner.class)
@Config(sdk = 35)
public final class LocalDocumentTest {
    private static final String AUTHORITY = "test.acp.documents";

    private static Uri target() {
        return Uri.parse("content://" + AUTHORITY + "/document/pair");
    }

    private static final int READ = Intent.FLAG_GRANT_READ_URI_PERMISSION,
            WRITE = Intent.FLAG_GRANT_WRITE_URI_PERMISSION;

    static final class FilesForTest extends ContentProvider {
        File local;
        int handles;
        String lastMode;

        @Override
        public boolean onCreate() {
            return true;
        }

        @Override
        public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
            assertEquals(target(), uri);
            handles++;
            lastMode = mode;
            return ParcelFileDescriptor.open(local, ParcelFileDescriptor.parseMode(mode));
        }

        @Override
        public Cursor query(Uri uri, String[] fields, String filter, String[] args, String sort) {
            throw new AssertionError();
        }

        @Override
        public String getType(Uri uri) {
            return "application/octet-stream";
        }

        @Override
        public Uri insert(Uri uri, ContentValues values) {
            throw new AssertionError();
        }

        @Override
        public int update(Uri uri, ContentValues values, String selection, String[] args) {
            throw new AssertionError();
        }

        @Override
        public int delete(Uri uri, String selection, String[] args) {
            throw new AssertionError();
        }
    }

    private final FilesForTest provider = new FilesForTest();
    private final PhoneStoreTest.Memory disk = new PhoneStoreTest.Memory();
    private final PhoneStore store = new PhoneStore(disk, disk);
    private PhoneStore.Profile phone;
    private ContentResolver resolver;

    @Before
    public void setup() throws Exception {
        Context context = RuntimeEnvironment.getApplication();
        resolver = context.getContentResolver();
        provider.local = File.createTempFile("test-profile-", ".data", context.getCacheDir());
        android.content.pm.ProviderInfo info = new android.content.pm.ProviderInfo();
        info.authority = AUTHORITY;
        provider.attachInfo(context, info);
        ShadowContentResolver.registerProviderInternal(AUTHORITY, provider);
        phone = PhoneStoreTest.start(store);
    }

    private Intent answer(int grants) {
        return new Intent().setData(target()).setFlags(grants);
    }

    @Test
    public void intentAsksForOneLocalDocumentWithoutSharingAnything() throws Exception {
        LocalDocument key = LocalDocument.importKey(phone);
        LocalDocument pem = LocalDocument.export(phone);
        assertEquals(Intent.ACTION_OPEN_DOCUMENT, key.picker().getAction());
        assertEquals(Intent.ACTION_CREATE_DOCUMENT, pem.picker().getAction());
        assertEquals(phone.self.name + ".pem", pem.picker().getStringExtra(Intent.EXTRA_TITLE));
        for (Intent choice : new Intent[] {key.picker(), pem.picker()}) {
            assertTrue(choice.hasCategory(Intent.CATEGORY_OPENABLE));
            assertTrue(choice.getBooleanExtra(Intent.EXTRA_LOCAL_ONLY, false));
            assertFalse(choice.getBooleanExtra(Intent.EXTRA_ALLOW_MULTIPLE, false));
            assertEquals(0, choice.getFlags() & Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
            assertNull(choice.getData());
            assertNull(choice.getClipData());
            assertFalse(choice.hasExtra(Intent.EXTRA_STREAM));
        }
        assertEquals(0, provider.handles);
    }

    @Test
    public void onlyThePublicCertificateGoesToAnEmptyNewFile() throws Exception {
        LocalDocument pem = LocalDocument.export(phone);
        pem.selected(answer(READ | WRITE));
        assertNull(pem.transfer(store.open(), resolver));
        assertArrayEquals(phone.self.publicPem(), Files.readAllBytes(provider.local.toPath()));
        assertEquals("rw", provider.lastMode);
        assertThrows(IOException.class, () -> pem.transfer(phone, resolver));
        assertThrows(IOException.class, () -> pem.selected(answer(READ | WRITE)));
        LocalDocument stale = LocalDocument.export(phone);
        stale.selected(answer(READ | WRITE));
        assertThrows(IOException.class, () -> stale.transfer(phone, resolver));
        assertArrayEquals(phone.self.publicPem(), Files.readAllBytes(provider.local.toPath()));
        assertTrue(resolver.getPersistedUriPermissions().isEmpty());
    }

    @Test
    public void importNeedsConfirmationEvenAfterSuccessfulRead() throws Exception {
        byte[] file = PhoneStoreTest.input(phone);
        Files.write(provider.local.toPath(), file);
        LocalDocument key = LocalDocument.importKey(phone);
        key.selected(answer(READ));
        PhoneStore.Profile current = store.open();
        try (PairOffer offer = key.transfer(current, resolver)) {
            assertNotNull(offer);
            assertNull(current.pc);
            assertNull(disk.discovery);
            assertEquals("r", provider.lastMode);
            assertArrayEquals(file, Files.readAllBytes(provider.local.toPath()));
            PhoneStore.Profile linked =
                    store.pair(current, offer, "desk", PhoneStoreTest.HOME, 8769, "00000000");
            assertThrows(IOException.class, () -> LocalDocument.importKey(linked));
            assertThrows(IOException.class, () -> LocalDocument.export(linked));
        }
        assertTrue(resolver.getPersistedUriPermissions().isEmpty());
    }

    @Test
    public void missingGrantsRemotePathsOrMultipleItemsNeverReachProvider() throws Exception {
        Intent many = answer(READ);
        ClipData items = ClipData.newRawUri("one", target());
        items.addItem(new ClipData.Item(target()));
        many.setClipData(items);
        for (Intent result :
                new Intent[] {
                    null,
                    new Intent(),
                    answer(0),
                    answer(WRITE),
                    many,
                    answer(READ).setData(Uri.parse("file:///data/local")),
                    answer(READ).setData(Uri.parse("https://example.invalid/a")),
                    answer(READ).setData(Uri.parse("content:///missing-provider"))
                }) {
            assertThrows(IOException.class, () -> LocalDocument.importKey(phone).selected(result));
        }
        assertThrows(IOException.class, () -> LocalDocument.export(phone).selected(answer(READ)));
        assertEquals(0, provider.handles);
    }

    @Test
    public void aCancelledResultCannotBeReplacedAfterward() throws Exception {
        LocalDocument key = LocalDocument.importKey(phone);
        assertThrows(IOException.class, () -> key.selected(null));
        assertThrows(IOException.class, () -> key.selected(answer(READ)));
        assertThrows(IOException.class, () -> key.transfer(phone, resolver));
        assertEquals(0, provider.handles);
    }

    @Test
    public void stoppedPickerOrChangedPhoneCannotFinishALateResult() throws Exception {
        LocalDocument stopped = LocalDocument.export(phone);
        stopped.selected(answer(READ | WRITE));
        stopped.close();
        assertThrows(IOException.class, () -> stopped.transfer(phone, resolver));
        LocalDocument old = LocalDocument.importKey(phone);
        old.selected(answer(READ));
        store.forget(store.requestErase(phone));
        PhoneStore.Profile next = PhoneStoreTest.start(store);
        assertThrows(IOException.class, () -> old.transfer(next, resolver));
        assertEquals(0, provider.handles);
    }

    @Test
    public void onlyExactLengthRegularInputCanReachConfirmation() throws Exception {
        for (int size : new int[] {0, LanPair.FILE_BYTES - 1, LanPair.FILE_BYTES + 1, 100_000}) {
            byte[] data = Arrays.copyOf(PhoneStoreTest.input(phone), size);
            Files.write(provider.local.toPath(), data);
            LocalDocument key = LocalDocument.importKey(phone);
            key.selected(answer(READ));
            assertThrows(IOException.class, () -> key.transfer(phone, resolver));
        }
        assertNull(disk.discovery);
        assertNull(store.open().pc);
    }
}
