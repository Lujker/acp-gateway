package io.github.lujker.acpgw.lan;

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
import android.widget.CheckBox;
import android.widget.TextView;

import org.junit.Test;
import org.junit.runner.JUnitCore;
import org.junit.runner.Result;
import org.junit.runner.RunWith;
import org.junit.runner.notification.Failure;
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

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.Arrays;
import java.util.Base64;
import java.util.HashSet;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;

/**
 * Only invoked by check_ui.py. Android's system picker, Keystore and network are simulated. Real
 * activities, views, storage and worker communicate with a PC over loopback UDP and TLS.
 */
@RunWith(RobolectricTestRunner.class)
@Config(application = DesktopUi.Host.class, sdk = 37, qualifiers = "en-rUS-w390dp-h844dp-mdpi")
public final class DesktopUi {
    public static final class Host extends GatewayApplication {
        final DesktopRecovery.TestKeys keys = new DesktopRecovery.TestKeys();
        AndroidFiles files;
        PhoneStore vault;
        DesktopLink.Loopback loop;
        final ArrayDeque<FutureTask<Void>> submitted = new ArrayDeque<>();

        @Override
        PhoneStore store() {
            return vault;
        }

        @Override
        void execute(Runnable job) {
            FutureTask<Void> item = new FutureTask<>(job, null);
            submitted.addLast(item);
            super.execute(item);
        }

        @Override
        ReportController controller(PhoneStore.Profile profile) {
            return new ReportController(
                    vault,
                    profile,
                    () -> System.nanoTime() / 1_000_000,
                    System::currentTimeMillis,
                    (p, wifi, call, clock) ->
                            new LocalExchange(
                                    loop, p.self, p.pc.pair, p.pc.name, p.pc.port, call, clock));
        }
    }

    private final BufferedReader input =
            new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
    private final LocalDocumentTest.FilesForTest provider = new LocalDocumentTest.FilesForTest();
    private ActivityController<MainActivity> lifecycle;
    private MainActivity screen;
    private Host app;
    private ShadowConnectivityManager host;

    private static void reply(String line) {
        System.out.println(line);
        System.out.flush();
    }

    private void drain() throws Exception {
        for (int i = 0; i < 8; i++) {
            shadowOf(Looper.getMainLooper()).idle();
            if (app.submitted.isEmpty()) return;
            app.submitted.removeFirst().get(15, TimeUnit.SECONDS);
        }
        fail("Unexpected work without input");
    }

    private void connect(String local) throws Exception {
        assertEquals(2, host.getNetworkCallbacks().size());
        Network wifi = ShadowNetwork.newInstance(70);
        NetworkCapabilities caps = WifiLinksTest.wifi();
        LinkProperties ip = WifiLinksTest.ip("192.168.10." + local + "/24");
        host.setNetworkCapabilities(wifi, caps);
        host.setLinkProperties(wifi, ip);
        drain();
        for (ConnectivityManager.NetworkCallback cb : new HashSet<>(host.getNetworkCallbacks())) {
            cb.onAvailable(wifi);
            cb.onCapabilitiesChanged(wifi, caps);
            cb.onLinkPropertiesChanged(wifi, ip);
            cb.onBlockedStatusChanged(wifi, false);
        }
        drain();
        assertEquals(screen.getString(R.string.wifi_ready), label(R.id.connection));
    }

    private boolean visible(int id) {
        View view = screen.findViewById(id);
        return view != null && view.isShown();
    }

    private TextView field(int id) {
        assertTrue(screen.getResources().getResourceEntryName(id), visible(id));
        return screen.findViewById(id);
    }

    private String label(int id) {
        return field(id).getText().toString();
    }

    private void tap(int id) throws Exception {
        View button = field(id);
        assertTrue(button.isEnabled());
        button.performClick();
        drain();
    }

    private void select(int id, String action, int permissions) throws Exception {
        tap(id);
        IntentForResult request = shadowOf(screen).getNextStartedActivityForResult();
        assertNotNull(request);
        assertEquals(action, request.intent.getAction());
        assertTrue(request.intent.getBooleanExtra(Intent.EXTRA_LOCAL_ONLY, false));
        lifecycle.pause();
        Intent chosen =
                new Intent()
                        .setData(Uri.parse("content://test.acp.documents/document/pair"))
                        .setFlags(permissions);
        screen.onActivityResult(request.requestCode, Activity.RESULT_OK, chosen);
        lifecycle.resume();
        drain();
    }

