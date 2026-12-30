package io.github.lujker.acpgw.radiostudy;

import android.app.Activity;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.graphics.Insets;
import android.os.Build;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.math.BigDecimal;
import java.text.NumberFormat;
import java.util.concurrent.Executor;
import java.util.function.Consumer;

/** Display local declarations and a manual, in-memory comparison of two readings. */
public final class RadioActivity extends Activity {
    private LocalProperties properties;
    private Study study;
    private boolean foreground;
    private final Consumer<RadioProfile> receiver = this::profile;
    Executor worker = task -> new Thread(task, "local-radio-properties").start();

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(R.layout.meter);
        if (Build.VERSION.SDK_INT >= 30) {
            text(R.id.transfer)
                    .setImportantForContentCapture(View.IMPORTANT_FOR_CONTENT_CAPTURE_NO);
            text(R.id.profileLine)
                    .setImportantForContentCapture(View.IMPORTANT_FOR_CONTENT_CAPTURE_NO);
        }
        View page = findViewById(R.id.page);
        if (Build.VERSION.SDK_INT >= 35) {
            page.setOnApplyWindowInsetsListener(
                    (view, info) -> {
                        Insets insets =
                                info.getInsets(
                                        WindowInsets.Type.systemBars()
                                                | WindowInsets.Type.displayCutout());
                        view.setPadding(insets.left, insets.top, insets.right, insets.bottom);
                        return info;
                    });
        }
        if (getResources().getConfiguration().screenWidthDp >= 600) {
            View body = findViewById(R.id.body);
            body.getLayoutParams().width =
                    Math.round(560 * getResources().getDisplayMetrics().density);
        }
        fitFeatures(getResources().getConfiguration());
        study = (Study) getApplication();
        properties = new LocalProperties(this);
        if (study.interval == null) study.interval = new Interval(properties.read());

