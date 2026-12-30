package io.github.lujker.acpgw.lan;

import static android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION;
import static android.content.Intent.FLAG_GRANT_WRITE_URI_PERMISSION;

import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.ProviderInfo;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.Looper;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.annotation.Config;
import org.robolectric.shadows.ShadowActivity.IntentForResult;
import org.robolectric.shadows.ShadowAlertDialog;
import org.robolectric.shadows.ShadowConnectivityManager;
import org.robolectric.shadows.ShadowContentResolver;
import org.robolectric.shadows.ShadowNetwork;

import java.io.File;
import java.nio.file.Files;
import java.util.ArrayDeque;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

@RunWith(RobolectricTestRunner.class)
@Config(
        application = MainActivityTest.Host.class,
        sdk = 35,
        qualifiers = "ru-rRU-w390dp-h844dp-mdpi")
public final class MainActivityTest {
    public static class Host extends GatewayApplication {
        final PhoneStoreTest.Memory disk = new PhoneStoreTest.Memory();
        final PhoneStore storage = new PhoneStore(disk, disk);
        final ReportControllerTest.Script pc = new ReportControllerTest.Script(disk);
        final AtomicLong elapsed = new AtomicLong(100);
        final AtomicLong wall = new AtomicLong(PhoneStoreTest.RECEIVED);
        final ArrayDeque<Runnable> jobs = new ArrayDeque<>();
        boolean refuse;

        @Override
        PhoneStore store() {
            return storage;
        }

        @Override
        void execute(Runnable job) {
            if (refuse) throw new RejectedExecutionException();
            jobs.addLast(job);
        }

        @Override
        ReportController controller(PhoneStore.Profile profile) {
            return new ReportController(storage, profile, elapsed::get, wall::get, pc);
        }
    }

    private Host app;
    private ActivityController<MainActivity> lifecycle;
    private MainActivity screen;
    private ShadowConnectivityManager host;
    private Network wifi;
    private final LocalDocumentTest.FilesForTest provider = new LocalDocumentTest.FilesForTest();

    @Before
    public void setup() throws Exception {
        app = (Host) RuntimeEnvironment.getApplication();
        host = shadowOf(app.getSystemService(ConnectivityManager.class));
        host.setActiveNetworkInfo(null);
        provider.local = File.createTempFile("ui-", ".dat", app.getCacheDir());
        ProviderInfo info = new ProviderInfo();
        info.authority = "test.acp.documents";
        provider.attachInfo(app, info);
        ShadowContentResolver.registerProviderInternal(info.authority, provider);
    }

    private void start() {
        Intent intent =
                new Intent(
                                Intent.ACTION_VIEW,
                                Uri.parse("content://test.acp.documents/document/pair"))
                        .putExtra("operation", "run")
                        .putExtra("task", ReportTest.ID);
        lifecycle = Robolectric.buildActivity(MainActivity.class, intent).setup();
        screen = lifecycle.get();
        assertTrue(
                (screen.getWindow().getAttributes().flags & WindowManager.LayoutParams.FLAG_SECURE)
                        != 0);
        drain();
    }

    private void drain() {
        for (int i = 0; i < 8; i++) {
            shadowOf(Looper.getMainLooper()).idle();
            if (app.jobs.isEmpty()) return;
            app.jobs.removeFirst().run();
        }
        fail("The activity queued more work by itself");
    }

    private void pauseAndResume() {
        lifecycle.pause();
        assertTrue(host.getNetworkCallbacks().isEmpty());
        lifecycle.resume();
        drain();
    }

    @After
    public void close() {
        if (lifecycle != null) lifecycle.pause().stop().destroy();
        drain();
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertEquals(app.pc.opened, app.pc.closed);
    }

    private void connect() throws Exception {
        assertEquals(2, host.getNetworkCallbacks().size());
        wifi = ShadowNetwork.newInstance(70);
        NetworkCapabilities caps = WifiLinksTest.wifi();
        LinkProperties ip = WifiLinksTest.ip("192.168.10.8/24");
        host.setNetworkCapabilities(wifi, caps);
        host.setLinkProperties(wifi, ip);
        // API 29's shadow may post its own onAvailable when capabilities are set. Drain it
        // before replaying a complete, ordered callback sequence including blocked status.
        shadowOf(Looper.getMainLooper()).idle();
        for (ConnectivityManager.NetworkCallback cb : new HashSet<>(host.getNetworkCallbacks())) {
            cb.onAvailable(wifi);
            cb.onCapabilitiesChanged(wifi, caps);
            cb.onLinkPropertiesChanged(wifi, ip);
            cb.onBlockedStatusChanged(wifi, false);
        }
        shadowOf(Looper.getMainLooper()).idle();
    }

    private void lose() {
        for (ConnectivityManager.NetworkCallback cb : new HashSet<>(host.getNetworkCallbacks()))
            cb.onLost(wifi);
        shadowOf(Looper.getMainLooper()).idle();
    }

    private View find(int id) {
        return screen.findViewById(id);
    }

    private String label(int id) {
        return ((TextView) find(id)).getText().toString();
    }

    private void fill(int id, String value) {
        ((TextView) find(id)).setText(value);
    }

    private boolean visible(int id) {
        return find(id) != null && find(id).isShown();
    }

    private void tap(int id) {
        assertTrue(screen.getResources().getResourceEntryName(id), visible(id));
        assertTrue(find(id).isEnabled());
        if (find(id) instanceof android.widget.CheckBox) {
            android.widget.CheckBox check = (android.widget.CheckBox) find(id);
            boolean initial = check.isChecked();
            check.performClick();
            assertNotEquals(initial, check.isChecked());
        } else assertTrue(find(id).performClick());
        shadowOf(Looper.getMainLooper()).idle();
    }

    private AlertDialog popup() {
        AlertDialog dialog = ShadowAlertDialog.getLatestAlertDialog();
        assertNotNull(dialog);
        assertTrue(dialog.isShowing());
        assertTrue(
                (dialog.getWindow().getAttributes().flags & WindowManager.LayoutParams.FLAG_SECURE)
                        != 0);
        return dialog;
    }

    private View yes(AlertDialog dialog) {
        return dialog.getButton(DialogInterface.BUTTON_POSITIVE);
    }

