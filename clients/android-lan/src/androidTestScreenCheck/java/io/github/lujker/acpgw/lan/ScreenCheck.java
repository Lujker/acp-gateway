package io.github.lujker.acpgw.lan;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.SystemClock;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;

import java.io.ByteArrayInputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Two instrument invocations, a private app UID and no network permissions. Use only a newly
 * generated example from screen_sample.py. A synthetic local pair models prior consent. Never
 * accept an import path, a command to execute or credentials from the host.
 */
public final class ScreenCheck extends Instrumentation {
    private static final String TARGET = "io.github.lujker.acpgw.lan.screencheck";
    private static final long AGE = 125_000;
    private String phase = "arguments", sample, step;

    @Override
    public void onCreate(Bundle args) {
        super.onCreate(args);
        if (args != null) {
            sample = args.getString("sample");
            step = args.getString("step");
        }
        start();
    }

    private static void check(boolean value) {
        if (!value) throw new AssertionError();
    }

    @Override
    public void onStart() {
        super.onStart();
        int result = Activity.RESULT_CANCELED;
        Bundle out = new Bundle();
        try {
            verify();
            out.putString("stream", "\nACP_SCREENCHECK PASS " + step + "\n");
            result = Activity.RESULT_OK;
        } catch (Exception | AssertionError error) {
            out.putString(
                    "stream",
                    "\nACP_SCREENCHECK FAIL "
                            + phase
                            + " "
                            + error.getClass().getSimpleName()
                            + "\n");
        }
        finish(result, out);
    }

    private void verify() throws Exception {
        boolean seed = "seed".equals(step);
        check(seed || "reopen".equals(step));
        check(sample != null && sample.matches("[0-9a-f]{312}"));
        String id = sample.substring(0, 32);
        byte[] request =
                Report.request(
                        id,
                        Report.Op.SHOW,
                        "screen-test-v1!!".getBytes(StandardCharsets.US_ASCII),
                        true,
                        null);
        Report before = decode(request, 32);
        Report after = decode(request, 32 + 2 * Report.LEGACY_SIZE);
        check(before.state == Report.State.PREPARED && after.state == Report.State.SUCCEEDED);
        before.requireSuccessor(after);
        check(after.passed == 47 && after.failed == 1 && after.skipped == 2);

        phase = "target";
        Context host = getTargetContext();
        check(TARGET.equals(host.getPackageName()));
        check((TARGET + ".test").equals(getContext().getPackageName()));
        check((host.getApplicationInfo().flags & ApplicationInfo.FLAG_TEST_ONLY) != 0);
        for (String name :
                new String[] {"INTERNET", "ACCESS_NETWORK_STATE", "ACCESS_LOCAL_NETWORK"})
            check(
                    host.checkSelfPermission("android.permission." + name)
                            == PackageManager.PERMISSION_DENIED);

        phase = "open";
        AndroidKeys keys = new AndroidKeys();
        AndroidFiles files = AndroidDirectory.journal(host.getNoBackupFilesDir());
        PhoneStore store = new PhoneStore(keys, files);
        PhoneStore.Profile current = store.open();
        if (seed) {
            check(current == null && keys.empty() && files.read() == null);
            phase = "seed";
            current = pair(store, store.create());
            current = store.observe(current, before, System.currentTimeMillis() - AGE);
            phase = "prepared";
            display(host, current, before);
            // The test stands in for a subsequent successful read of this ID on the PC.
            // End the process after the write. Only the next invocation may show the result.
            phase = "write";
            current = store.observe(current, after, System.currentTimeMillis() - AGE);
            check(current.last.same(after));
        } else {
            phase = "match";
            check(current != null && current.pc != null && current.pc.name.equals("mini"));
            check(Arrays.equals(current.pc.pair.peer(), new byte[32]));
            check(current.last != null && current.last.same(after) && !current.needsCheck);
            phase = "saved";
            display(host, current, after);
            phase = "cleanup";
            PhoneStore.Profile last = store.open();
            check(last.last.same(after) && Arrays.equals(last.self.pin(), current.self.pin()));
            store.forget(store.requestErase(last));
            check(keys.empty() && files.read() == null);
        }
    }

