package io.github.lujker.acpgw.radiostudy;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.BatteryManager;
import android.os.Build;
import android.os.PowerManager;
import android.os.SystemClock;

/** Read declarations and instantaneous device-wide readings. No subscriptions. */
final class LocalProperties {
    private final Context host;

    LocalProperties(Context host) {
        this.host = host;
    }

    Boolean feature(String key) {
        try {
            return host.getPackageManager().hasSystemFeature(key);
        } catch (RuntimeException unavailable) {
            return null;
        }
    }

    RadioProfile profile() {
        return new RadioProfile(
                Build.VERSION.SDK_INT,
                feature(PackageManager.FEATURE_WIFI),
                feature(PackageManager.FEATURE_BLUETOOTH_LE),
                feature(PackageManager.FEATURE_WIFI_DIRECT),
                feature(PackageManager.FEATURE_WIFI_AWARE),
                this::adapter);
    }

    private RadioProfile.Adapter adapter() {
        BluetoothManager service = host.getSystemService(BluetoothManager.class);
        BluetoothAdapter local = service == null ? null : service.getAdapter();
        if (local == null) return null;
        return new RadioProfile.Adapter() {
            @Override
            public RadioProfile.Power state() {
                switch (local.getState()) {
                    case BluetoothAdapter.STATE_ON:
                        return RadioProfile.Power.ON;
                    case BluetoothAdapter.STATE_OFF:
                        return RadioProfile.Power.OFF;
                    case BluetoothAdapter.STATE_TURNING_OFF:
                    case BluetoothAdapter.STATE_TURNING_ON:
                        return RadioProfile.Power.CHANGING;
                    default:
                        return RadioProfile.Power.UNKNOWN;
                }
            }

            @Override
            public boolean multiple() {
                return local.isMultipleAdvertisementSupported();
            }

            @Override
            public boolean extended() {
                return local.isLeExtendedAdvertisingSupported();
            }
        };
    }

    private Boolean saver() {
        try {
            PowerManager power = host.getSystemService(PowerManager.class);
            return power == null ? null : power.isPowerSaveMode();
        } catch (RuntimeException unavailable) {
            return null;
        }
    }

    private long energy() {
        try {
            BatteryManager battery = host.getSystemService(BatteryManager.class);
            if (battery != null)
                return battery.getLongProperty(BatteryManager.BATTERY_PROPERTY_ENERGY_COUNTER);
        } catch (RuntimeException unavailable) {
            return Long.MIN_VALUE;
        }
        return Long.MIN_VALUE;
    }

    static Interval.Source source(Intent state) {
        if (state == null || !Intent.ACTION_BATTERY_CHANGED.equals(state.getAction()))
            return Interval.Source.UNKNOWN;
        int connected = state.getIntExtra(BatteryManager.EXTRA_PLUGGED, -1);
        int status = state.getIntExtra(BatteryManager.EXTRA_STATUS, -1);
        if (connected > 0) return Interval.Source.EXTERNAL;
        if (connected == 0 && status == BatteryManager.BATTERY_STATUS_DISCHARGING)
            return Interval.Source.BATTERY;
        return Interval.Source.UNKNOWN;
    }

    private Interval.Source power() {
        try {
            // A null receiver only reads the last sticky system broadcast.
            return source(
                    host.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED)));
        } catch (RuntimeException unavailable) {
            return Interval.Source.UNKNOWN;
        }
    }

    Interval.Reading read() {
        return new Interval.Reading(SystemClock.elapsedRealtime(), energy(), power(), saver());
    }
}