        text(R.id.study).setText(getString(R.string.study, Build.VERSION.SDK_INT));
        findViewById(R.id.inspect).setOnClickListener(v -> inspect());
        findViewById(R.id.dismissProfile).setOnClickListener(v -> hideProfile());
        findViewById(R.id.record)
                .setOnClickListener(
                        v -> {
                            if (study.interval.last == null)
                                show(study.interval.record(properties.read()));
                        });
        findViewById(R.id.units)
                .setOnClickListener(
                        v -> {
                            study.raw = !study.raw;
                            show(study.interval);
                        });
        findViewById(R.id.clear)
                .setOnClickListener(
                        v -> {
                            hideProfile();
                            features();
                            show(new Interval(properties.read()));
                        });
        features();
        show(study.interval);
    }

    @Override
    protected void onResume() {
        super.onResume();
        foreground = true;
    }

    @Override
    protected void onPause() {
        foreground = false;
        hideProfile();
        super.onPause();
    }

    private void hideProfile() {
        study.probe.forget(receiver);
        text(R.id.profileLine).setText("");
        findViewById(R.id.profilePanel).setVisibility(View.GONE);
        text(R.id.inspect).setEnabled(true);
        text(R.id.inspect).setText(R.string.inspect);
    }

    private void inspect() {
        if (!foreground || study.interval.first != null || !text(R.id.inspect).isEnabled()) return;
        hideProfile();
        text(R.id.inspect).setEnabled(false);
        text(R.id.inspect).setText(R.string.loading);
        if (!study.probe.start(
                worker, getMainExecutor(), new LocalProperties(study)::profile, receiver)) {
            profile(null);
        }
    }

    void profile(RadioProfile row) {
        if (!foreground || study.interval.first != null) return;
        boolean powered = row != null && row.power == RadioProfile.Power.ON;
        text(R.id.inspect).setEnabled(true);
        text(R.id.inspect).setText(R.string.repeat_profile);
        findViewById(R.id.adverts).setVisibility(powered ? View.VISIBLE : View.GONE);
        int visibility = row == null ? View.GONE : View.VISIBLE;
        text(R.id.profileLine).setVisibility(visibility);
        text(R.id.copyProfile).setVisibility(visibility);
        text(R.id.profileLine).setText(row == null ? "" : row.line());
        findViewById(R.id.profilePanel).setVisibility(View.VISIBLE);
        if (row == null) {
            profileMessage(R.string.unavailable_profile, R.string.try_again);
            return;
        }
        feature(R.id.wifi, R.string.wifi, row.wifi);
        feature(R.id.le, R.string.le, row.ble);
        feature(R.id.direct, R.string.direct, row.direct);
        feature(R.id.aware, R.string.aware, row.aware);
        switch (row.power) {
            case ON:
                feature(R.id.multiple, R.string.multiple, row.multiple);
                feature(R.id.extended, R.string.extended, row.extended);
                profileMessage(R.string.bt_on, R.string.hint_on);
                break;
            case OFF:
                profileMessage(R.string.bt_off, R.string.hint_off);
                break;
            case CHANGING:
                profileMessage(R.string.bt_changing, R.string.hint_change);
                break;
            case UNKNOWN:
                profileMessage(
                        R.string.bt_unknown,
                        row.api < 31 ? R.string.hint_older : R.string.hint_unknown);
                break;
        }
    }

    private void profileMessage(int title, int hint) {
        text(R.id.power).setText(title);
        text(R.id.explain).setText(hint);
    }

    private TextView text(int id) {
        return findViewById(id);
    }

    private void fitFeatures(Configuration screen) {
        // Leave room for complete words in both columns after page and card padding.
        if (Math.min(screen.screenWidthDp, 560) - 72 >= 248 * screen.fontScale) return;
        for (int id :
                new int[] {
                    R.id.wifi, R.id.le, R.id.direct, R.id.aware, R.id.multiple, R.id.extended
                }) {
            LinearLayout row = findViewById(id);
            row.setOrientation(LinearLayout.VERTICAL);
            for (int label : new int[] {R.id.label, R.id.state}) {
                TextView text = row.findViewById(label);
                LinearLayout.LayoutParams size = (LinearLayout.LayoutParams) text.getLayoutParams();
                size.width = LinearLayout.LayoutParams.MATCH_PARENT;
                size.weight = 0;
                text.setGravity(Gravity.START);
                text.setPadding(
                        0,
                        label == R.id.label ? text.getPaddingTop() : 0,
                        0,
                        label == R.id.state ? text.getPaddingBottom() : 0);
            }
        }
    }

    private void features() {
        feature(R.id.wifi, R.string.wifi, properties.feature(PackageManager.FEATURE_WIFI));
        feature(R.id.le, R.string.le, properties.feature(PackageManager.FEATURE_BLUETOOTH_LE));
        feature(
                R.id.direct,
                R.string.direct,
                properties.feature(PackageManager.FEATURE_WIFI_DIRECT));
        feature(R.id.aware, R.string.aware, properties.feature(PackageManager.FEATURE_WIFI_AWARE));
    }

    void feature(int root, int name, Boolean available) {
        View row = findViewById(root);
        row.<TextView>findViewById(R.id.label).setText(name);
        TextView state = row.findViewById(R.id.state);
        state.setText(
                available == null
                        ? R.string.unknown
                        : available ? R.string.declared : R.string.absent);
        state.setTextColor(
                getColor(
                        available == null
                                ? R.color.warm
                                : available ? R.color.sea : R.color.slate));
    }

    private String scaled(long amount, int scale) {
        NumberFormat format =
                NumberFormat.getNumberInstance(
                        getResources().getConfiguration().getLocales().get(0));
        format.setGroupingUsed(false);
        format.setMaximumFractionDigits(scale);
        return format.format(BigDecimal.valueOf(amount, scale));
    }

    private String format(int units, Long amount) {
        if (amount == null) return getString(R.string.unknown);
        if (study.raw || amount < 1000) return getString(units, amount);
        if (units == R.string.ms) {
            String seconds = scaled(amount % 60_000, 3);
            return amount < 60_000
                    ? getString(R.string.seconds, seconds)
                    : getString(R.string.mins, amount / 60_000, seconds);
        }
        if (amount < 1_000_000) return getString(R.string.uwh, scaled(amount, 3));
        if (amount < 1_000_000_000) return getString(R.string.mwh, scaled(amount, 6));
        return getString(R.string.wh, scaled(amount, 9));
    }

    private void point(int root, int label, Long amount, int units, String detail) {
        View row = findViewById(root);
        row.setVisibility(View.VISIBLE);
        row.<TextView>findViewById(R.id.caption).setText(label);
        TextView value = row.findViewById(R.id.value);
        value.setText(format(units, amount));
        value.setTextColor(getColor(root == R.id.energy ? R.color.sea : R.color.ink));
        TextView state = row.findViewById(R.id.condition);
        state.setVisibility(detail == null ? View.GONE : View.VISIBLE);
        state.setText(detail);
    }

    private void level(int root, int label, Interval.Reading reading) {
        int power =
                reading.source == Interval.Source.EXTERNAL
                        ? R.string.external
                        : reading.source == Interval.Source.BATTERY
                                ? R.string.battery
                                : R.string.unverified;
        int saver =
                reading.saver == null
                        ? R.string.saver_unknown
                        : reading.saver ? R.string.economy : R.string.regular;
        point(
                root,
                label,
                reading.remainingNwh,
                R.string.nwh,
                getString(R.string.conditions, getString(power), getString(saver)));
    }

    private static int message(Interval interval) {
        switch (interval.status()) {
            case READY:
                if (interval.initial.source == Interval.Source.EXTERNAL)
                    return R.string.external_power;
                if (interval.initial.remainingNwh == null) return R.string.initial_missing;
                if (interval.initial.source != Interval.Source.BATTERY)
                    return R.string.unknown_power;
                if (interval.initial.saver == null) return R.string.unknown_mode;
                return R.string.ready;
            case OPEN:
                return R.string.open;
            case MEASURED:
                return R.string.measured;
            case INVALID_TIME:
                return R.string.invalid_time;
            case EXTERNAL_POWER:
                return R.string.external_power;
            case UNKNOWN_POWER:
                return R.string.unknown_power;
            case NO_COUNTER:
                return R.string.no_counter;
            case UNKNOWN_MODE:
                return R.string.unknown_mode;
            case MODE_CHANGED:
                return R.string.mode_changed;
            case COUNTER_INCREASED:
                return R.string.counter_increased;
            case UNRESOLVED:
                return R.string.unresolved;
        }
        throw new AssertionError();
    }

    void show(Interval interval) {
        study.interval = interval;
        boolean ready = interval.first == null;
        if (!ready) hideProfile();
        findViewById(R.id.inspect).setVisibility(ready ? View.VISIBLE : View.GONE);
        String line = study.raw ? interval.meterLine() : null;
        text(R.id.transfer).setText(line == null ? "" : line);
        findViewById(R.id.transferPanel).setVisibility(line == null ? View.GONE : View.VISIBLE);
        text(R.id.note).setText(message(interval));
        text(R.id.record).setText(ready ? R.string.start : R.string.finish);
        text(R.id.record).setVisibility(interval.last == null ? View.VISIBLE : View.GONE);
        text(R.id.clear).setText(ready ? R.string.refresh : R.string.reset);
        text(R.id.units).setText(study.raw ? R.string.normal : R.string.raw);
        boolean hasValue =
                (ready ? interval.initial : interval.first).remainingNwh != null
                        || (interval.last != null
                                && (interval.last.remainingNwh != null
                                        || interval.durationMs() != null));
        text(R.id.units).setVisibility(hasValue ? View.VISIBLE : View.GONE);
        level(
                R.id.begin,
                ready ? R.string.level : R.string.begin_level,
                ready ? interval.initial : interval.first);
        for (int id : new int[] {R.id.end, R.id.rule, R.id.duration, R.id.energy})
            findViewById(id).setVisibility(View.GONE);
        if (interval.last != null) {
            level(R.id.end, R.string.end_level, interval.last);
            findViewById(R.id.rule).setVisibility(View.VISIBLE);
            point(R.id.duration, R.string.elapsed, interval.durationMs(), R.string.ms, null);
            Long used = interval.usedNwh();
            if (used != null) point(R.id.energy, R.string.change, used, R.string.nwh, null);
        }
    }

    @Override
    protected void onDestroy() {
        if (isFinishing() && study != null) {
            study.interval = null;
            study.raw = false;
        }
        super.onDestroy();
    }
}
