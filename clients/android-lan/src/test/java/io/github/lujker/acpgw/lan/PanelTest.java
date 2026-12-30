package io.github.lujker.acpgw.lan;

import static org.junit.Assert.*;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.TextView;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.GraphicsMode;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.concurrent.atomic.AtomicLong;

@RunWith(RobolectricTestRunner.class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = 35, qualifiers = "ru-rRU-w390dp-h844dp-mdpi")
public final class PanelTest {
    private ActivityController<Activity> lifecycle;
    private Activity activity;
    private Panel panel;
    private PhoneStoreTest.Memory disk;
    private PhoneStore store;
    private PhoneStore.Profile phone;
    private ReportControllerTest.Script pc;
    private ReportController app;
    private final AtomicLong elapsed = new AtomicLong(100);
    private final ReportControllerTest.Path path = new ReportControllerTest.Path();

    @Before
    public void setup() throws Exception {
        lifecycle = Robolectric.buildActivity(Activity.class);
        activity = lifecycle.get();
        activity.setTheme(R.style.Gateway);
        lifecycle.setup();
        panel = new Panel(activity, v -> {});
        disk = new PhoneStoreTest.Memory();
        store = new PhoneStore(disk, disk);
        phone = PhoneStoreTest.start(store);
    }

    private void pair() throws Exception {
        try (PairOffer file = PhoneStoreTest.offer(phone)) {
            phone = store.pair(phone, file, "mini", PhoneStoreTest.HOME, 8769, "00000000");
        }
        pc = new ReportControllerTest.Script(disk);
        app = new ReportController(store, phone, elapsed::get, () -> PhoneStoreTest.RECEIVED, pc);
    }

    @After
    public void close() {
        if (app != null) app.close();
        if (lifecycle != null) lifecycle.pause().stop().destroy();
    }

    private boolean visible(int id) {
        View view = activity.findViewById(id);
        return view != null && view.isShown();
    }

    private String text(int id) {
        return ((TextView) activity.findViewById(id)).getText().toString();
    }

