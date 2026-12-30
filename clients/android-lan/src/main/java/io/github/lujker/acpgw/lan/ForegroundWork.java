package io.github.lujker.acpgw.lan;

import android.os.Handler;
import android.os.Looper;

import java.io.IOException;
import java.util.concurrent.RejectedExecutionException;
import java.util.function.Consumer;

/** At most one reservation per screen. Results for a previous screen are discarded. */
final class ForegroundWork {
    interface Operation<T> {
        T run(PhoneStore store) throws IOException;
    }

    private final GatewayApplication app;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private volatile Object active;

    ForegroundWork(GatewayApplication app) {
        this.app = app;
    }

    boolean busy() {
        return active != null;
    }

    void abandon() {
        active = null;
    }

    <T> void submit(Operation<T> work, Consumer<T> success, Runnable failure) {
        if (busy()) throw new IllegalStateException("Screen already busy");
        Object ticket = new Object();
        active = ticket;
        try {
            app.execute(
                    () -> {
                        if (active != ticket) return;
                        try {
                            T value = work.run(app.store());
                            ui.post(
                                    () -> {
                                        if (active != ticket) {
                                            if (value instanceof PairOffer)
                                                ((PairOffer) value).close();
                                            return;
                                        }
                                        active = null;
                                        success.accept(value);
                                    });
                        } catch (IOException | RuntimeException error) {
                            ui.post(
                                    () -> {
                                        if (active == ticket) {
                                            active = null;
                                            failure.run();
                                        }
                                    });
                        }
                    });
        } catch (RejectedExecutionException full) {
            active = null;
            failure.run();
        }
    }
}
