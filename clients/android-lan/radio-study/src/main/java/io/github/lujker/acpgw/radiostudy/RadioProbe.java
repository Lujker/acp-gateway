package io.github.lujker.acpgw.radiostudy;

import java.util.concurrent.Executor;
import java.util.function.Consumer;
import java.util.function.Supplier;

/** Owned by the application. Only the UI thread manages the request and its recipient. */
final class RadioProbe {
    private boolean running;
    private Consumer<RadioProfile> recipient;

    boolean start(
            Executor worker,
            Executor ui,
            Supplier<RadioProfile> read,
            Consumer<RadioProfile> show) {
        if (running) return false;
        running = true;
        recipient = show;
        try {
            // The worker needs only the application context. Never capture the activity here.
            worker.execute(
                    () -> {
                        RadioProfile result = attempt(read);
                        ui.execute(() -> deliver(result));
                    });
            return true;
        } catch (RuntimeException unavailable) {
            running = false;
            recipient = null;
            return false;
        }
    }

    private static RadioProfile attempt(Supplier<RadioProfile> read) {
        try {
            return read.get();
        } catch (RuntimeException unavailable) {
            return null;
        }
    }

    private void deliver(RadioProfile result) {
        Consumer<RadioProfile> target = recipient;
        running = false;
        recipient = null;
        if (target != null) target.accept(result);
    }

    void forget(Consumer<RadioProfile> owner) {
        if (recipient == owner) recipient = null;
    }
}