    private void accept() {
        View button = yes(popup());
        assertTrue(button.getFilterTouchesWhenObscured());
        button.performClick();
        shadowOf(Looper.getMainLooper()).idle();
    }

    private void reply(int code, int result, Intent data) {
        lifecycle.pause();
        screen.onActivityResult(code, result, data);
        lifecycle.resume();
        drain();
    }

    private Intent document(int permissions) {
        return new Intent()
                .setData(Uri.parse("content://test.acp.documents/document/pair"))
                .setFlags(permissions);
    }

    private IntentForResult pick(int id) {
        tap(id);
        IntentForResult pending = shadowOf(screen).getNextStartedActivityForResult();
        assertNotNull(pending);
        assertTrue(pending.intent.getBooleanExtra(Intent.EXTRA_LOCAL_ONLY, false));
        return pending;
    }

    private PhoneStore.Profile phone() throws Exception {
        return new PhoneStore(app.disk, app.disk).open();
    }

    private void scan() throws Exception {
        Files.write(provider.local.toPath(), PhoneStoreTest.input(phone()));
        IntentForResult in = pick(R.id.pair_file);
        assertEquals(Intent.ACTION_OPEN_DOCUMENT, in.intent.getAction());
        reply(in.requestCode, Activity.RESULT_OK, document(FLAG_GRANT_READ_URI_PERMISSION));
        assertTrue(visible(R.id.pin_matches));
    }

    private void paired() throws Exception {
        PhoneStoreTest.linked(app.storage);
        start();
        assertTrue(visible(R.id.task_id));
        assertFalse(find(R.id.open).isEnabled());
        assertTrue(app.pc.sent.isEmpty());
        connect();
        assertEquals(screen.getString(R.string.wifi_ready), label(R.id.connection));
        assertTrue(find(R.id.open).isEnabled());
    }

    private void read() throws Exception {
        paired();
        fill(R.id.task_id, ReportTest.ID);
        tap(R.id.open);
        assertTrue(visible(R.id.stop_wait));
        assertFalse(find(R.id.open).isEnabled());
        drain();
        assertEquals(ReportTest.ID, label(R.id.result_id));
        sent(Report.Op.SHOW);
    }

    private void sent(Report.Op... ops) {
        assertEquals(Arrays.asList(ops), app.pc.sent);
    }

    @Test
    public void savedResultCannotLookLikeANewReplyAfterLossOrBeforeRefreshCompletes()
            throws Exception {
        app.pc.state = 2;
        app.pc.flags = 1;
        read();
        String received = screen.getString(R.string.state_succeeded);
        assertEquals(received, label(R.id.result_title));
        lose();
        String previous = label(R.id.result_title);
        assertNotEquals(received, previous);
        assertEquals(screen.getString(R.string.state_previous), previous);
        assertEquals(screen.getString(R.string.cached), label(R.id.freshness));
        assertEquals("47", label(R.id.count_passed));
        connect();
        assertEquals(previous, label(R.id.result_title));
        sent(Report.Op.SHOW);
        app.pc.lose = true;
        tap(R.id.refresh);
        assertEquals(previous, label(R.id.result_title));
        drain();
        assertEquals(previous, label(R.id.result_title));
        assertFalse(visible(R.id.op_run));
        assertEquals(ReportTest.ID, label(R.id.result_id));
        app.pc.lose = false;
        tap(R.id.refresh);
        assertEquals(previous, label(R.id.result_title));
        drain();
        assertEquals(received, label(R.id.result_title));
        assertEquals(screen.getString(R.string.fresh), label(R.id.freshness));
        pauseAndResume();
        assertEquals(previous, label(R.id.result_title));
        assertEquals("47", label(R.id.count_passed));
        assertFalse(visible(R.id.read_times));
        sent(Report.Op.SHOW, Report.Op.SHOW, Report.Op.SHOW);
    }

    @Test
    public void timesOnlyDescribeAnExplicitReadAndNeverSendAnother() throws Exception {
        app.pc.timing = ReportChannel.Timing.of(1, 0, 7, 42, 101, 183);
        read();
        assertTrue(visible(R.id.read_times));
        assertFalse(visible(R.id.timing_steps));
        tap(R.id.read_times);
        assertTrue(visible(R.id.timing_steps));
        assertEquals(screen.getString(R.string.timing_ms, 0), label(R.id.timing_contact));
        assertEquals(screen.getString(R.string.timing_ms, 7), label(R.id.timing_secure));
        assertEquals(screen.getString(R.string.timing_ms, 42), label(R.id.timing_reply));
        assertEquals(screen.getString(R.string.timing_bytes, 101, 183), label(R.id.timing_bytes));
        assertTrue(visible(R.id.op_run));
        tap(R.id.read_times);
        assertFalse(visible(R.id.timing_steps));
        sent(Report.Op.SHOW);
        app.pc.lose = true;
        app.pc.timing = ReportChannel.Timing.of(1, 1, 12, -1, 101, 68);
        tap(R.id.refresh);
        assertFalse(visible(R.id.read_times));
        assertEquals("", label(R.id.timing_bytes));
        drain();
        tap(R.id.read_times);
        assertEquals(screen.getString(R.string.timing_missing), label(R.id.timing_reply));
        assertEquals(screen.getString(R.string.timing_bytes, 101, 68), label(R.id.timing_bytes));
        assertEquals(screen.getString(R.string.cached), label(R.id.freshness));
        assertFalse(visible(R.id.op_run));
        lose();
        assertEquals("", label(R.id.timing_bytes));
        assertFalse(visible(R.id.read_times));
        assertFalse(visible(R.id.timing_steps));
        sent(Report.Op.SHOW, Report.Op.SHOW);
    }

    @Test
    public void failedFirstSearchAndTaskEditsCannotReuseMeasurements() throws Exception {
        app.pc.timing = ReportChannel.Timing.of(2, -1, -1, -1);
        app.pc.lose = true;
        paired();
        fill(R.id.task_id, ReportTest.ID);
        tap(R.id.open);
        drain();
        tap(R.id.read_times);
        assertEquals(screen.getString(R.string.timing_queries, 2), label(R.id.timing_queries));
        assertEquals(screen.getString(R.string.timing_bytes_unknown), label(R.id.timing_bytes));
        for (int id : new int[] {R.id.timing_contact, R.id.timing_secure, R.id.timing_reply})
            assertEquals(screen.getString(R.string.timing_missing), label(id));
        assertEquals(ReportTest.ID, label(R.id.task_id));
        fill(R.id.task_id, ReportTest.ID.substring(1));
        assertFalse(visible(R.id.read_times));
        assertFalse(visible(R.id.timing_steps));
        tap(R.id.open);
        assertFalse(visible(R.id.read_times));
        sent(Report.Op.SHOW);
    }

