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
import java.io.IOException;
import java.io.InputStreamReader;
import java.net.InetAddress;
import java.net.MulticastSocket;
import java.net.Socket;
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
    /** Keep the real Wi-Fi checks at each checkpoint. Only binding and addressing are simulated. */
    private static final class Observed implements LocalExchange.Route {
        final Host app;
        final LocalExchange.Route wifi;
        final DesktopLink.Loopback loop;

        Observed(Host app, LocalExchange.Route wifi) {
            this.app = app;
            this.wifi = wifi;
            this.loop = app.loop;
        }

        @Override
        public void check() throws IOException {
            if (app.shift != null && Files.exists(app.signal)) {
                app.shift.run();
                app.shift = null;
            }
            wifi.check();
            loop.check();
        }

        @Override
        public InetAddress destination() {
            return loop.destination();
        }

        @Override
        public boolean permits(InetAddress host) {
            return loop.permits(host);
        }

        @Override
        public void bind(MulticastSocket udp) throws IOException {
            check();
            loop.bind(udp);
            app.discoveries++;
            check();
        }

        @Override
        public void bind(Socket tcp) throws IOException {
            check();
            loop.bind(tcp);
            app.connections++;
            check();
        }
    }

    public static final class Host extends GatewayApplication {
        final DesktopRecovery.TestKeys keys = new DesktopRecovery.TestKeys();
        volatile long advance;
        AndroidFiles files;
        PhoneStore vault;
        DesktopLink.Loopback loop;
        Path signal;
        volatile Runnable shift;
        int discoveries, connections;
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
                    () -> System.nanoTime() / 1_000_000 + advance,
                    System::currentTimeMillis,
                    (p, wifi, call, clock) ->
                            new LocalExchange(
                                    new Observed(this, wifi),
                                    p.self,
                                    p.pc.pair,
                                    p.pc.name,
                                    p.pc.port,
                                    call,
                                    clock));
        }
    }

    private final BufferedReader input =
            new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
    private final LocalDocumentTest.FilesForTest provider = new LocalDocumentTest.FilesForTest();
    private ActivityController<MainActivity> lifecycle;
    private MainActivity screen;
    private AlertDialog choice;
    private final boolean access = Boolean.getBoolean("acp.test.access");
    private Host app;
    private ShadowConnectivityManager host;
    private Network wifi;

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
        wifi = ShadowNetwork.newInstance(70);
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
        if (access) {
            String suffix = hex.substring(hex.length() - 8);
            field(R.id.suffix).setText((suffix.startsWith("0") ? "1" : "0") + suffix.substring(1));
            tap(R.id.finish_pair);
            assertNull(copy().pc);
            assertTrue(host.getNetworkCallbacks().isEmpty());
            assertFalse(visible(R.id.task_id));
            field(R.id.suffix).setText(suffix);
        }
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
        boolean cancelled = data.state == Report.State.CANCELLED;
        assertTrue(success || cancelled || data.state == Report.State.PREPARED);
        int expected =
                success
                        ? R.string.state_succeeded
                        : cancelled ? R.string.state_cancelled : R.string.state_prepared;
        boolean check = profile.needsCheck;
        boolean fresh = label(R.id.freshness).equals(screen.getString(R.string.fresh));
        int title = success && !fresh ? R.string.state_previous : expected;
        assertEquals(
                screen.getString(check ? R.string.state_unknown : title), label(R.id.result_title));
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
        if (!access || !fresh || success || cancelled) {
            assertFalse(visible(R.id.op_ask));
            assertFalse(visible(R.id.op_cancel));
            assertEquals(fresh && !success && !cancelled, visible(R.id.op_run));
        }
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

    private String rights() {
        StringBuilder choices = new StringBuilder();
        if (visible(R.id.op_run)) choices.append("RUN");
        if (visible(R.id.op_ask)) choices.append("ASK");
        if (visible(R.id.op_cancel)) choices.append("CANCEL");
        assertEquals(choices.length() > 0, visible(R.id.countdown));
        if (choices.length() > 0) {
            assertFalse(visible(R.id.hint));
            return choices.toString();
        }
        if (!visible(R.id.hint)) return "none";
        String note = label(R.id.hint);
        if (note.equals(screen.getString(R.string.read_only))) return "readonly";
        if (note.equals(screen.getString(R.string.ask_wait))) return "pending";
        if (note.equals(screen.getString(R.string.legacy_note))) return "legacy";
        if (note.equals(screen.getString(R.string.expired_actions))) return "expired";
        if (note.equals(screen.getString(R.string.copy_note))) return "copy";
        assertEquals(screen.getString(R.string.uncertain), label(R.id.freshness));
        return "uncertain";
    }

    private boolean open(String op) throws Exception {
        int id, body, confirm;
        switch (op) {
            case "RUN":
                id = R.id.op_run;
                body = R.string.run_body;
                confirm = R.string.confirm_run;
                break;
            case "CANCEL":
                id = R.id.op_cancel;
                body = R.string.cancel_body;
                confirm = R.string.confirm_cancel;
                break;
            case "ASK":
                id = R.id.op_ask;
                body = R.string.ask_body;
                confirm = R.string.confirm_ask;
                break;
            default:
                throw new AssertionError();
        }
        if (!visible(id)) return false;
        String task = label(R.id.result_id);
        tap(id);
        choice = ShadowAlertDialog.getLatestAlertDialog();
        assertTrue(choice.isShowing());
        TextView description = choice.findViewById(android.R.id.message);
        assertTrue(description.getText().toString().contains(task));
        assertTrue(description.getText().toString().contains(screen.getString(body)));
        assertEquals(
                screen.getString(confirm),
                choice.getButton(DialogInterface.BUTTON_POSITIVE).getText().toString());
        return true;
    }

    private void confirm(String decision) throws Exception {
        assertTrue(choice.isShowing());
        if (decision.equals("EXPIRE") || decision.equals("REVOKE")) {
            if (decision.equals("EXPIRE")) app.advance += 601_000;
            else shadowOf(app).denyPermissions("android.permission.ACCESS_LOCAL_NETWORK");
            shadowOf(Looper.getMainLooper()).idleFor(java.time.Duration.ofSeconds(1));
            drain();
            assertFalse(choice.isShowing());
            if (decision.equals("REVOKE")) {
                assertTrue(host.getNetworkCallbacks().isEmpty());
                assertTrue(visible(R.id.allow_wifi));
            }
            // Even a delayed click on the previous dialog must have no effect.
            choice.getButton(DialogInterface.BUTTON_POSITIVE).performClick();
        } else {
            choice.getButton(
                            decision.equals("NO")
                                    ? DialogInterface.BUTTON_NEGATIVE
                                    : DialogInterface.BUTTON_POSITIVE)
                    .performClick();
        }
        drain();
        assertFalse(choice.isShowing());
        choice = null;
    }

    // Check the rendered values on the same connection as the report, including lost replies.
    private void readStages(boolean verified) throws Exception {
        assertTrue(visible(R.id.read_times));
        assertFalse(visible(R.id.timing_steps));
        String title = label(R.id.read_times);
        tap(R.id.read_times);
        String searches = label(R.id.timing_queries);
        assertTrue(
                searches.equals(screen.getString(R.string.timing_queries, 1))
                        || searches.equals(screen.getString(R.string.timing_queries, 2)));
        if (verified) {
            int discovery =
                    searches.equals(screen.getString(R.string.timing_queries, 1)) ? 52 : 104;
            boolean legacy =
                    visible(R.id.hint)
                            && label(R.id.hint).equals(screen.getString(R.string.legacy_note));
            int sent = discovery + (legacy ? 33 : 49);
            assertEquals(
                    screen.getString(R.string.timing_bytes, sent, legacy ? 138 : 183),
                    label(R.id.timing_bytes));
        }
        int previous = 0;
        boolean missing = false;
        for (int id : new int[] {R.id.timing_contact, R.id.timing_secure, R.id.timing_reply}) {
            String step = label(id);
            if (screen.getString(R.string.timing_missing).equals(step)) {
                missing = true;
                continue;
            }
            assertFalse(missing);
            int millis = Integer.parseInt(step.substring(0, step.indexOf(' ')));
            assertTrue(millis >= previous && millis < ReportChannel.TOTAL_MS);
            assertEquals(screen.getString(R.string.timing_ms, millis), step);
            previous = millis;
        }
        assertEquals(verified, !missing);
        assertEquals(
                verified
                        ? screen.getString(R.string.timing_button, previous)
                        : screen.getString(R.string.timing_interrupted),
                title);
        tap(R.id.read_times);
        assertFalse(visible(R.id.timing_steps));
        assertEquals(title, label(R.id.read_times));
    }

    private String move(String request) throws Exception {
        if (request.equals("COUNTS")) return app.discoveries + " " + app.connections;
        if (request.equals("WAITING")) {
            assertEquals(screen.getString(R.string.wifi_wait), label(R.id.connection));
            assertFalse(field(R.id.refresh).isEnabled());
            assertFalse(visible(R.id.op_run));
            assertFalse(visible(R.id.read_times));
            assertFalse(visible(R.id.timing_steps));
            assertNull(app.shift);
            assertEquals(2, host.getNetworkCallbacks().size());
            return snapshot();
        }
        String[] parts = request.split(" ");
        LinkProperties next = WifiLinksTest.ip("192.168.10." + parts[1] + "/24");
        if (parts[0].equals("BEFORE")) {
            assertTrue(choice.isShowing());
            host.setLinkProperties(wifi, next);
            return "moved";
        }
        if (parts[0].equals("ON_REPLY")) {
            assertTrue(choice.isShowing());
            assertFalse(Files.exists(app.signal));
            // The PC touches this empty file just before writing a committed response.
            // Apply the OS change on the next transport checkpoint, before accepting the reply.
            app.shift = () -> host.setLinkProperties(wifi, next);
            return "armed";
        }
        assertEquals("RESUME", parts[0]);
        assertFalse(field(R.id.refresh).isEnabled());
        app.loop = new DesktopLink.Loopback(Integer.parseInt(parts[1]), Integer.parseInt(parts[2]));
        for (ConnectivityManager.NetworkCallback cb : new HashSet<>(host.getNetworkCallbacks())) {
            cb.onLinkPropertiesChanged(wifi, next);
        }
        drain();
        assertEquals(screen.getString(R.string.wifi_ready), label(R.id.connection));
        assertTrue(field(R.id.refresh).isEnabled());
        assertFalse(visible(R.id.op_run));
        return snapshot();
    }

    private String step(String line) throws Exception {
        if (line.startsWith("MOVE ")) return move(line.substring(5));
        if (line.equals("SNAPSHOT")) return snapshot();
        if (line.equals("RIGHTS")) return rights();
        if (line.equals("OTHER")) {
            tap(R.id.choose_other);
            assertTrue(visible(R.id.task_id));
            assertFalse(visible(R.id.result_id));
            assertFalse(visible(R.id.read_times));
            return "choose";
        }
        if (line.startsWith("OPEN ")) return open(line.substring(5)) ? "dialog" : "disabled";
        if (line.equals("YES")
                || line.equals("NO")
                || line.equals("REVOKE")
                || line.equals("EXPIRE")) {
            confirm(line);
        } else if (line.equals("RUN") || line.equals("CANCEL") || line.equals("ASK")) {
            if (!open(line)) return "disabled";
            confirm("YES");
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
        if (line.startsWith("SHOW ")) readStages(state.endsWith(" fresh"));
        else if (!line.equals("EXPIRE") && !line.equals("NO")) {
            assertFalse(visible(R.id.read_times));
            assertFalse(visible(R.id.timing_steps));
        }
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
        app.signal = dir.resolve("move.signal");
        String local = System.getProperty("acp.test.local");
        app.loop =
                new DesktopLink.Loopback(
                        Integer.parseInt(local), Integer.getInteger("acp.test.remote"));
        app.files = DesktopRecovery.files(dir);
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
            assertFalse(visible(R.id.read_times));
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
        System.setProperty(
                "acp.test.access", Boolean.toString(args.length == 5 && args[4].equals("access")));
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