    private PhoneStore.Profile copy() throws Exception {
        return new PhoneStore(app.keys, app.files).open();
    }

    private String fingerprint(int id) {
        String pin = label(id).replace('\n', ':');
        assertTrue(pin.matches("[A-F0-9]{2}(:[A-F0-9]{2}){31}"));
        return pin;
    }

    private void pair(String port, Path store, char[] password) throws Exception {
        assertTrue(host.getNetworkCallbacks().isEmpty());
        tap(R.id.create);
        String name = label(R.id.phone_name);
        String pin = fingerprint(R.id.phone_fingerprint);
        select(
                R.id.export_file,
                Intent.ACTION_CREATE_DOCUMENT,
                Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        Path document = provider.local.toPath();
        byte[] pem = Files.readAllBytes(document);
        assertArrayEquals(copy().self.publicPem(), pem);
        reply(name + " " + pin + " " + Base64.getEncoder().encodeToString(pem));

        String[] offer = input.readLine().split(" ");
        byte[] key = Base64.getDecoder().decode(offer[0]);
        try {
            Files.write(document, key);
            select(
                    R.id.pair_file,
                    Intent.ACTION_OPEN_DOCUMENT,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION);
        } finally {
            Arrays.fill(key, (byte) 0);
            Files.deleteIfExists(document);
        }
        assertEquals(2, provider.handles);
        assertTrue(offer[1].equals(fingerprint(R.id.pc_fingerprint)));
        String hex = offer[1].replace(":", "");
        field(R.id.suffix).setText(hex.substring(hex.length() - 8));
        field(R.id.computer).setText("mini");
        field(R.id.subnet).setText("192.168.10.0/24");
        field(R.id.port).setText(port);
        tap(R.id.pin_matches);
        assertTrue(((CheckBox) field(R.id.pin_matches)).isChecked());
        tap(R.id.finish_pair);
        assertTrue(visible(R.id.task_id));
        app.keys.save(store, password, copy().self.certificate);
    }

    private String snapshot() throws Exception {
        PhoneStore.Profile profile = copy();
        ReportData data = profile.last;
        if (data == null) {
            assertTrue(visible(R.id.task_id));
            assertFalse(visible(R.id.result_id));
            return "paired";
        }
        assertEquals(data.task, label(R.id.result_id));
        assertFalse(label(R.id.age).isEmpty());
        assertNotEquals(screen.getString(R.string.age_unknown), label(R.id.age));
        boolean success = data.state == Report.State.SUCCEEDED;
        assertTrue(success || data.state == Report.State.PREPARED);
        int expected = success ? R.string.state_succeeded : R.string.state_prepared;
        boolean check = profile.needsCheck;
        assertEquals(
                screen.getString(check ? R.string.state_unknown : expected),
                label(R.id.result_title));
        boolean fresh = label(R.id.freshness).equals(screen.getString(R.string.fresh));
        if (!fresh) {
            assertEquals(
                    screen.getString(check ? R.string.uncertain : R.string.cached),
                    label(R.id.freshness));
        }
        if (check) {
            assertFalse(fresh);
            assertFalse(visible(R.id.choose_other));
            assertTrue(label(R.id.hint).contains(screen.getString(expected)));
            assertEquals(screen.getString(R.string.uncertain_read), label(R.id.refresh));
        }
        assertEquals(success, visible(R.id.counts));
        if (success) {
            assertEquals(Integer.toString(data.passed), label(R.id.count_passed));
            assertEquals(Integer.toString(data.failed), label(R.id.count_failed));
            assertEquals(Integer.toString(data.skipped), label(R.id.count_skipped));
        }
        assertFalse(visible(R.id.op_ask));
        assertFalse(visible(R.id.op_cancel));
        assertEquals(fresh && !success, visible(R.id.op_run));
        return String.join(
                " ",
                label(R.id.result_id),
                data.state.name(),
                Integer.toString(data.passed),
                Integer.toString(data.failed),
                Integer.toString(data.skipped),
                check ? "verify" : "settled",
                fresh ? "fresh" : "cached");
    }

    private String step(String line) throws Exception {
        if (line.equals("SNAPSHOT")) return snapshot();
        if (line.equals("RUN")) {
            if (!visible(R.id.op_run)) return "disabled";
            String id = label(R.id.result_id);
            tap(R.id.op_run);
            AlertDialog dialog = ShadowAlertDialog.getLatestAlertDialog();
            assertTrue(dialog.isShowing());
            TextView description = dialog.findViewById(android.R.id.message);
            assertTrue(description.getText().toString().contains(id));
            dialog.getButton(DialogInterface.BUTTON_POSITIVE).performClick();
            drain();
        } else if (line.startsWith("SHOW ")) {
            String id = line.substring(5);
            if (visible(R.id.task_id)) {
                field(R.id.task_id).setText(id);
                tap(R.id.open);
            } else if (id.equals(label(R.id.result_id))) {
                tap(R.id.refresh);
            } else {
                assertFalse(visible(R.id.choose_other));
                return "disabled";
            }
        } else throw new AssertionError();
        String state = snapshot();
        return state.endsWith(" cached") ? "interrupted " + state : state;
    }

    @Test
    public void resumeInAnotherProcess() throws Exception {
        app = (Host) RuntimeEnvironment.getApplication();
        shadowOf(app).grantPermissions("android.permission.ACCESS_LOCAL_NETWORK");
        host = shadowOf(app.getSystemService(ConnectivityManager.class));
        host.setActiveNetworkInfo(null);
        Path dir = Path.of(System.getProperty("acp.test.dir"));
        Path store = dir.resolve("simulation.p12");
        String local = System.getProperty("acp.test.local");
        app.loop =
                new DesktopLink.Loopback(
                        Integer.parseInt(local), Integer.getInteger("acp.test.remote"));
        app.files = new AndroidFiles(dir.toFile());
        app.vault = new PhoneStore(app.keys, app.files);
        provider.local = File.createTempFile("ui-", ".dat", app.getCacheDir());
        ProviderInfo info = new ProviderInfo();
        info.authority = "test.acp.documents";
        provider.attachInfo(app, info);
        ShadowContentResolver.registerProviderInternal(info.authority, provider);
        char[] password = input.readLine().toCharArray();
        try {
            boolean restart = Files.exists(store);
            if (restart) app.keys.load(store, password);
            lifecycle = Robolectric.buildActivity(MainActivity.class).setup();
            screen = lifecycle.get();
            drain();
            if (!restart) pair(System.getProperty("acp.test.port"), store, password);
            Arrays.fill(password, '\0');
            connect(local);
            reply(snapshot());
            String request;
            while ((request = input.readLine()) != null) reply(step(request));
        } finally {
            Arrays.fill(password, '\0');
            if (lifecycle != null) lifecycle.pause().stop().destroy();
            drain();
            assertTrue(host.getNetworkCallbacks().isEmpty());
        }
    }

    public static void main(String[] args) {
        System.setProperty("acp.test.dir", args[0]);
        System.setProperty("acp.test.local", args[1]);
        System.setProperty("acp.test.remote", args[2]);
        System.setProperty("acp.test.port", args[3]);
        Result result = JUnitCore.runClasses(DesktopUi.class);
        if (!result.wasSuccessful() || result.getRunCount() != 1) {
            // Do not echo the input, exception messages or data from the simulated picker.
            for (Failure failure : result.getFailures()) {
                for (Throwable cause = failure.getException();
                        cause != null;
                        cause = cause.getCause()) {
                    System.err.println(cause.getClass().getName());
                    Arrays.stream(cause.getStackTrace())
                            .filter(
                                    frame ->
                                            frame.getClassName()
                                                    .startsWith("io.github.lujker.acpgw"))
                            .limit(5)
                            .forEach(System.err::println);
                }
            }
            System.exit(2);
        }
        // As with the JUnitCore CLI, do not wait for framework-owned non-daemon threads.
        System.exit(0);
    }
}
