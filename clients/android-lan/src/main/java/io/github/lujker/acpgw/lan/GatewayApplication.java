package io.github.lujker.acpgw.lan;

import android.app.Application;
import android.os.Process;
import android.os.SystemClock;

import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/** One process-wide writer also serializes work across configuration and activity changes. */
public class GatewayApplication extends Application {
    private final ThreadPoolExecutor worker =
            new ThreadPoolExecutor(
                    0,
                    1,
                    20,
                    TimeUnit.SECONDS,
                    new ArrayBlockingQueue<>(4),
                    job -> {
                        Thread thread =
                                new Thread(
                                        () -> {
                                            Process.setThreadPriority(
                                                    Process.THREAD_PRIORITY_BACKGROUND);
                                            job.run();
                                        },
                                        "acp-lan");
                        thread.setDaemon(true);
                        return thread;
                    });
    private PhoneStore vault;

    void execute(Runnable job) {
        worker.execute(job);
    }

    // Worker only. Even locating the app directory may touch the disk.
    PhoneStore store() {
        if (vault == null)
            vault =
                    new PhoneStore(
                            new AndroidKeys(), AndroidDirectory.journal(getNoBackupFilesDir()));
        return vault;
    }

    // Only after the worker posted a successfully opened profile to the main looper.
    ReportController controller(PhoneStore.Profile profile) {
        return new ReportController(
                vault, profile, SystemClock::elapsedRealtime, System::currentTimeMillis);
    }
}
