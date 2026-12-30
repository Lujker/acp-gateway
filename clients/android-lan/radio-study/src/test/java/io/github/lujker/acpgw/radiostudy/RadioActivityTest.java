package io.github.lujker.acpgw.radiostudy;

import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.content.Context;
import android.content.ContextWrapper;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Looper;
import android.os.PowerManager;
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
import org.robolectric.RuntimeEnvironment;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.annotation.Config;
import org.robolectric.annotation.GraphicsMode;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.ArrayDeque;

@RunWith(RobolectricTestRunner.class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = 37, qualifiers = "ru-rRU-w390dp-h844dp-mdpi")
public final class RadioActivityTest {
    private ActivityController<RadioActivity> controller;
    private RadioActivity activity;
    private Study study;

    @Before
    public void open() {
        controller = Robolectric.buildActivity(RadioActivity.class).setup();
        activity = controller.get();
        study = (Study) activity.getApplication();
    }

    @After
    public void close() {
        if (controller != null) controller.pause().stop().destroy();
    }

    private static Interval.Reading reading(long time, long energy) {
        return new Interval.Reading(time, energy, Interval.Source.BATTERY, false);
    }

    private static Interval example() {
        return new Interval(reading(0, 20_200_000_000L))
                .record(reading(1000, 20_000_000_000L))
                .record(reading(301_000, 19_940_000_000L));
    }

    private String value(int row, int sub) {
        return activity.findViewById(row).<TextView>findViewById(sub).getText().toString();
    }

    private boolean shown(int view) {
        return activity.findViewById(view).isShown();
    }

    private void hit(int view) {
        assertTrue(shown(view));
        assertTrue(activity.findViewById(view).performClick());
    }

    @Test
    public void buttonsTakeExactlyTwoReadingsAndResetIsExplicit() {
        assertEquals(Interval.Status.READY, study.interval.status());
        assertFalse(shown(R.id.duration));
        hit(R.id.record);
        Interval open = study.interval;
        assertEquals(Interval.Status.OPEN, open.status());
        assertFalse(shown(R.id.end));
        controller.pause().stop().restart().start().resume().visible();
        assertSame(open, study.interval);
        hit(R.id.record);
        Interval closed = study.interval;
        assertSame(open.first, closed.first);
        assertNotNull(closed.last);
        assertTrue(shown(R.id.duration));
        assertFalse(shown(R.id.record));
        activity.findViewById(R.id.record).performClick();
        assertSame(closed, study.interval);
        hit(R.id.clear);
        assertEquals(Interval.Status.READY, study.interval.status());
        assertFalse(shown(R.id.end));
        assertFalse(shown(R.id.energy));
    }

    @Test
    public void configurationChangeKeepsAReadingAndFinishingClearsIt() {
        hit(R.id.record);
        Interval open = study.interval;
        Configuration config = new Configuration(activity.getResources().getConfiguration());
        config.orientation = Configuration.ORIENTATION_LANDSCAPE;
        controller.configurationChange(config);
        activity = controller.get();
        assertSame(open, study.interval);
        assertEquals(
                activity.getString(R.string.finish),
                activity.<TextView>findViewById(R.id.record).getText());
        activity.finish();
        controller.pause().stop().destroy();
        controller = null;
        assertNull(study.interval);
        assertNull(new Study().interval);
    }

    @Test
    public void systemDeclarationsAreNotConnectionClaims() {
        PackageManager manager = activity.getPackageManager();
        shadowOf(manager).setSystemFeature(PackageManager.FEATURE_WIFI, true);
        shadowOf(manager).setSystemFeature(PackageManager.FEATURE_BLUETOOTH_LE, true);
        shadowOf(manager).setSystemFeature(PackageManager.FEATURE_WIFI_AWARE, false);
        shadowOf(manager).setSystemFeature(PackageManager.FEATURE_WIFI_DIRECT, false);
        hit(R.id.clear);
        assertEquals(activity.getString(R.string.declared), value(R.id.wifi, R.id.state));
        assertEquals(activity.getString(R.string.declared), value(R.id.le, R.id.state));
        assertEquals(activity.getString(R.string.absent), value(R.id.aware, R.id.state));
        assertEquals(activity.getString(R.string.absent), value(R.id.direct, R.id.state));
        activity.feature(R.id.le, R.string.le, null);
        assertEquals(activity.getString(R.string.unknown), value(R.id.le, R.id.state));
    }