    @Test
    public void backgroundReturnKeepsTheReportButDropsTimesAndActions() throws Exception {
        app.pc.timing = ReportChannel.Timing.of(2, 205, 217, 380);
        read();
        tap(R.id.read_times);
        pauseAndResume();
        connect();
        assertFalse(visible(R.id.read_times));
        assertFalse(visible(R.id.timing_steps));
        assertFalse(visible(R.id.op_run));
        assertEquals(ReportTest.ID, label(R.id.result_id));
        sent(Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 37)
    public void cannotExpandStagesAfterRevocationEvenBeforeTheNextPermissionTick()
            throws Exception {
        shadowOf(app).grantPermissions(LAN);
        app.pc.timing = ReportChannel.Timing.of(1, 0, 3, 10);
        read();
        shadowOf(app).denyPermissions(LAN);
        tap(R.id.read_times);
        assertFalse(visible(R.id.timing_steps));
        assertFalse(visible(R.id.read_times));
        assertFalse(visible(R.id.op_run));
        assertTrue(visible(R.id.allow_wifi));
        assertFalse(find(R.id.refresh).isEnabled());
        assertTrue(host.getNetworkCallbacks().isEmpty());
        sent(Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 37)
    public void changingPermissionClearsTimesImmediatelyWithoutAnotherRead() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        app.pc.timing = ReportChannel.Timing.of(1, 1, 1, 10);
        read();
        tap(R.id.read_times);
        shadowOf(app).denyPermissions(LAN);
        shadowOf(Looper.getMainLooper()).idleFor(1, TimeUnit.SECONDS);
        assertTrue(visible(R.id.allow_wifi));
        assertFalse(visible(R.id.read_times));
        assertFalse(visible(R.id.timing_steps));
        assertFalse(find(R.id.refresh).isEnabled());
        sent(Report.Op.SHOW);
    }

    @Test
    public void actualWorkerExecutesOneAtATimeOffTheMainThread() throws Exception {
        GatewayApplication real = new GatewayApplication();
        Thread main = Thread.currentThread();
        AtomicReference<Thread> first = new AtomicReference<>(), second = new AtomicReference<>();
        CountDownLatch done = new CountDownLatch(2);
        real.execute(
                () -> {
                    first.set(Thread.currentThread());
                    done.countDown();
                });
        real.execute(
                () -> {
                    second.set(Thread.currentThread());
                    done.countDown();
                });
        assertTrue(done.await(4, TimeUnit.SECONDS));
        assertNotSame(main, first.get());
        assertSame(first.get(), second.get());
    }

    @Test
    public void setupNeedsTwoFilesAndAnIndependentConfirmation() throws Exception {
        start();
        assertTrue(visible(R.id.create));
        assertNull(app.disk.file);
        assertEquals(0, provider.handles);
        assertTrue(host.getNetworkCallbacks().isEmpty());
        tap(R.id.create);
        assertTrue(app.disk.empty());
        drain();
        PhoneStore.Profile self = phone();
        assertEquals(self.self.name, label(R.id.phone_name));
        IntentForResult out = pick(R.id.export_file);
        assertEquals(Intent.ACTION_CREATE_DOCUMENT, out.intent.getAction());
        reply(
                out.requestCode,
                Activity.RESULT_OK,
                document(FLAG_GRANT_READ_URI_PERMISSION | FLAG_GRANT_WRITE_URI_PERMISSION));
        assertArrayEquals(self.self.publicPem(), Files.readAllBytes(provider.local.toPath()));
        assertEquals(screen.getString(R.string.export_done), label(R.id.notice));
        scan();
        fill(R.id.subnet, PhoneStoreTest.HOME.toString());
        fill(R.id.computer, "desk");
        fill(R.id.suffix, "00000000");
        tap(R.id.finish_pair);
        assertEquals(screen.getString(R.string.pair_check_error), label(R.id.notice));
        tap(R.id.pin_matches);
        fill(R.id.suffix, "00000001");
        tap(R.id.finish_pair);
        assertTrue(app.jobs.isEmpty());
        assertNull(phone().pc);
        fill(R.id.suffix, "00000000");
        fill(R.id.computer, "invalid name");
        tap(R.id.finish_pair);
        assertEquals(screen.getString(R.string.bad_name), label(R.id.notice));
        fill(R.id.computer, "desk");
        fill(R.id.port, "999");
        tap(R.id.finish_pair);
        assertEquals(screen.getString(R.string.bad_network), label(R.id.notice));
        fill(R.id.port, "8769");
        fill(R.id.subnet, "192.168.10.1/24");
        tap(R.id.finish_pair);
        assertNull(phone().pc);
        assertTrue(host.getNetworkCallbacks().isEmpty());
        fill(R.id.subnet, PhoneStoreTest.HOME.toString());
        tap(R.id.finish_pair);
        drain();
        assertEquals("desk", phone().pc.name);
        assertEquals(self.self.name, phone().self.name);
        assertTrue(visible(R.id.task_id));
        assertEquals(screen.getString(R.string.pair_done), label(R.id.notice));
        assertEquals(2, host.getNetworkCallbacks().size());
        sent();
    }

    @Test
    public void dismissedPickerUnsolicitedFileAndAbandonedPinNeverEnroll() throws Exception {
        PhoneStoreTest.start(app.storage);
        start();
        IntentForResult cancelled = pick(R.id.pair_file);
        reply(cancelled.requestCode, Activity.RESULT_CANCELED, null);
        reply(cancelled.requestCode, Activity.RESULT_OK, document(FLAG_GRANT_READ_URI_PERMISSION));
        assertEquals(0, provider.handles);
        IntentForResult next = pick(R.id.pair_file);
        reply(next.requestCode, Activity.RESULT_OK, document(0));
        assertEquals(screen.getString(R.string.file_error), label(R.id.notice));
        assertEquals(0, provider.handles);
        scan();
        fill(R.id.suffix, "01234567");
        tap(R.id.pin_matches);
        pauseAndResume();
        assertTrue(visible(R.id.pair_file));
        assertFalse(visible(R.id.suffix));
        assertNull(phone().pc);
        scan();
        assertTrue(label(R.id.suffix).isEmpty());
        assertFalse(((android.widget.CheckBox) find(R.id.pin_matches)).isChecked());
        tap(R.id.navigation);
        assertTrue(visible(R.id.pair_file));
        assertEquals(2, provider.handles);
        sent();
    }

    @Test
    public void localFileSelectionCannotMigrateToAnotherIdentity() throws Exception {
        PhoneStore.Profile before = PhoneStoreTest.start(app.storage);
        start();
        IntentForResult picker = pick(R.id.export_file);
        PhoneStore.Profile current = app.storage.open();
        app.storage.forget(app.storage.requestErase(current));
        PhoneStore.Profile replacement = PhoneStoreTest.start(app.storage);
        reply(
                picker.requestCode,
                Activity.RESULT_OK,
                document(FLAG_GRANT_READ_URI_PERMISSION | FLAG_GRANT_WRITE_URI_PERMISSION));
        assertEquals(0, provider.handles);
        assertNotEquals(before.self.name, replacement.self.name);
        assertEquals(replacement.self.name, label(R.id.phone_name));
        assertEquals(screen.getString(R.string.file_error), label(R.id.notice));
        sent();
    }

    @Test
    public void changedNetworkAndStaleDialogsCannotUsePreviousGrant() throws Exception {
        read();
        View oldButton = find(R.id.op_run);
        tap(R.id.op_run);
        AlertDialog decision = popup();
        assertTrue(shadowOf(decision).getMessage().toString().contains(ReportTest.ID));
        assertTrue(shadowOf(decision).getTitle().toString().contains("desk"));
        lose();
        assertFalse(decision.isShowing());
        assertFalse(visible(R.id.op_run));
        assertFalse(find(R.id.refresh).isEnabled());
        connect();
        assertFalse(visible(R.id.op_run));
        tap(R.id.refresh);
        drain();
        assertTrue(visible(R.id.op_run));
        yes(decision).performClick();
        oldButton.performClick();
        drain();
        sent(Report.Op.SHOW, Report.Op.SHOW);
        assertFalse(decision.isShowing());
        assertTrue(visible(R.id.op_cancel));
        tap(R.id.op_cancel);
        AlertDialog cancel = popup();
        app.elapsed.addAndGet(4000);
        shadowOf(Looper.getMainLooper()).idleFor(1, TimeUnit.SECONDS);
        assertFalse(cancel.isShowing());
        assertFalse(visible(R.id.op_cancel));
        yes(cancel).performClick();
        drain();
        sent(Report.Op.SHOW, Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 37)
    public void lateMoveDoesNotReopenObservationAfterPermissionLoss() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        read();
        tap(R.id.refresh);
        host.setLinkProperties(wifi, WifiLinksTest.ip("192.168.10.82/24"));
        app.jobs
                .removeFirst()
                .run(); // Worker has queued its rejection, UI still shows the old link.
        shadowOf(app).denyPermissions(LAN);
        drain();
        assertTrue(visible(R.id.allow_wifi));
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW);
    }

