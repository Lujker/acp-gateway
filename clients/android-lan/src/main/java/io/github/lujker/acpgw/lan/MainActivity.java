package io.github.lujker.acpgw.lan;

import android.app.Activity;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.WindowManager;
import android.window.OnBackInvokedCallback;
import android.window.OnBackInvokedDispatcher;

import java.io.IOException;
import java.util.concurrent.atomic.AtomicInteger;

/** Launcher only. No deep links, background sync or commands from intents. */
public final class MainActivity extends Activity {
    private static final int REQUEST_LAN = 73;
    private static final AtomicInteger PICKER = new AtomicInteger();
    private GatewayApplication app;
    private ForegroundWork worker;
    private Panel panel;
    private Confirmation confirmation;
    private PhoneStore.Profile profile;
    private ReportPage reports;
    private PairOffer offer;
    private LocalDocument picker, selected;
    private int request, returnNotice;
    private boolean foreground, returnToChoice, offerBeingSaved, requesting;
    private Runnable unregisterBack;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        app = (GatewayApplication) getApplication();
        worker = new ForegroundWork(app);
        confirmation = new Confirmation(this);
        panel = new Panel(this, this::tap);
        unregisterBack = Back.register(this);
    }

    private static final class Back {
        static Runnable register(MainActivity host) {
            if (Build.VERSION.SDK_INT < 33) return null;
            OnBackInvokedDispatcher dispatcher = host.getOnBackInvokedDispatcher();
            OnBackInvokedCallback callback = host::back;
            dispatcher.registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, callback);
            return () -> dispatcher.unregisterOnBackInvokedCallback(callback);
        }
    }

    // A native back callback is registered above on API 33+. This is the API 29–32 fallback.
    @android.annotation.SuppressLint("GestureBackNavigation")
    @SuppressWarnings("deprecation")
    @Override
    public void onBackPressed() {
        back();
    }

    @Override
    protected void onResume() {
        super.onResume();
        foreground = true;
        dropPicker();
        open();
    }

    private void open() {
        panel.loading();
        worker.submit(
                PhoneStore::open,
                current -> {
                    if (selected != null) transfer(current);
                    else {
                        display(current, false);
                        if (returnNotice != 0) panel.notice(returnNotice, true);
                        returnNotice = 0;
                    }
                },
                () -> locked(0));
    }

    @Override
    protected void onPause() {
        foreground = false;
        worker.abandon();
        if (offer != null && !offerBeingSaved) returnNotice = R.string.pair_lost;
        clear();
        panel.loading();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        dropPicker();
        clear();
        if (unregisterBack != null) unregisterBack.run();
        super.onDestroy();
    }

    private void clear() {
        confirmation.dismiss();
        if (reports != null) reports.close();
        reports = null;
        if (selected != null) selected.close();
        selected = null;
        dropOffer();
        profile = null;
    }

    private void dropOffer() {
        if (offer != null) offer.close();
        offer = null;
        offerBeingSaved = false;
    }

    private void dropPicker() {
        if (picker != null) picker.close();
        picker = null;
    }

    private void locked(int notice) {
        clear();
        returnNotice = 0;
        panel.locked();
        if (notice != 0) panel.notice(notice, true);
    }

    private void display(PhoneStore.Profile current, boolean choose) {
        clear();
        profile = current;
        if (current == null) panel.welcome();
        else if (current.pc == null) panel.phone(current);
        else {
            reports =
                    new ReportPage(
                            this,
                            panel,
                            worker,
                            confirmation,
                            app.controller(current),
                            () -> locked(R.string.write_error));
            reports.open(choose);
        }
    }

    private void back() {
        if (!foreground || isFinishing()) return;
        if (confirmation.showing()) {
            confirmation.dismiss();
            return;
        }
        if (reports != null && reports.back()) return;
        if (!worker.busy()) {
            if (panel.at(R.layout.verify)) {
                display(profile, false);
                return;
            }
            if (panel.at(R.layout.network)) {
                display(profile, returnToChoice);
                return;
            }
        }
        finish();
    }

    private void tap(View view) {
        int id = view.getId();
        if (!foreground
                || isFinishing()
                || view != findViewById(id)
                || !view.isShown()
                || !view.isEnabled()
                || confirmation.showing()
                || picker != null) return;
        if (worker.busy()) {
            if (reports != null && id == R.id.stop_wait) reports.stop();
            return;
        }
        if (id == R.id.navigation) {
            if (reports == null) back();
            else {
                returnToChoice = panel.at(R.layout.choose);
                profile = reports.profile();
                reports.close();
                reports = null;
                panel.network(profile);
            }
        } else if (id == R.id.setup_help) panel.commands();
        else if (reports != null && id == R.id.allow_wifi) requestLan();
        else if (reports != null) reports.tap(id);
        else if (id == R.id.reopen) open();
        else if (id == R.id.create) update(PhoneStore::create, 0);
        else if (id == R.id.clear_phone) erase();
        else if (id == R.id.export_file) chooseFile(false);
        else if (id == R.id.pair_file || id == R.id.pick_again) chooseFile(true);
        else if (id == R.id.finish_pair || id == R.id.network_change) saveConnection();
    }

    private void requestLan() {
        if (requesting) return;
        if (Build.VERSION.SDK_INT < 37 || WifiLinks.allowed(this)) {
            reports.permissionChanged();
            return;
        }
        requesting = true;
        try {
            requestPermissions(
                    new String[] {android.Manifest.permission.ACCESS_LOCAL_NETWORK}, REQUEST_LAN);
        } catch (RuntimeException unavailable) {
            requesting = false;
            reports.permissionChanged();
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] names, int[] results) {
        super.onRequestPermissionsResult(code, names, results);
        if (code != REQUEST_LAN || !requesting) return;
        requesting = false;
        // Interrupted dialogs return empty arrays. Always recheck the system, never use a
        // callback as authority and never reconstruct an operation from an old screen.
        if (foreground && reports != null && !worker.busy()) reports.permissionChanged();
    }

    // The picker is not restored after process death. It has no authority without this instance.
    private void chooseFile(boolean importKey) {
        if (offer != null) display(profile, false);
        try {
            picker = importKey ? LocalDocument.importKey(profile) : LocalDocument.export(profile);
            request = PICKER.incrementAndGet() & 0xffff;
            panel.busy(true, false);
            startActivityForResult(picker.picker(), request);
        } catch (IOException | RuntimeException unavailable) {
            dropPicker();
            panel.busy(false, false);
            panel.notice(R.string.file_error, true);
        }
    }

    @Override
    protected void onActivityResult(int code, int result, Intent data) {
        super.onActivityResult(code, result, data);
        if (picker == null || request != code || foreground) return;
        if (result != RESULT_OK) {
            dropPicker();
            return;
        }
        try {
            picker.selected(data);
            selected = picker;
            picker = null;
        } catch (IOException | RuntimeException malformed) {
            dropPicker();
            returnNotice = R.string.file_error;
        }
    }

    private void transfer(PhoneStore.Profile current) {
        LocalDocument document = selected;
        worker.submit(
                store -> {
                    try (LocalDocument local = document) {
                        store.check(current);
                        return local.transfer(current, app.getContentResolver());
                    }
                },
                key -> {
                    // The profile was reopened after the external chooser.
                    display(current, false);
                    if (key == null) panel.notice(R.string.export_done, false);
                    else {
                        offer = key;
                        panel.verify(key);
                    }
                },
                () -> {
                    display(current, false);
                    panel.notice(R.string.file_error, true);
                });
    }

    private void saveConnection() {
        PhoneStore.Profile current = profile;
        Ipv4Lan network;
        int port;
        try {
            network = Ipv4Lan.parse(panel.value(R.id.subnet));
            String number = panel.value(R.id.port);
            port = Integer.parseInt(number);
            if (port < 1024 || port > 65535 || !number.equals(Integer.toString(port)))
                throw new IllegalArgumentException();
        } catch (IllegalArgumentException invalid) {
            panel.notice(R.string.bad_network, true);
            return;
        }
        if (current.pc != null) {
            update(store -> store.network(current, network, port), R.string.network_done);
            return;
        }
        String id = panel.value(R.id.computer);
        if (!ClientIdentity.validName(id) || id.equals(current.self.name)) {
            panel.notice(R.string.bad_name, true);
            return;
        }
        PairOffer key = offer;
        String suffix = panel.value(R.id.suffix);
        if (key == null || !panel.matched() || !key.matches(suffix)) {
            panel.notice(R.string.pair_check_error, true);
            return;
        }
        offerBeingSaved = true;
        update(
                store -> {
                    try (PairOffer file = key) {
                        return store.pair(current, file, id, network, port, suffix);
                    }
                },
                R.string.pair_done);
    }

    private void update(ForegroundWork.Operation<PhoneStore.Profile> edit, int note) {
        panel.busy(true, false);
        worker.submit(
                edit,
                changed -> {
                    display(changed, false);
                    if (note != 0) panel.notice(note, false);
                },
                () -> locked(R.string.error_storage));
    }

    private void erase() {
        PhoneStore.Profile current = profile;
        String context = getString(R.string.reset_note);
        String message = current == null ? context : context + "\n\n" + current.self.name;
        panel.busy(true, false);
        worker.submit(
                store -> store.requestErase(current),
                ticket -> {
                    panel.busy(false, false);
                    confirmation.ask(
                            getString(R.string.erase_title),
                            message,
                            R.string.erase_ok,
                            () ->
                                    update(
                                            store -> {
                                                store.forget(ticket);
                                                return null;
                                            },
                                            0));
                },
                () -> locked(R.string.error_storage));
    }
}