    @Test
    public void countsUseLongPropertiesAndSaverMode() {
        BatteryManager battery = activity.getSystemService(BatteryManager.class);
        PowerManager power = activity.getSystemService(PowerManager.class);
        shadowOf(battery)
                .setLongProperty(BatteryManager.BATTERY_PROPERTY_ENERGY_COUNTER, 20_100_000_000L);
        shadowOf(power).setIsPowerSaveMode(true);
        hit(R.id.record);
        assertEquals(Long.valueOf(20_100_000_000L), study.interval.first.remainingNwh);
        assertEquals(Boolean.TRUE, study.interval.first.saver);
        shadowOf(battery)
                .setLongProperty(BatteryManager.BATTERY_PROPERTY_ENERGY_COUNTER, Long.MIN_VALUE);
        shadowOf(power).setIsPowerSaveMode(false);
        hit(R.id.record);
        assertNull(study.interval.last.remainingNwh);
        assertEquals(Boolean.FALSE, study.interval.last.saver);
        assertFalse(shown(R.id.energy));
    }

    @Test
    public void blockedServicesDoNotInventAReadingOrPermission() {
        Context limited =
                new ContextWrapper(activity) {
                    @Override
                    public Object getSystemService(String key) {
                        throw new SecurityException();
                    }

                    @Override
                    public PackageManager getPackageManager() {
                        throw new SecurityException();
                    }
                };
        LocalProperties local = new LocalProperties(limited);
        assertNull(local.feature(PackageManager.FEATURE_BLUETOOTH_LE));
        Interval.Reading now = local.read();
        assertNull(now.saver);
        assertNull(now.remainingNwh);
    }

    @Test
    public void disconnectedIsInsufficientWithoutDischargeStatus() {
        assertEquals(Interval.Source.UNKNOWN, LocalProperties.source(null));
        Intent state = new Intent(Intent.ACTION_BATTERY_CHANGED);
        assertEquals(Interval.Source.UNKNOWN, LocalProperties.source(state));
        state.putExtra(BatteryManager.EXTRA_PLUGGED, 0);
        assertEquals(Interval.Source.UNKNOWN, LocalProperties.source(state));
        state.putExtra(BatteryManager.EXTRA_STATUS, BatteryManager.BATTERY_STATUS_DISCHARGING);
        assertEquals(Interval.Source.BATTERY, LocalProperties.source(state));
        state.putExtra(BatteryManager.EXTRA_PLUGGED, BatteryManager.BATTERY_PLUGGED_USB);
        assertEquals(Interval.Source.EXTERNAL, LocalProperties.source(state));
        state.putExtra(BatteryManager.EXTRA_PLUGGED, 0);
        state.putExtra(BatteryManager.EXTRA_STATUS, BatteryManager.BATTERY_STATUS_CHARGING);
        assertEquals(Interval.Source.UNKNOWN, LocalProperties.source(state));
        state.setAction("test");
        assertEquals(Interval.Source.UNKNOWN, LocalProperties.source(state));
    }