    @Test
    public void lateMoveDoesNotReopenObservationInBackground() throws Exception {
        read();
        tap(R.id.refresh);
        host.setLinkProperties(wifi, WifiLinksTest.ip("192.168.10.82/24"));
        app.jobs.removeFirst().run();
        lifecycle.pause();
        drain();
        assertTrue(host.getNetworkCallbacks().isEmpty());
        lifecycle.resume();
        drain();
        connect();
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW);
    }

    @Test
    public void unconfirmedFirstNetworkCannotYieldToSecondAfterTheQueuedNotice() throws Exception {
        read();
        LinkProperties moved = WifiLinksTest.ip("192.168.10.44/24");
        host.setLinkProperties(wifi, moved);
        tap(R.id.refresh);
        drain();
        assertFalse(find(R.id.refresh).isEnabled());
        Network other = ShadowNetwork.newInstance(71);
        NetworkCapabilities caps = WifiLinksTest.wifi();
        LinkProperties competing = WifiLinksTest.ip("192.168.10.77/24");
        host.setNetworkCapabilities(other, caps);
        host.setLinkProperties(other, competing);
        for (ConnectivityManager.NetworkCallback cb : new HashSet<>(host.getNetworkCallbacks())) {
            cb.onAvailable(other);
            cb.onCapabilitiesChanged(other, caps);
            cb.onLinkPropertiesChanged(other, competing);
            cb.onBlockedStatusChanged(other, false);
        }
        drain();
        assertFalse(find(R.id.refresh).isEnabled());
        for (ConnectivityManager.NetworkCallback cb : new HashSet<>(host.getNetworkCallbacks())) {
            cb.onLinkPropertiesChanged(wifi, moved);
        }
        drain();
        assertEquals(screen.getString(R.string.wifi_ambiguous), label(R.id.connection));
        assertFalse(find(R.id.refresh).isEnabled());
        for (ConnectivityManager.NetworkCallback cb : new HashSet<>(host.getNetworkCallbacks())) {
            cb.onLost(other);
        }
        drain();
        assertTrue(find(R.id.refresh).isEnabled());
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW);
        tap(R.id.refresh);
        drain();
        sent(Report.Op.SHOW, Report.Op.SHOW);
    }

    @Test
    public void movedBeforeActionWaitsForOriginalObservationWithoutResubmitting() throws Exception {
        read();
        Set<ConnectivityManager.NetworkCallback> original =
                new HashSet<>(host.getNetworkCallbacks());
        tap(R.id.op_run);
        host.setLinkProperties(wifi, WifiLinksTest.ip("192.168.10.44/24"));
        accept();
        drain();
        sent(Report.Op.SHOW);
        assertFalse(phone().needsCheck);
        assertFalse(visible(R.id.op_run));
        assertEquals(screen.getString(R.string.wifi_wait), label(R.id.connection));
        assertFalse(find(R.id.refresh).isEnabled());
        assertEquals(2, host.getNetworkCallbacks().size());
        assertEquals(original, new HashSet<>(host.getNetworkCallbacks()));
        for (ConnectivityManager.NetworkCallback cb : original) {
            cb.onCapabilitiesChanged(wifi, WifiLinksTest.wifi());
            cb.onBlockedStatusChanged(wifi, false);
        }
        drain();
        assertFalse(find(R.id.refresh).isEnabled());
        for (ConnectivityManager.NetworkCallback cb : original) {
            cb.onLinkPropertiesChanged(wifi, WifiLinksTest.ip("192.168.10.44/24"));
        }
        drain();
        assertTrue(find(R.id.refresh).isEnabled());
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW);
        tap(R.id.refresh);
        drain();
        sent(Report.Op.SHOW, Report.Op.SHOW);
        assertTrue(visible(R.id.op_run));
    }

    @Test
    @Config(sdk = 37)
    public void movedAfterWriteKeepsOnlyTheSameIdRecheck() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        read();
        LinkProperties moved = WifiLinksTest.ip("192.168.10.44/24");
        app.pc.afterReply = () -> host.setLinkProperties(wifi, moved);
        app.pc.flags = 1;
        app.pc.state = 2;
        tap(R.id.op_run);
        accept();
        drain();
        sent(Report.Op.SHOW, Report.Op.RUN);
        assertTrue(phone().needsCheck);
        assertEquals(screen.getString(R.string.state_unknown), label(R.id.result_title));
        assertFalse(find(R.id.refresh).isEnabled());
        assertFalse(visible(R.id.choose_other));
        assertFalse(visible(R.id.op_run));
        app.pc.afterReply = null;
        connect();
        sent(Report.Op.SHOW, Report.Op.RUN);
        assertEquals(ReportTest.ID, label(R.id.result_id));
        tap(R.id.refresh);
        drain();
        assertEquals("47", label(R.id.count_passed));
        sent(Report.Op.SHOW, Report.Op.RUN, Report.Op.SHOW);
    }

    @Test
    public void askThenApprovalThenRunGivesTheThreeCounters() throws Exception {
        app.pc.flags = 9;
        read();
        assertFalse(visible(R.id.op_run));
        assertFalse(visible(R.id.op_cancel));
        tap(R.id.op_ask);
        sent(Report.Op.SHOW);
        app.pc.flags = 17;
        accept();
        drain();
        sent(Report.Op.SHOW, Report.Op.ASK);
        assertFalse(visible(R.id.op_ask));
        assertEquals(screen.getString(R.string.ask_wait), label(R.id.hint));
        app.pc.flags = 3;
        tap(R.id.refresh);
        drain();
        assertTrue(visible(R.id.op_run));
        tap(R.id.op_run);
        app.pc.state = 2;
        app.pc.flags = 1;
        View confirm = yes(popup());
        accept();
        confirm.performClick();
        drain();
        sent(Report.Op.SHOW, Report.Op.ASK, Report.Op.SHOW, Report.Op.RUN);
        assertEquals("47", label(R.id.count_passed));
        assertEquals("1", label(R.id.count_failed));
        assertEquals("2", label(R.id.count_skipped));
        assertFalse(visible(R.id.op_run));
        app.wall.addAndGet(121_000);
        pauseAndResume();
        assertEquals(screen.getString(R.string.cached), label(R.id.freshness));
        assertTrue(label(R.id.age).contains("2 мин"));
        assertEquals(screen.getString(R.string.state_previous), label(R.id.result_title));
        assertEquals(ReportTest.ID, label(R.id.result_id));
        assertEquals("47", label(R.id.count_passed));
        assertFalse(find(R.id.refresh).isEnabled());
        sent(Report.Op.SHOW, Report.Op.ASK, Report.Op.SHOW, Report.Op.RUN);
    }

    @Test
    public void cancelOnlyIsSeparateAndRequiresConfirmation() throws Exception {
        app.pc.flags = 5;
        read();
        assertFalse(visible(R.id.op_run));
        assertFalse(visible(R.id.op_ask));
        tap(R.id.op_cancel);
        AlertDialog first = popup();
        first.getButton(DialogInterface.BUTTON_NEGATIVE).performClick();
        yes(first).performClick();
        drain();
        sent(Report.Op.SHOW);
        tap(R.id.op_cancel);
        first.getButton(DialogInterface.BUTTON_NEGATIVE).performClick();
        assertTrue(popup().isShowing());
        app.pc.state = 4;
        app.pc.flags = 1;
        accept();
        drain();
        assertEquals(screen.getString(R.string.state_cancelled), label(R.id.result_title));
        sent(Report.Op.SHOW, Report.Op.CANCEL);
    }

    @Test
    public void uncertainRunSurvivesRecreationAndNetworkChangeWithoutResending() throws Exception {
        read();
        tap(R.id.op_run);
        app.pc.lose = true;
        accept();
        drain();
        assertEquals(screen.getString(R.string.state_unknown), label(R.id.result_title));
        assertTrue(phone().needsCheck);
        assertFalse(visible(R.id.choose_other));
        assertFalse(visible(R.id.op_run));
        lifecycle.pause().stop().destroy();
        start();
        assertFalse(visible(R.id.choose_other));
        tap(R.id.navigation);
        assertTrue(host.getNetworkCallbacks().isEmpty());
        fill(R.id.port, "8770");
        tap(R.id.network_change);
        drain();
        assertTrue(phone().needsCheck);
        assertEquals(8770, phone().pc.port);
        assertEquals(ReportTest.ID, label(R.id.result_id));
        assertFalse(visible(R.id.choose_other));
        connect();
        app.pc.lose = false;
        app.pc.flags = 1;
        app.pc.state = 2;
        tap(R.id.refresh);
        drain();
        assertFalse(phone().needsCheck);
        assertEquals("47", label(R.id.count_passed));
        assertTrue(visible(R.id.choose_other));
        sent(Report.Op.SHOW, Report.Op.RUN, Report.Op.SHOW);
    }

    @Test
    public void invalidIdInterruptedReadAndOldActivityCannotStartWork() throws Exception {
        paired();
        fill(R.id.task_id, ReportTest.ID.substring(1));
        tap(R.id.open);
        assertEquals(screen.getString(R.string.bad_task), label(R.id.notice));
        assertEquals(0, app.pc.opened);
        fill(R.id.task_id, ReportTest.ID);
        tap(R.id.open);
        tap(R.id.stop_wait);
        drain();
        assertEquals(ReportTest.ID, label(R.id.task_id));
        assertEquals(screen.getString(R.string.cancelled_link), label(R.id.notice));
        assertNull(phone().last);
        tap(R.id.open);
        pauseAndResume();
        assertTrue(visible(R.id.task_id));
        assertTrue(label(R.id.task_id).isEmpty());
        sent();
    }

    @Test
    public void activityStopsAfterSendingAndOnlyExplicitReadCanRecover() throws Exception {
        read();
        tap(R.id.op_run);
        accept();
        app.pc.afterReply = () -> lifecycle.pause();
        app.pc.state = 2;
        app.pc.flags = 1;
        drain();
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertTrue(phone().needsCheck);
        app.pc.afterReply = null;
        lifecycle.resume();
        drain();
        assertTrue(visible(R.id.refresh));
        assertFalse(visible(R.id.op_run));
        assertFalse(visible(R.id.choose_other));
        assertEquals(screen.getString(R.string.state_unknown), label(R.id.result_title));
        sent(Report.Op.SHOW, Report.Op.RUN);
        connect();
        tap(R.id.refresh);
        drain();
        assertEquals("47", label(R.id.count_passed));
        sent(Report.Op.SHOW, Report.Op.RUN, Report.Op.SHOW);
    }

    @Test
    public void activityPauseBeforeSendingAlsoInvalidatesTheDialog() throws Exception {
        read();
        tap(R.id.op_run);
        AlertDialog decision = popup();
        pauseAndResume();
        assertFalse(decision.isShowing());
        connect();
        yes(decision).performClick();
        drain();
        assertFalse(visible(R.id.op_run));
        assertFalse(phone().needsCheck);
        sent(Report.Op.SHOW);
        tap(R.id.refresh);
        drain();
        tap(R.id.op_run);
        accept();
        pauseAndResume();
        sent(Report.Op.SHOW, Report.Op.SHOW);
        assertFalse(phone().needsCheck);
    }

    @Test
    public void storageFailureRequiresReloadAndDoesNotInventAResult() throws Exception {
        read();
        app.disk.reject = true;
        tap(R.id.op_run);
        accept();
        drain();
        assertTrue(visible(R.id.reopen));
        assertFalse(visible(R.id.create));
        assertFalse(visible(R.id.op_run));
        app.disk.reject = false;
        tap(R.id.reopen);
        drain();
        assertEquals(ReportTest.ID, label(R.id.result_id));
        assertFalse(visible(R.id.op_run));
        assertFalse(phone().needsCheck);
        sent(Report.Op.SHOW);
    }

    @Test
    public void unreadableProfileRequiresAnExplicitCurrentEraseConfirmation() throws Exception {
        PhoneStoreTest.linked(app.storage);
        app.disk.file[1] ^= 1;
        start();
        assertTrue(visible(R.id.reopen));
        assertFalse(visible(R.id.create));
        assertFalse(app.disk.empty());
        tap(R.id.clear_phone);
        drain();
        AlertDialog abandoned = popup();
        pauseAndResume();
        yes(abandoned).performClick();
        drain();
        assertFalse(app.disk.empty());
        tap(R.id.clear_phone);
        drain();
        accept();
        drain();
        assertTrue(app.disk.empty());
        assertNull(app.disk.file);
        assertTrue(visible(R.id.create));
        sent();
    }

    @Test
    public void executorRejectionNeverSendsOrLeavesABusyPage() throws Exception {
        read();
        app.refuse = true;
        tap(R.id.op_run);
        accept();
        drain();
        assertTrue(visible(R.id.reopen));
        assertFalse(visible(R.id.stop_wait));
        app.refuse = false;
        tap(R.id.reopen);
        drain();
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW);
    }

    @Test
    public void queuedProfileCreationMayNotOutliveItsScreen() throws Exception {
        start();
        tap(R.id.create);
        pauseAndResume();
        assertTrue(app.disk.empty());
        assertNull(app.disk.file);
        assertTrue(visible(R.id.create));
    }

    @Test
    @Config(sdk = 29)
    @SuppressWarnings("deprecation")
    public void backOnAndroidTenDiscardsSettingsAndDropsAllActionRights() throws Exception {
        read();
        tap(R.id.navigation);
        fill(R.id.port, "9999");
        screen.onBackPressed();
        drain();
        assertEquals(8769, phone().pc.port);
        assertTrue(visible(R.id.refresh));
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW);
    }

    @Test
    public void metadataAndActionsUseDifferentRefreshRates() {
        assertEquals(1000, ReportPage.delay(12, 0));
        assertEquals(1000, ReportPage.delay(60, 3));
        assertEquals(60_000, ReportPage.delay(-1, 0));
        assertEquals(60_000, ReportPage.delay(60, 0));
        assertEquals(1000, ReportPage.delay(119, 0));
        int ticks = 0;
        for (long seconds = 0; seconds < 3600; seconds += ReportPage.delay(seconds, 0) / 1000)
            ticks++;
        assertEquals(119, ticks);
    }

    @Test
    public void goingBackFromAnotherIdDoesNotRestoreAccess() throws Exception {
        read();
        tap(R.id.choose_other);
        fill(R.id.task_id, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
        app.pc.lose = true;
        tap(R.id.open);
        drain();
        assertEquals("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", label(R.id.task_id));
        assertEquals(screen.getString(R.string.connect_error), label(R.id.notice));
        assertEquals(ReportTest.ID, phone().last.task);
        tap(R.id.back_report);
        assertEquals(ReportTest.ID, label(R.id.result_id));
        assertEquals(screen.getString(R.string.cached), label(R.id.freshness));
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW, Report.Op.SHOW);
    }

    @Test
    public void resetRequiresASecondDecisionEvenWithAReadableProfile() throws Exception {
        read();
        tap(R.id.navigation);
        tap(R.id.clear_phone);
        drain();
        AlertDialog decision = popup();
        assertTrue(shadowOf(decision).getMessage().toString().contains(phone().self.name));
        decision.getButton(DialogInterface.BUTTON_NEGATIVE).performClick();
        yes(decision).performClick(); // A second queued tap, before the next Looper turn.
        drain();
        assertEquals(ReportTest.ID, phone().last.task);
        tap(R.id.clear_phone);
        drain();
        accept();
        drain();
        assertTrue(visible(R.id.create));
        assertNull(phone());
        sent(Report.Op.SHOW);
    }

    @Test
    public void changingScreensDiscardsALateFileAndItsOffer() throws Exception {
        PhoneStoreTest.start(app.storage);
        start();
        Files.write(provider.local.toPath(), PhoneStoreTest.input(phone()));
        IntentForResult chosen = pick(R.id.pair_file);
        lifecycle.pause();
        screen.onActivityResult(
                chosen.requestCode, Activity.RESULT_OK, document(FLAG_GRANT_READ_URI_PERMISSION));
        lifecycle.resume();
        app.jobs.removeFirst().run();
        shadowOf(Looper.getMainLooper()).idle();
        app.jobs.removeFirst().run();
        assertEquals(1, provider.handles);
        pauseAndResume();
        assertTrue(visible(R.id.pair_file));
        assertFalse(visible(R.id.pc_fingerprint));
        assertNull(phone().pc);
        assertTrue(host.getNetworkCallbacks().isEmpty());
    }

    @Test
    public void closedOfferNeverMatchesAndDoesNotConfirm() throws Exception {
        PhoneStore.Profile self = PhoneStoreTest.start(app.storage);
        PairOffer key = PhoneStoreTest.offer(self);
        assertFalse(key.matches(null));
        assertFalse(key.matches("0000000"));
        assertTrue(key.matches("00000000"));
        key.close();
        assertFalse(key.matches("00000000"));
        assertThrows(java.io.IOException.class, () -> key.confirm(self.self, "00000000"));
    }

    @Test
    public void launchOnlyScreenHasNoIncomingReportOrFileRoute() throws Exception {
        android.content.pm.PackageManager pm = app.getPackageManager();
        android.content.pm.PackageInfo info =
                pm.getPackageInfo(
                        app.getPackageName(), android.content.pm.PackageManager.GET_ACTIVITIES);
        assertEquals(1, info.activities.length);
        assertEquals(MainActivity.class.getName(), info.activities[0].name);
        assertTrue(info.activities[0].exported);
        assertEquals(
                android.content.pm.ActivityInfo.LAUNCH_SINGLE_TASK, info.activities[0].launchMode);
        assertNull(
                new Intent(Intent.ACTION_VIEW, Uri.parse("https://example.invalid"))
                        .setPackage(app.getPackageName())
                        .resolveActivity(pm));
        assertNull(
                new Intent(Intent.ACTION_SEND)
                        .setType("*/*")
                        .setPackage(app.getPackageName())
                        .resolveActivity(pm));
        Intent launch = pm.getLaunchIntentForPackage(app.getPackageName());
        assertNotNull(launch);
        assertEquals(MainActivity.class.getName(), launch.getComponent().getClassName());
    }

    @org.robolectric.annotation.Implements(Activity.class)
    public static final class BackHost extends org.robolectric.shadows.ShadowActivity {
        android.window.OnBackInvokedCallback callback;
        private final android.window.OnBackInvokedDispatcher dispatcher =
                new android.window.OnBackInvokedDispatcher() {
                    @Override
                    public void registerOnBackInvokedCallback(
                            int priority, android.window.OnBackInvokedCallback next) {
                        assertEquals(
                                android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT, priority);
                        assertNull(callback);
                        callback = next;
                    }

                    @Override
                    public void unregisterOnBackInvokedCallback(
                            android.window.OnBackInvokedCallback old) {
                        assertSame(callback, old);
                        callback = null;
                    }
                };

        @org.robolectric.annotation.Implementation(minSdk = 33)
        protected android.window.OnBackInvokedDispatcher getOnBackInvokedDispatcher() {
            return dispatcher;
        }
    }

    @Test
    @Config(sdk = 35, shadows = BackHost.class)
    public void currentBackCallbackLeavesTheSettingsAndUnregistersOnDestroy() throws Exception {
        read();
        tap(R.id.navigation);
        BackHost host = org.robolectric.shadow.api.Shadow.extract(screen);
        assertNotNull(host.callback);
        host.callback.onBackInvoked();
        drain();
        assertTrue(visible(R.id.refresh));
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW);
        lifecycle.pause().stop().destroy();
        lifecycle = null;
        assertNull(host.callback);
    }

    private static final String LAN = "android.permission.ACCESS_LOCAL_NETWORK";

    @Test
    @Config(sdk = 37)
    public void denialDoesNotObserveWifiOrRequestAnythingUntilExplicitConsent() throws Exception {
        PhoneStoreTest.linked(app.storage);
        shadowOf(app).denyPermissions(LAN);
        start();
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertNull(shadowOf(screen).getLastRequestedPermission());
        assertTrue(visible(R.id.task_id));
        assertFalse(find(R.id.open).isEnabled());
        assertTrue(visible(R.id.allow_wifi));
        sent();
    }

    @Test
    @Config(sdk = 37)
    public void requestOnlyOnTapAndIgnoreGrantDataWithoutActualPermission() throws Exception {
        PhoneStoreTest.linked(app.storage);
        shadowOf(app).denyPermissions(LAN);
        start();
        assertTrue(visible(R.id.allow_wifi));
        tap(R.id.allow_wifi);
        org.robolectric.shadows.ShadowActivity.PermissionsRequest asked =
                shadowOf(screen).getLastRequestedPermission();
        assertNotNull(asked);
        assertArrayEquals(new String[] {LAN}, asked.requestedPermissions);
        screen.onRequestPermissionsResult(asked.requestCode, new String[] {LAN}, new int[] {0});
        drain();
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertTrue(visible(R.id.allow_wifi));
        sent();
    }

    @Test
    @Config(sdk = 37)
    public void cancelledPermissionRequestLeavesThePageUsableOffline() throws Exception {
        PhoneStoreTest.linked(app.storage);
        shadowOf(app).denyPermissions(LAN);
        start();
        tap(R.id.allow_wifi);
        int request = shadowOf(screen).getLastRequestedPermission().requestCode;
        screen.onRequestPermissionsResult(request, new String[0], new int[0]);
        drain();
        assertTrue(visible(R.id.allow_wifi));
        assertTrue(host.getNetworkCallbacks().isEmpty());
        tap(R.id.navigation);
        assertTrue(visible(R.id.network_change));
        sent();
    }

    @Test
    @Config(sdk = 37)
    public void freshPermissionEnablesCallbacksWithoutARead() throws Exception {
        PhoneStoreTest.linked(app.storage);
        shadowOf(app).denyPermissions(LAN);
        start();
        tap(R.id.allow_wifi);
        org.robolectric.shadows.ShadowActivity.PermissionsRequest asked =
                shadowOf(screen).getLastRequestedPermission();
        tap(R.id.allow_wifi);
        assertSame(asked, shadowOf(screen).getLastRequestedPermission());
        shadowOf(app).grantPermissions(LAN);
        assertTrue(WifiLinks.allowed(screen));
        screen.onRequestPermissionsResult(asked.requestCode, new String[] {LAN}, new int[] {0});
        drain();
        assertFalse(visible(R.id.allow_wifi));
        connect();
        assertTrue(find(R.id.open).isEnabled());
        sent();
    }

    @Test
    @Config(sdk = 37)
    public void permissionGrantedWhilePausedDoesNotSendOrRecoverOldRights() throws Exception {
        PhoneStoreTest.linked(app.storage);
        shadowOf(app).denyPermissions(LAN);
        start();
        tap(R.id.allow_wifi);
        int request = shadowOf(screen).getLastRequestedPermission().requestCode;
        lifecycle.pause();
        shadowOf(app).grantPermissions(LAN);
        screen.onRequestPermissionsResult(request, new String[] {LAN}, new int[] {0});
        assertTrue(host.getNetworkCallbacks().isEmpty());
        lifecycle.resume();
        drain();
        connect();
        sent();
        fill(R.id.task_id, ReportTest.ID);
        tap(R.id.open);
        drain();
        assertTrue(visible(R.id.op_run));
        shadowOf(app).denyPermissions(LAN);
        pauseAndResume();
        assertEquals(screen.getString(R.string.cached), label(R.id.freshness));
        assertEquals(ReportTest.ID, label(R.id.result_id));
        assertFalse(visible(R.id.op_run));
        assertTrue(visible(R.id.allow_wifi));
        assertFalse(find(R.id.refresh).isEnabled());
        assertTrue(host.getNetworkCallbacks().isEmpty());
        sent(Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 37)
    public void permissionLostAtConfirmationSuppressesActionAndClosesWifi() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        read();
        assertFalse(visible(R.id.allow_wifi));
        assertNull(shadowOf(screen).getLastRequestedPermission());
        tap(R.id.op_run);
        shadowOf(app).denyPermissions(LAN);
        accept();
        drain();
        assertFalse(visible(R.id.op_run));
        assertTrue(visible(R.id.allow_wifi));
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertFalse(phone().needsCheck);
        sent(Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 37)
    public void permissionLostAfterConfirmationIsEnforcedByTheWorker() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        read();
        tap(R.id.op_cancel);
        accept();
        assertFalse(app.jobs.isEmpty());
        shadowOf(app).denyPermissions(LAN);
        drain();
        assertFalse(visible(R.id.op_cancel));
        assertTrue(visible(R.id.allow_wifi));
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertFalse(phone().needsCheck);
        sent(Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 37)
    public void permissionLostAfterWireWritePreservesOnlyTheRecheck() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        read();
        tap(R.id.op_run);
        app.pc.state = 2;
        app.pc.flags = 1;
        app.pc.afterReply = () -> shadowOf(app).denyPermissions(LAN);
        accept();
        drain();
        assertTrue(visible(R.id.allow_wifi));
        assertTrue(phone().needsCheck);
        assertEquals(screen.getString(R.string.state_unknown), label(R.id.result_title));
        assertFalse(visible(R.id.choose_other));
        assertFalse(visible(R.id.op_run));
        sent(Report.Op.SHOW, Report.Op.RUN);
        app.pc.afterReply = null;
        shadowOf(app).grantPermissions(LAN);
        pauseAndResume();
        connect();
        sent(Report.Op.SHOW, Report.Op.RUN);
        tap(R.id.refresh);
        drain();
        assertEquals("47", label(R.id.count_passed));
        sent(Report.Op.SHOW, Report.Op.RUN, Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 37)
    public void losingPermissionInTheConfirmationDialogDismissesIt() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        read();
        tap(R.id.op_run);
        AlertDialog decision = popup();
        shadowOf(app).denyPermissions(LAN);
        shadowOf(Looper.getMainLooper()).idleFor(1, TimeUnit.SECONDS);
        assertFalse(decision.isShowing());
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertTrue(visible(R.id.allow_wifi));
        yes(decision).performClick();
        drain();
        sent(Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 35)
    public void previousVersionsCanReadWithoutRequestingANewPermission() throws Exception {
        shadowOf(app).denyPermissions(LAN);
        read();
        assertNull(shadowOf(screen).getLastRequestedPermission());
        assertFalse(visible(R.id.allow_wifi));
        sent(Report.Op.SHOW);
    }

    @Test
    @Config(sdk = 37)
    public void permissionLostWhileTypingClosesBothCallbacksWithoutARead() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        paired();
        fill(R.id.task_id, ReportTest.ID);
        shadowOf(app).denyPermissions(LAN);
        shadowOf(Looper.getMainLooper()).idleFor(1, TimeUnit.SECONDS);
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertTrue(visible(R.id.allow_wifi));
        assertFalse(find(R.id.open).isEnabled());
        assertEquals(ReportTest.ID, label(R.id.task_id));
        sent();
    }

    @Test
    @Config(sdk = 37)
    public void permissionLostWithAnOldCopyDoesNotWaitForAnotherMinute() throws Exception {
        shadowOf(app).grantPermissions(LAN);
        read();
        app.wall.addAndGet(120_000);
        pauseAndResume();
        connect();
        assertTrue(label(R.id.age).contains("2 мин"));
        shadowOf(app).denyPermissions(LAN);
        shadowOf(Looper.getMainLooper()).idleFor(1, TimeUnit.SECONDS);
        assertTrue(host.getNetworkCallbacks().isEmpty());
        assertTrue(visible(R.id.allow_wifi));
        assertFalse(find(R.id.refresh).isEnabled());
        assertEquals(ReportTest.ID, label(R.id.result_id));
        sent(Report.Op.SHOW);
    }
}
