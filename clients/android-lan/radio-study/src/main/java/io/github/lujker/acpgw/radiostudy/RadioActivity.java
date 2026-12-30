package io.github.lujker.acpgw.radiostudy;

import android.app.Activity;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;
import android.widget.TextView;

import java.math.BigDecimal;
import java.text.NumberFormat;

/** Display local declarations and a manual, in-memory comparison of two readings. */
public final class RadioActivity extends Activity {
    private LocalProperties properties;
    private Study study;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(R.layout.meter);
        if (Build.VERSION.SDK_INT >= 30) {
            text(R.id.transfer)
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
        study = (Study) getApplication();
        properties = new LocalProperties(this);
        if (study.interval == null) study.interval = new Interval(properties.read());

        text(R.id.study).setText(getString(R.string.study, Build.VERSION.SDK_INT));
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
                            features();
                            show(new Interval(properties.read()));
                        });
        features();
        show(study.interval);
    }

    private TextView text(int id) {
        return findViewById(id);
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