    private Report decode(byte[] request, int start) throws Exception {
        byte[] packet = new byte[Report.LEGACY_SIZE];
        for (int i = 0; i < packet.length; i++) {
            int pos = start + i * 2;
            packet[i] = (byte) Integer.parseInt(sample.substring(pos, pos + 2), 16);
        }
        return Report.parse(request, packet);
    }

    private static PhoneStore.Profile pair(PhoneStore store, PhoneStore.Profile phone)
            throws Exception {
        byte[] image = new byte[LanPair.FILE_BYTES], key = new byte[32];
        new SecureRandom().nextBytes(key);
        try {
            ByteBuffer.wrap(image)
                    .put("acpgw-lan-key-v1\n".getBytes(StandardCharsets.US_ASCII))
                    .put(new byte[32])
                    .put(phone.self.pin())
                    .put(key);
            try (PairOffer offer = PairOffer.read(phone.self, new ByteArrayInputStream(image))) {
                return store.pair(
                        phone, offer, "mini", Ipv4Lan.parse("192.168.10.0/24"), 8769, "00000000");
            }
        } finally {
            Arrays.fill(key, (byte) 0);
            Arrays.fill(image, (byte) 0);
        }
    }

    private void display(Context context, PhoneStore.Profile profile, Report expected)
            throws Exception {
        Intent intent =
                new Intent(context, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        Activity activity = startActivitySync(intent);
        try {
            long until = SystemClock.elapsedRealtime() + 45_000;
            AtomicBoolean ready = new AtomicBoolean();
            AtomicReference<Throwable> failed = new AtomicReference<>();
            do {
                runOnMainSync(
                        () -> {
                            try {
                                if (activity.findViewById(R.id.result_id) == null) return;
                                inspect(activity, profile, expected);
                                ready.set(true);
                            } catch (RuntimeException | AssertionError error) {
                                failed.set(error);
                            }
                        });
                check(failed.get() == null);
                if (ready.get()) return;
                SystemClock.sleep(100);
            } while (SystemClock.elapsedRealtime() < until);
            throw new AssertionError();
        } finally {
            runOnMainSync(activity::finish);
            waitForIdleSync();
        }
    }

    private static String label(Activity activity, int id) {
        TextView view = activity.findViewById(id);
        check(view != null && view.getVisibility() == View.VISIBLE);
        return view.getText().toString();
    }

    private static void inspect(Activity activity, PhoneStore.Profile profile, Report expected) {
        boolean success = expected.state == Report.State.SUCCEEDED;
        check(
                (activity.getWindow().getAttributes().flags
                                & WindowManager.LayoutParams.FLAG_SECURE)
                        != 0);
        check(label(activity, R.id.result_id).equals(expected.task));
        check(
                label(activity, R.id.result_title)
                        .equals(
                                activity.getString(
                                        success
                                                ? R.string.state_succeeded
                                                : R.string.state_prepared)));
        check(label(activity, R.id.freshness).equals(activity.getString(R.string.cached)));
        check(!activity.findViewById(R.id.refresh).isEnabled());
        for (int id : new int[] {R.id.op_run, R.id.op_ask, R.id.op_cancel, R.id.countdown})
            check(activity.findViewById(id).getVisibility() != View.VISIBLE);
        long age = profile.age(System.currentTimeMillis());
        check(age >= 120 && age < 3600);
        String shown = label(activity, R.id.age);
        // A minute may turn over between display and inspection.
        check(
                shown.equals(activity.getString(R.string.age_minutes, age / 60))
                        || (age / 60 > 2
                                && shown.equals(
                                        activity.getString(R.string.age_minutes, age / 60 - 1))));
        check((activity.findViewById(R.id.counts).getVisibility() == View.VISIBLE) == success);
        if (success) {
            check(label(activity, R.id.count_passed).equals("47"));
            check(label(activity, R.id.count_failed).equals("1"));
            check(label(activity, R.id.count_skipped).equals("2"));
        }
    }
}