    private void checkLayout(View item) {
        if (item.getVisibility() != View.VISIBLE) return;
        if (item instanceof TextView) {
            TextView label = (TextView) item;
            int width =
                    label.getWidth()
                            - label.getCompoundPaddingLeft()
                            - label.getCompoundPaddingRight();
            if (label instanceof Button)
                assertTrue(label.getHeight() >= 48 && label.getWidth() >= 48);
            assertNotNull(label.getLayout());
            for (int i = 0; i < label.getLineCount(); i++) {
                assertEquals(0, label.getLayout().getEllipsisCount(i));
                assertTrue(
                        label.getText() + " / " + width,
                        label.getLayout().getLineMax(i) <= width + 1);
            }
        }
        if (item instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) item;
            for (int i = 0; i < group.getChildCount(); i++) checkLayout(group.getChildAt(i));
        }
    }

    private void render(String name, int width, int height) throws IOException {
        View page = activity.findViewById(R.id.page);
        page.measure(
                View.MeasureSpec.makeMeasureSpec(width, View.MeasureSpec.EXACTLY),
                View.MeasureSpec.makeMeasureSpec(height, View.MeasureSpec.EXACTLY));
        page.layout(0, 0, width, height);
        checkLayout(page);
        String output = System.getProperty("acpgw.view.dir");
        if (output == null) return;
        Bitmap image = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
        image.eraseColor(activity.getColor(R.color.ground));
        page.draw(new Canvas(image));
        try (FileOutputStream file = new FileOutputStream(new File(output, name + ".png"))) {
            assertTrue(image.compress(Bitmap.CompressFormat.PNG, 100, file));
        } finally {
            image.recycle();
        }
    }

    @Test
    public void smallDifferencesStayNonzeroAndRussianDecimalsAreExact() {
        for (long n : new long[] {1L, 999L, 1_003L, 1_000_007L, 1_000_000_009L}) {
            Interval run =
                    new Interval(reading(0, 55))
                            .record(reading(10, n + 1))
                            .record(reading(1_273, 1));
            activity.show(run);
            String expected =
                    n == 1L
                            ? "1 нВт·ч"
                            : n == 999L
                                    ? "999 нВт·ч"
                                    : n == 1_003L
                                            ? "1,003 мкВт·ч"
                                            : n == 1_000_007L
                                                    ? "1,000007 мВт·ч"
                                                    : "1,000000009 Вт·ч";
            assertEquals(expected, value(R.id.energy, R.id.value));
            assertEquals("1,263 с", value(R.id.duration, R.id.value));
            hit(R.id.units);
            assertEquals(n + " нВт·ч", value(R.id.energy, R.id.value));
            hit(R.id.units);
        }
    }

    private void featuresForExample() {
        PackageManager manager = activity.getPackageManager();
        shadowOf(manager).setSystemFeature(PackageManager.FEATURE_WIFI, true);
        shadowOf(manager).setSystemFeature(PackageManager.FEATURE_BLUETOOTH_LE, true);
        shadowOf(manager).setSystemFeature(PackageManager.FEATURE_WIFI_DIRECT, true);
        shadowOf(manager).setSystemFeature(PackageManager.FEATURE_WIFI_AWARE, false);
        activity.show(new Interval(example().initial));
    }

    private void profileScreen(String locale) throws IOException {
        featuresForExample();
        BluetoothAdapter adapter = activity.getSystemService(BluetoothManager.class).getAdapter();
        shadowOf(adapter).setState(BluetoothAdapter.STATE_ON);
        shadowOf(adapter).setIsMultipleAdvertisementSupported(true);
        shadowOf(adapter).setIsLeExtendedAdvertisingSupported(false);
        assertFalse(shown(R.id.profileLine));
        ArrayDeque<Runnable> tasks = new ArrayDeque<>();
        activity.worker = tasks::add;
        hit(R.id.inspect);
        assertFalse(activity.findViewById(R.id.inspect).isEnabled());
        assertFalse(shown(R.id.profileLine));
        tasks.remove().run();
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue(tasks.isEmpty());
        assertTrue(shown(R.id.adverts));
        TextView summary = activity.findViewById(R.id.profileLine);
        assertTrue(summary.isTextSelectable());
        assertFalse(summary.isSaveEnabled());
        assertEquals(View.IMPORTANT_FOR_AUTOFILL_NO, summary.getImportantForAutofill());
        assertEquals(
                View.IMPORTANT_FOR_CONTENT_CAPTURE_NO, summary.getImportantForContentCapture());
        assertEquals("ACP-RADIO1 37 yes yes yes no on yes no", summary.getText().toString());
        assertEquals(activity.getString(R.string.absent), value(R.id.extended, R.id.state));
        render("profile-" + locale, 390, 1250);
        assertTrue(summary.getLayout().getLineWidth(1) > summary.getWidth() / 3f);
        shadowOf(adapter).setState(BluetoothAdapter.STATE_TURNING_OFF);
        hit(R.id.inspect);
        assertEquals(0, summary.length());
        tasks.remove().run();
        shadowOf(Looper.getMainLooper()).idle();
        assertFalse(shown(R.id.adverts));
        assertEquals(
                "ACP-RADIO1 37 yes yes yes no changing unknown unknown",
                summary.getText().toString());
        shadowOf(adapter).setState(BluetoothAdapter.STATE_OFF);
        hit(R.id.inspect);
        tasks.remove().run();
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue(summary.getText().toString().endsWith(" off unknown unknown"));
        assertFalse(shown(R.id.adverts));
        hit(R.id.dismissProfile);
        assertFalse(shown(R.id.profileLine));
        assertEquals(0, summary.length());
    }

    @Test
    public void radioProfileRussian() throws IOException {
        profileScreen("ru");
    }

    @Test
    @Config(qualifiers = "en-rUS-w390dp-h844dp-mdpi")
    public void radioProfileEnglish() throws IOException {
        profileScreen("en");
    }

    @Test
    @Config(sdk = {29, 35})
    public void radioProfileGatesByPlatform() {
        featuresForExample();
        BluetoothAdapter adapter = activity.getSystemService(BluetoothManager.class).getAdapter();
        shadowOf(adapter).setState(BluetoothAdapter.STATE_ON);
        shadowOf(adapter).setIsMultipleAdvertisementSupported(true);
        RadioProfile facts = new LocalProperties(activity).profile();
        assertEquals(
                Build.VERSION.SDK_INT >= 31 ? RadioProfile.Power.ON : RadioProfile.Power.UNKNOWN,
                facts.power);
    }

    @Test
    public void noCallbackOrSelectableTextAfterPauseStartAndReset() {
        featuresForExample();
        TextView line = activity.findViewById(R.id.profileLine);
        ArrayDeque<Runnable> jobs = new ArrayDeque<>();
        activity.worker = jobs::add;
        assertTrue(jobs.isEmpty());
        hit(R.id.inspect);
        controller.pause();
        controller.resume();
        jobs.remove().run();
        shadowOf(Looper.getMainLooper()).idle();
        assertEquals(0, line.length());
        assertFalse(shown(R.id.profilePanel));
        hit(R.id.inspect);
        hit(R.id.record);
        jobs.remove().run();
        shadowOf(Looper.getMainLooper()).idle();
        assertEquals(0, line.length());
        assertFalse(shown(R.id.inspect));
        assertFalse(shown(R.id.profilePanel));
        hit(R.id.clear);
        hit(R.id.inspect);
        jobs.remove().run();
        shadowOf(Looper.getMainLooper()).idle();
        assertTrue(shown(R.id.profileLine));
        hit(R.id.clear);
        assertFalse(shown(R.id.profileLine));
        assertEquals(0, line.length());
        assertTrue(jobs.isEmpty());
    }

    @Test
    public void failedProfileNeverExposesInternalErrorOrAnEarlierLine() {
        featuresForExample();
        activity.profile(new LocalProperties(activity).profile());
        assertTrue(shown(R.id.profileLine));
        activity.worker =
                job -> {
                    throw new IllegalStateException("PRIVATE");
                };
        hit(R.id.inspect);
        assertTrue(shown(R.id.profilePanel));
        assertFalse(shown(R.id.profileLine));
        assertEquals(0, activity.<TextView>findViewById(R.id.profileLine).length());
        assertEquals(
                activity.getString(R.string.unavailable_profile),
                activity.<TextView>findViewById(R.id.power).getText().toString());
    }

    private void exampleScreens(String language) throws IOException {
        activity.feature(R.id.wifi, R.string.wifi, true);
        activity.feature(R.id.direct, R.string.direct, true);
        activity.feature(R.id.le, R.string.le, true);
        activity.feature(R.id.aware, R.string.aware, false);
        Interval demo = example();
        activity.show(new Interval(demo.initial));
        render("ready-" + language, 390, 844);
        activity.show(demo);
        assertEquals(activity.getString(R.string.mwh, "60"), value(R.id.energy, R.id.value));
        assertEquals(activity.getString(R.string.mins, 5L, "0"), value(R.id.duration, R.id.value));
        render("finished-" + language, 390, 970);
        hit(R.id.units);
        assertSame(demo, study.interval);
        assertEquals(activity.getString(R.string.nwh, 60_000_000L), value(R.id.energy, R.id.value));
        assertEquals(activity.getString(R.string.ms, 300_000L), value(R.id.duration, R.id.value));
        assertFalse(shown(R.id.record));
        TextView transfer = activity.findViewById(R.id.transfer);
        assertTrue(shown(R.id.transfer));
        assertTrue(transfer.isTextSelectable());
        assertFalse(transfer.isSaveEnabled());
        assertEquals(View.IMPORTANT_FOR_AUTOFILL_NO, transfer.getImportantForAutofill());
        if (Build.VERSION.SDK_INT >= 30) {
            assertEquals(
                    View.IMPORTANT_FOR_CONTENT_CAPTURE_NO,
                    transfer.getImportantForContentCapture());
        }
        assertEquals(
                "ACP-NWH1 20000000000 19940000000 300000 60000000 0",
                transfer.getText().toString());
        render("raw-" + language, 390, 1140);
        hit(R.id.units);
        assertFalse(shown(R.id.transfer));
        assertEquals(0, transfer.length());
        assertEquals(activity.getString(R.string.mwh, "60"), value(R.id.energy, R.id.value));
    }

    @Test
    public void screensRussian() throws IOException {
        assertEquals("Есть", activity.getString(R.string.declared));
        exampleScreens("ru");
    }

    @Test
    @Config(sdk = 29, qualifiers = "en-rUS-w390dp-h844dp-mdpi")
    public void screensEnglish() throws IOException {
        assertEquals("Listed", activity.getString(R.string.declared));
        exampleScreens("en");
    }

    @Test
    @Config(sdk = 35, qualifiers = "ru-rRU-w320dp-h760dp-mdpi")
    public void largeTypeAndUnavailableReadingsRemainDistinct() throws IOException {
        RuntimeEnvironment.setFontScale(1.6f);
        try {
            controller.recreate();
            activity = controller.get();
            featuresForExample();
            BluetoothAdapter adapter =
                    activity.getSystemService(BluetoothManager.class).getAdapter();
            shadowOf(adapter).setState(BluetoothAdapter.STATE_ON);
            activity.profile(new LocalProperties(activity).profile());
            render("large-profile", 320, 2600);
            for (int id : new int[] {R.id.multiple, R.id.extended}) {
                View row = activity.findViewById(id);
                TextView title = row.findViewById(R.id.label);
                TextView value = row.findViewById(R.id.state);
                assertTrue(value.getTop() >= title.getBottom());
                assertTrue(title.getLineCount() <= 2);
            }
            activity.show(example());
            render("large", 320, 1900);
            hit(R.id.units);
            render("large-transfer", 320, 2300);
            hit(R.id.clear);
            assertFalse(shown(R.id.transfer));
            assertEquals(0, activity.<TextView>findViewById(R.id.transfer).length());
            Interval noEnergy =
                    new Interval(reading(0, -1)).record(reading(10, -1)).record(reading(330, -1));
            activity.show(noEnergy);
            assertTrue(shown(R.id.duration));
            assertFalse(shown(R.id.energy));
            assertEquals(activity.getString(R.string.unknown), value(R.id.end, R.id.value));
            render("unavailable", 320, 1780);
        } finally {
            RuntimeEnvironment.setFontScale(1f);
        }
    }

    @Test
    public void interruptedOrInvalidSamplesDoNotLeaveOldEnergyVisible() {
        study.raw = true;
        Interval first = new Interval(reading(0, 500)).record(reading(10, 500));
        for (Interval.Reading end :
                new Interval.Reading[] {
                    reading(1, 100),
                    reading(33, -1),
                    reading(40, 550),
                    reading(45, 500),
                    new Interval.Reading(21, 101, Interval.Source.EXTERNAL, false),
                    new Interval.Reading(22, 102, Interval.Source.UNKNOWN, false),
                    new Interval.Reading(23, 103, Interval.Source.BATTERY, null),
                    new Interval.Reading(24, 104, Interval.Source.BATTERY, true)
                }) {
            activity.show(example());
            assertTrue(shown(R.id.energy));
            assertTrue(shown(R.id.transfer));
            activity.show(first.record(end));
            assertFalse(shown(R.id.transfer));
            assertEquals(0, activity.<TextView>findViewById(R.id.transfer).length());
            assertFalse(shown(R.id.energy));
            assertTrue(activity.<TextView>findViewById(R.id.note).length() > 0);
        }
    }
}
