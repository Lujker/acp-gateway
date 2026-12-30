package io.github.lujker.acpgw.lan;

import android.app.Activity;
import android.net.ConnectivityManager;
import android.os.Handler;
import android.os.Looper;

import java.io.Closeable;
import java.io.IOException;

/** The only part of the UI that can open a connection. Activated after pairing. */
final class ReportPage implements Closeable {
    private final Activity host;
    private final Panel panel;
    private final ForegroundWork worker;
    private final Confirmation confirmation;
    private final ReportController controller;
    private final Runnable storageFailure;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final Runnable tick = this::tick;
    private WifiLinks wifi;
    private boolean stopped;

    ReportPage(
            Activity host,
            Panel panel,
            ForegroundWork worker,
            Confirmation confirmation,
            ReportController controller,
            Runnable storageFailure) {
        this.host = host;
        this.panel = panel;
        this.worker = worker;
        this.confirmation = confirmation;
        this.controller = controller;
        this.storageFailure = storageFailure;
    }

    PhoneStore.Profile profile() {
        return controller.profile();
    }

    void open(boolean choose) {
        wifi =
                new WifiLinks(
                        host.getSystemService(ConnectivityManager.class),
                        profile().pc.lan,
                        this::changed);
        try {
            wifi.start();
        } catch (IOException unavailable) {
            wifi.close();
            wifi = null;
        }
        render(choose);
    }

    @Override
    public void close() {
        ui.removeCallbacks(tick);
        confirmation.dismiss();
        controller.close();
        if (wifi != null) wifi.close();
        wifi = null;
    }

    private void changed() {
        confirmation.dismiss();
        controller.pause();
        panel.connection(wifi.state());
        if (!worker.busy()) panel.tick(controller);
    }

    private void render(boolean choose) {
        ui.removeCallbacks(tick);
        PhoneStore.Profile profile = profile();
        if (profile.last == null || (choose && !profile.needsCheck)) {
            controller.pause();
            panel.choose(profile);
        } else {
            panel.report(controller);
            schedule();
        }
        panel.connection(wifi == null ? null : wifi.state());
    }

    // Once the UI shows minutes (and has no active countdown), update on a minute boundary.
    // Unknown age still gets a bounded refresh if the user corrects a bad system clock.
    static long delay(long age, long remaining) {
        if (remaining > 0 || (age >= 0 && age < 60)) return 1000;
        return age < 0 ? 60_000 : (60 - age % 60) * 1000;
    }

    private void schedule() {
        ui.postDelayed(tick, delay(controller.age(), controller.seconds()));
    }

    // Display only. The controller checks the clock again at consent and just before a write.
    private void tick() {
        panel.tick(controller);
        if (confirmation.showing() && controller.seconds() == 0) confirmation.dismiss();
        schedule();
    }

    boolean back() {
        if (worker.busy()) {
            stop();
            return true;
        }
        if (!panel.at(R.layout.choose) || profile().last == null) return false;
        render(false);
        return true;
    }

    void stop() {
        stopped = true;
        controller.pause();
    }

    void tap(int id) {
        if (id == R.id.choose_other) render(true);
        else if (id == R.id.back_report) render(false);
        else if (id == R.id.open) read(panel.value(R.id.task_id));
        else if (id == R.id.refresh) read(profile().last.task);
        else if (id == R.id.op_run) ask(Report.Op.RUN, R.string.run_body, R.string.confirm_run);
        else if (id == R.id.op_ask) ask(Report.Op.ASK, R.string.ask_body, R.string.confirm_ask);
        else if (id == R.id.op_cancel)
            ask(Report.Op.CANCEL, R.string.cancel_body, R.string.confirm_cancel);
    }

    private WifiRoute route() throws IOException {
        if (wifi == null) throw WifiLinks.unavailable();
        return wifi.route();
    }

    private void read(String id) {
        if (!profile().mayRead(id)) {
            panel.notice(R.string.bad_task, true);
            return;
        }
        try {
            contact(controller.read(id, route()));
        } catch (IOException | RuntimeException unavailable) {
            refused(R.string.connect_error);
        }
    }

    private void ask(Report.Op op, int description, int label) {
        Report seen = controller.live();
        if (!controller.allows(op, seen)) {
            refused(R.string.action_error);
            return;
        }
        String title = host.getString(R.string.confirm_title, profile().pc.name);
        String message =
                host.getString(description)
                        + "\n\n"
                        + host.getString(R.string.report_id)
                        + "\n"
                        + seen.task;
        confirmation.ask(
                title,
                message,
                label,
                () -> {
                    try {
                        contact(controller.action(op, seen, route()));
                    } catch (IOException | RuntimeException denied) {
                        refused(R.string.action_error);
                    }
                });
    }

    private void refused(int notice) {
        controller.pause();
        panel.tick(controller);
        panel.notice(notice, true);
    }

    private void contact(ReportController.Job job) {
        stopped = false;
        ui.removeCallbacks(tick);
        panel.tick(controller);
        panel.busy(true, true);
        worker.submit(
                store -> {
                    job.execute();
                    return null;
                },
                unused -> result(true),
                () -> result(false));
    }

    private void result(boolean verified) {
        if (controller.reopenRequired() || controller.busy()) {
            storageFailure.run();
            return;
        }
        if (!verified && panel.at(R.layout.choose)) {
            // Keep the user's ID editable. A previous report may belong to a different task.
            panel.busy(false, false);
        } else render(false);
        if (stopped) panel.notice(R.string.cancelled_link, false);
        else if (!verified && !profile().needsCheck) panel.notice(R.string.connect_error, true);
    }
}