    private void checkLayout(View item) {
        if (item.getVisibility() != View.VISIBLE) return;
        if (item instanceof TextView) {
            TextView label = (TextView) item;
            int width =
                    label.getWidth()
                            - label.getCompoundPaddingLeft()
                            - label.getCompoundPaddingRight();
            if (label instanceof Button) {
                assertTrue(label.getHeight() >= 48 && label.getWidth() >= 48);
            }
            if (label.length() != 0) {
                assertNotNull(label.getLayout());
                for (int line = 0; line < label.getLineCount(); line++) {
                    assertEquals(0, label.getLayout().getEllipsisCount(line));
                    // The final space at a soft wrap has no ink and may extend past the edge.
                    float painted = label.getLayout().getLineMax(line);
                    assertTrue(
                            label.getText() + " / " + painted + " > " + width + " px",
                            painted <= width + 1);
                }
            }
        }
        if (item instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) item;
            for (int i = 0; i < group.getChildCount(); i++) checkLayout(group.getChildAt(i));
        }
    }

    private void render(String name, int width, int height) throws IOException {
        View screen = activity.findViewById(R.id.screen);
        screen.measure(
                View.MeasureSpec.makeMeasureSpec(width, View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(height, View.MeasureSpec.EXACTLY));
        screen.layout(0, 0, width, height);
        screen.scrollTo(0, 0);
        checkLayout(screen);
        String export = System.getProperty("acpgw.view.dir");
        if (export == null) return;
        Bitmap bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
        screen.draw(new Canvas(bitmap));
        try (FileOutputStream file = new FileOutputStream(new File(export, name + ".png"))) {
            assertTrue(bitmap.compress(Bitmap.CompressFormat.PNG, 100, file));
        } finally {
            bitmap.recycle();
        }
    }

    @Test
    @Config(sdk = 29, qualifiers = "en-rUS-w360dp-h800dp-mdpi")
    public void oldestSupportedApiRendersTheSameLocalGrant() throws Exception {
        panel.welcome();
        render("welcome-29-en", 360, 800);
        pair();
        pc.flags = 9;
        app.read(ReportTest.ID, path).execute();
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertTrue(visible(R.id.op_ask));
        assertFalse(visible(R.id.op_run));
        assertFalse(visible(R.id.op_cancel));
        render("request-29-en", 360, 800);
    }

    @Test
    public void setupUsesTwoDifferentPinsAndDoesNotSaveEntryFields() throws Exception {
        panel.welcome();
        assertTrue(visible(R.id.create));
        assertEquals("Создать ключ телефона", text(R.id.create));
        render("welcome-ru", 390, 844);
        panel.phone(phone);
        assertEquals(phone.self.name, text(R.id.phone_name));
        assertEquals(
                ClientIdentity.display(phone.self.pin()).replace(":", ""),
                text(R.id.phone_fingerprint).replaceAll("[^A-F0-9]", ""));
        render("phone-ru", 390, 844);
        panel.commands();
        assertTrue(text(R.id.commands).contains("acpgw mesh lan-key " + phone.self.name));
        assertTrue(text(R.id.commands).endsWith("acpgw mesh interfaces --subnets"));
        assertFalse(text(R.id.commands).contains("PRIVATE"));
        assertTrue(
                text(R.id.commands)
                        .contains("--fingerprint " + ClientIdentity.display(phone.self.pin())));
        render("commands-ru", 390, 1100);
        try (PairOffer file = PhoneStoreTest.offer(phone)) {
            panel.verify(file);
            assertFalse(activity.findViewById(R.id.suffix).isSaveEnabled());
            assertEquals("8769", text(R.id.port));
            assertTrue(text(R.id.pc_fingerprint).startsWith("00:00"));
            render("verify-ru", 390, 1120);
        }
        pair();
        panel.network(phone);
        assertEquals("192.168.10.0/24", text(R.id.subnet));
        render("network-ru", 390, 1050);
        panel.locked();
        assertTrue(visible(R.id.reopen));
        assertFalse(visible(R.id.create));
        render("locked-ru", 390, 844);
    }

    @Test
    public void verifiedStateExpiryAndSavedCopyAreDifferentScreens() throws Exception {
        pair();
        panel.choose(phone);
        panel.connection(WifiLinks.State.WAITING);
        assertFalse(activity.findViewById(R.id.open).isEnabled());
        panel.connection(WifiLinks.State.READY);
        assertTrue(activity.findViewById(R.id.open).isEnabled());
        render("choose-ru", 390, 844);
        panel.commands();
        assertTrue(text(R.id.commands).startsWith("acpgw mesh interfaces --subnets\n"));
        assertTrue(text(R.id.commands).contains("--with " + phone.self.name));
        assertTrue(
                text(R.id.commands).contains("--link \"INTERFACE\" 192.168.10.0/24 --port 8769"));
        render("share-ru", 390, 1280);
        app.read(ReportTest.ID, path).execute();
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertTrue(visible(R.id.op_run));
        assertTrue(visible(R.id.op_cancel));
        assertFalse(visible(R.id.op_ask));
        assertFalse(visible(R.id.counts));
        assertFalse(visible(R.id.delivery));
        render("ready-ru", 390, 844);
        panel.connection(WifiLinks.State.PROTECTED);
        assertFalse(activity.findViewById(R.id.op_run).isEnabled());
        assertFalse(activity.findViewById(R.id.op_cancel).isEnabled());
        elapsed.addAndGet(4000);
        panel.tick(app);
        assertFalse(visible(R.id.op_run));
        assertFalse(visible(R.id.op_cancel));
        assertEquals(activity.getString(R.string.expired_actions), text(R.id.hint));
        pc.flags = 1;
        pc.state = 2;
        app.read(ReportTest.ID, path).execute();
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertEquals("47", text(R.id.count_passed));
        assertTrue(visible(R.id.delivery));
        assertEquals(activity.getString(R.string.fresh), text(R.id.freshness));
        render("result-ru", 390, 844);
        app.pause();
        elapsed.addAndGet(90_000);
        panel.connection(WifiLinks.State.WAITING);
        panel.tick(app);
        assertEquals(activity.getString(R.string.cached), text(R.id.freshness));
        assertFalse(activity.findViewById(R.id.refresh).isEnabled());
        assertTrue(text(R.id.age).contains("мин"));
        render("cached-ru", 390, 890);
    }

    @Test
    @Config(qualifiers = "ru-rRU-w320dp-h640dp-mdpi")
    public void enlargedTypeKeepsControlsReadableAndTheFullIdSelectable() throws Exception {
        org.robolectric.RuntimeEnvironment.setFontScale(1.6f);
        try {
            panel = new Panel(activity, v -> {});
            panel.welcome();
            render("large-welcome-ru", 320, 1280);
            panel.phone(phone);
            render("large-phone-ru", 320, 1480);
            try (PairOffer file = PhoneStoreTest.offer(phone)) {
                panel.verify(file);
                render("large-verify-ru", 320, 1740);
            }
            pair();
            panel.choose(phone);
            panel.connection(WifiLinks.State.WAITING);
            render("large-choose-ru", 320, 1360);
            panel.connection(WifiLinks.State.PERMISSION);
            render("large-permission-ru", 320, 1550);
            pc.state = 2;
            pc.flags = 1;
            app.read(ReportTest.ID, path).execute();
            panel.report(app);
            panel.connection(WifiLinks.State.READY);
            assertEquals(ReportTest.ID, text(R.id.result_id));
            render("large-result-ru", 320, 1260);
        } finally {
            org.robolectric.RuntimeEnvironment.setFontScale(1f);
        }
    }

    @Test
    @Config(sdk = 37, qualifiers = "ru-rRU-w390dp-h844dp-mdpi")
    public void consentIsOfferedOnlyWhenMissingAndNeverReplacesACachedId() throws Exception {
        pair();
        panel.choose(phone);
        panel.connection(WifiLinks.State.PERMISSION);
        assertTrue(visible(R.id.allow_wifi));
        assertFalse(activity.findViewById(R.id.open).isEnabled());
        render("permission-ru", 390, 900);
        panel.connection(WifiLinks.State.WAITING);
        assertFalse(visible(R.id.allow_wifi));
        app.read(ReportTest.ID, path).execute();
        app.pause();
        panel.report(app);
        panel.connection(WifiLinks.State.PERMISSION);
        assertTrue(visible(R.id.allow_wifi));
        assertEquals(ReportTest.ID, text(R.id.result_id));
        assertEquals(activity.getString(R.string.cached), text(R.id.freshness));
        assertFalse(activity.findViewById(R.id.refresh).isEnabled());
        assertFalse(visible(R.id.op_run));
        assertFalse(visible(R.id.op_ask));
        assertFalse(visible(R.id.op_cancel));
        render("permission-cache-ru", 390, 1030);
    }

    @Test
    public void zeroAndVeryLargeSummaryDoNotOverflowTheBar() throws Exception {
        byte[] request = ReportTest.view();
        byte[] answer = ReportTest.sample(request, 2, 1);
        CountBar bar = new CountBar(activity, null);
        for (int count : new int[] {0, 1_000_000_000}) {
            java.nio.ByteBuffer buf = java.nio.ByteBuffer.wrap(answer);
            buf.position(58);
            buf.putInt(count).putInt(count).putInt(count);
            bar.counts(Report.parse(request, answer));
            assertEquals(count == 0 ? View.GONE : View.VISIBLE, bar.getVisibility());
        }
    }

    @Test
    public void uncertainOutcomeIsNeverHeadlinedAsReady() throws Exception {
        pair();
        app.read(ReportTest.ID, path).execute();
        pc.lose = true;
        assertThrows(
                IOException.class, () -> app.action(Report.Op.RUN, app.live(), path).execute());
        panel.report(app);
        assertEquals(activity.getString(R.string.state_unknown), text(R.id.result_title));
        assertTrue(text(R.id.hint).contains(activity.getString(R.string.state_prepared)));
    }

    @Test
    public void lostActionOnlyOffersReconciliation() throws Exception {
        pair();
        pc.flags = 9;
        app.read(ReportTest.ID, path).execute();
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertTrue(visible(R.id.op_ask));
        assertFalse(visible(R.id.op_run));
        pc.lose = true;
        assertThrows(
                IOException.class, () -> app.action(Report.Op.ASK, app.live(), path).execute());
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertEquals(activity.getString(R.string.uncertain), text(R.id.freshness));
        assertEquals(activity.getString(R.string.uncertain_read), text(R.id.refresh));
        assertFalse(visible(R.id.op_ask));
        assertFalse(visible(R.id.choose_other));
        render("verify-outcome-ru", 390, 844);
    }

    @Test
    @Config(qualifiers = "en-rUS-w320dp-h640dp-mdpi")
    public void narrowLayoutAndLongValuesRemainReadable() throws Exception {
        panel.welcome();
        assertEquals("Create phone key", text(R.id.create));
        render("welcome-en", 320, 700);
        panel.phone(phone);
        render("phone-en", 320, 950);
        pair();
        panel.choose(phone);
        panel.connection(WifiLinks.State.AMBIGUOUS);
        render("ambiguous-en", 320, 760);
        panel.commands();
        render("share-en", 320, 1350);
        panel.commands();
        panel.connection(WifiLinks.State.PERMISSION);
        render("permission-en", 320, 940);
        pc.state = 2;
        pc.flags = 1;
        app.read(ReportTest.ID, path).execute();
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        render("result-en", 320, 720);
        assertEquals(1, ((TextView) activity.findViewById(R.id.result_id)).getLineCount());
        panel.connection(WifiLinks.State.PROTECTED);
        assertFalse(activity.findViewById(R.id.refresh).isEnabled());
        render("protected-en", 320, 820);
        panel.network(phone);
        render("settings-en", 320, 1080);
    }

    @Test
    @Config(sdk = 37, qualifiers = "ru-rRU-w390dp-h844dp-mdpi")
    public void readStagesInRussian() throws Exception {
        stages("ru");
    }

    @Test
    @Config(sdk = 37, qualifiers = "en-rUS-w390dp-h844dp-mdpi")
    public void readStagesInEnglish() throws Exception {
        stages("en");
    }

    private void stages(String language) throws Exception {
        pair();
        pc.state = 2;
        pc.flags = 1;
        app.read(ReportTest.ID, path).execute();
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertFalse(visible(R.id.read_times));
        panel.timing(ReportChannel.Timing.of(2, 203, 212, 228, 153, 183));
        render("times-short-" + language, 390, 844);
        panel.toggleTiming();
        assertTrue(visible(R.id.timing_steps));
        assertEquals(activity.getString(R.string.timing_bytes, 153, 183), text(R.id.timing_bytes));
        assertEquals(activity.getString(R.string.state_succeeded), text(R.id.result_title));
        render("times-ok-" + language, 390, 1120);
        panel.toggleTiming();
        assertFalse(visible(R.id.timing_steps));
        app.pause();
        panel.tick(app);
        panel.timing(ReportChannel.Timing.of(1, 3, 14, -1, 101, 68));
        panel.toggleTiming();
        assertTrue(visible(R.id.timing_steps));
        assertEquals(activity.getString(R.string.cached), text(R.id.freshness));
        assertEquals(activity.getString(R.string.timing_missing), text(R.id.timing_reply));
        assertEquals(activity.getString(R.string.timing_bytes, 101, 68), text(R.id.timing_bytes));
        assertNotEquals(activity.getString(R.string.state_succeeded), text(R.id.result_title));
        assertEquals(activity.getString(R.string.state_previous), text(R.id.result_title));
        render("times-lost-" + language, 390, 1180);
        panel.connection(WifiLinks.State.PROTECTED);
        assertFalse(visible(R.id.read_times));
        assertFalse(visible(R.id.timing_steps));
    }

    @Test
    @Config(sdk = 29, qualifiers = "ru-rRU-w320dp-h640dp-mdpi")
    public void narrowReadStagesAtLargeType() throws Exception {
        org.robolectric.RuntimeEnvironment.setFontScale(1.6f);
        try {
            panel = new Panel(activity, v -> {});
            pair();
            panel.choose(phone);
            panel.connection(WifiLinks.State.READY);
            panel.timing(ReportChannel.Timing.of(2, 13999, 13999, 13999, 153, 183));
            render("times-large-short", 320, 1700);
            panel.toggleTiming();
            render("times-large-ok", 320, 2040);
            panel.timing(ReportChannel.Timing.of(2, -1, -1, -1, 104, 0));
            panel.toggleTiming();
            assertEquals(
                    activity.getString(R.string.timing_bytes, 104, 0), text(R.id.timing_bytes));
            render("times-large-empty", 320, 2040);
        } finally {
            org.robolectric.RuntimeEnvironment.setFontScale(1f);
        }
    }

    @Test
    @Config(sdk = 37, qualifiers = "en-rUS-w390dp-h844dp-mdpi")
    public void guideRecoveryEnglish() throws Exception {
        guide("en");
    }

    @Test
    @Config(sdk = 37, qualifiers = "ru-rRU-w390dp-h844dp-mdpi")
    public void guideRecoveryRussian() throws Exception {
        guide("ru");
    }

    // Only the synthetic task is shown. Never capture identity or transfer screens for the guide.
    private void guide(String language) throws Exception {
        panel.welcome();
        render("guide-welcome-" + language, 390, 844);
        pair();
        panel.choose(phone);
        panel.connection(WifiLinks.State.PERMISSION);
        assertFalse(activity.findViewById(R.id.open).isEnabled());
        render("guide-access-" + language, 390, 844);
        pc.flags = 3;
        app.read(ReportTest.ID, path).execute();
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertTrue(visible(R.id.op_run));
        assertFalse(visible(R.id.op_cancel));
        pc.lose = true;
        assertThrows(
                IOException.class, () -> app.action(Report.Op.RUN, app.live(), path).execute());
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertEquals(ReportTest.ID, text(R.id.result_id));
        assertEquals(activity.getString(R.string.state_unknown), text(R.id.result_title));
        assertFalse(visible(R.id.op_run));
        assertFalse(visible(R.id.choose_other));
        render("guide-unknown-" + language, 390, 844);
        pc.lose = false;
        pc.state = 2;
        pc.flags = 1;
        app.read(ReportTest.ID, path).execute();
        panel.report(app);
        panel.connection(WifiLinks.State.READY);
        assertEquals(ReportTest.ID, text(R.id.result_id));
        assertEquals("47", text(R.id.count_passed));
        assertEquals("1", text(R.id.count_failed));
        assertEquals("2", text(R.id.count_skipped));
        assertTrue(visible(R.id.choose_other));
        render("guide-result-" + language, 390, 844);
        app.pause();
        elapsed.addAndGet(125_000);
        panel.connection(WifiLinks.State.WAITING);
        panel.tick(app);
        assertEquals(ReportTest.ID, text(R.id.result_id));
        assertEquals(activity.getString(R.string.cached), text(R.id.freshness));
        assertEquals(activity.getString(R.string.age_minutes, 2), text(R.id.age));
        assertEquals(activity.getString(R.string.state_previous), text(R.id.result_title));
        assertFalse(activity.findViewById(R.id.refresh).isEnabled());
        render("guide-saved-" + language, 390, 844);
    }

    private static int labels(View v, int id) {
        if (v instanceof TextView && v.getLabelFor() == id && ((TextView) v).length() != 0)
            return 1;
        if (!(v instanceof ViewGroup)) return 0;
        ViewGroup group = (ViewGroup) v;
        int n = 0;
        for (int i = 0; i < group.getChildCount(); i++) n += labels(group.getChildAt(i), id);
        return n;
    }

    private void privateFields(int... ids) {
        View screen = activity.findViewById(R.id.screen);
        assertEquals(
                View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS,
                screen.getImportantForAutofill());
        assertEquals(
                View.IMPORTANT_FOR_CONTENT_CAPTURE_NO_EXCLUDE_DESCENDANTS,
                screen.getImportantForContentCapture());
        for (int id : ids) {
            TextView input = activity.findViewById(id);
            assertEquals(1, labels(screen, id));
            assertNull(input.getHint());
            assertEquals(View.IMPORTANT_FOR_AUTOFILL_NO, input.getImportantForAutofill());
            assertFalse(input.isSaveEnabled());
        }
    }

    @Test
    @Config(sdk = 35, qualifiers = "en-rUS-w390dp-h844dp-mdpi")
    public void subnetHelpEnglish() throws Exception {
        subnetHelp("Run ");
    }

    @Test
    @Config(sdk = 35, qualifiers = "ru-rRU-w390dp-h844dp-mdpi")
    public void subnetHelpRussian() throws Exception {
        subnetHelp("Выполните на ПК ");
    }

    private void subnetHelp(String prefix) throws Exception {
        String help;
        try (PairOffer file = PhoneStoreTest.offer(phone)) {
            panel.verify(file);
            help = text(R.id.network_help);
            assertTrue(help.startsWith(prefix));
            assertTrue(help.contains("acpgw mesh interfaces --subnets"));
            assertTrue(help.contains("192.168.10.0/24"));
            assertFalse(help.contains("%1$s"));
        }
        pair();
        panel.network(phone);
        assertEquals(help, text(R.id.network_help));
    }

    @Test
    public void visibleFieldLabelsRemainAfterTypingWithoutAutofillOrSavedValues() throws Exception {
        try (PairOffer file = PhoneStoreTest.offer(phone)) {
            panel.verify(file);
            ((TextView) activity.findViewById(R.id.computer)).setText("mini");
            privateFields(R.id.suffix, R.id.computer, R.id.subnet, R.id.port);
        }
        pair();
        panel.network(phone);
        privateFields(R.id.subnet, R.id.port);
        panel.choose(phone);
        privateFields(R.id.task_id);
    }
}
