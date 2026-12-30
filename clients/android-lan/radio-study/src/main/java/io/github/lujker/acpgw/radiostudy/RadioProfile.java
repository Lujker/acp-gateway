package io.github.lujker.acpgw.radiostudy;

import java.util.function.BooleanSupplier;
import java.util.function.Supplier;

/** A single local observation. No device addresses, names or GATT conclusions. */
final class RadioProfile {
    enum Power {
        ON("on"),
        OFF("off"),
        CHANGING("changing"),
        UNKNOWN("unknown");

        final String word;

        Power(String word) {
            this.word = word;
        }
    }

    interface Adapter {
        Power state();

        boolean multiple();

        boolean extended();
    }

    final int api;
    final Boolean wifi;
    final Boolean ble;
    final Boolean direct;
    final Boolean aware;
    final Power power;
    final Boolean multiple;
    final Boolean extended;

    RadioProfile(
            int api,
            Boolean wifi,
            Boolean ble,
            Boolean direct,
            Boolean aware,
            Supplier<Adapter> source) {
        this.api = api;
        this.wifi = wifi;
        this.ble = ble;
        this.direct = direct;
        this.aware = aware;

        Power observed = Power.UNKNOWN;
        Boolean multi = null;
        Boolean extra = null;
        // The lab declares no permissions, including the legacy Bluetooth permission.
        if (api >= 31 && Boolean.TRUE.equals(ble)) {
            try {
                Adapter adapter = source.get();
                if (adapter != null) {
                    observed = adapter.state();
                    if (observed == Power.ON) {
                        multi = capability(adapter::multiple);
                        extra = capability(adapter::extended);
                        Power after = adapter.state();
                        if (after != Power.ON)
                            observed = after == Power.UNKNOWN ? after : Power.CHANGING;
                    }
                }
            } catch (RuntimeException unavailable) {
                observed = Power.UNKNOWN;
            }
        }
        power = observed;
        multiple = power == Power.ON ? multi : null;
        extended = power == Power.ON ? extra : null;
    }

    private static Boolean capability(BooleanSupplier query) {
        try {
            return query.getAsBoolean();
        } catch (RuntimeException unavailable) {
            return null;
        }
    }

    private static String flag(Boolean value) {
        return value == null ? "unknown" : value ? "yes" : "no";
    }

    String line() {
        return String.join(
                " ",
                "ACP-RADIO1",
                Integer.toString(api),
                flag(wifi),
                flag(ble),
                flag(direct),
                flag(aware),
                power.word,
                flag(multiple),
                flag(extended));
    }
}
