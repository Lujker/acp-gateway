package io.github.lujker.acpgw.radiostudy;

import android.app.Application;

/** Survive configuration changes, never process death. No service or saved session. */
public final class Study extends Application {
    Interval interval;
    boolean raw;
}
