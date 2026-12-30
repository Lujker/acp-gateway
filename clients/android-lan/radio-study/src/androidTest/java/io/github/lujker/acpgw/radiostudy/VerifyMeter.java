package io.github.lujker.acpgw.radiostudy;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.SystemClock;
import android.view.View;
import android.widget.TextView;

/** Run only on a disposable device. Report success or a stage, never the device readings. */
public final class VerifyMeter extends Instrumentation {
    private static void require(boolean good) {
        if (!good) throw new AssertionError();
    }

    @Override
    public void onCreate(Bundle args) {
        super.onCreate(args);
        start();
    }

    @Override
    public void onStart() {
        super.onStart();
        Bundle report = new Bundle();
        int result = Activity.RESULT_CANCELED;
        String phase = "package";
        Activity screen = null;
        try {
            Context target = getTargetContext();
            String name = target.getPackageName();
            require(name.equals("io.github.lujker.acpgw.radiostudy"));
            require((target.getApplicationInfo().flags & ApplicationInfo.FLAG_TEST_ONLY) != 0);
            require((name + ".test").equals(getContext().getPackageName()));
            for (String permission :
                    new String[] {
                        "INTERNET",
                        "ACCESS_NETWORK_STATE",
                        "BLUETOOTH_CONNECT",
                        "BLUETOOTH_SCAN",
                        "NEARBY_WIFI_DEVICES",
                        "ACCESS_FINE_LOCATION"
                    })
                require(
                        target.checkSelfPermission("android.permission." + permission)
                                == PackageManager.PERMISSION_DENIED);
            phase = "open";
            Intent launch =
                    new Intent(target, RadioActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            screen = startActivitySync(launch);
            phase = "declarations";
            verifyClicks(screen);
            report.putString("stream", "\nACP_RADIOSTUDY PASS\n");
            result = Activity.RESULT_OK;
        } catch (Exception | AssertionError error) {
            report.putString(
                    "stream",
                    "\nACP_RADIOSTUDY FAIL "
                            + phase
                            + " "
                            + error.getClass().getSimpleName()
                            + "\n");
        } finally {
            if (screen != null) runOnMainSync(screen::finish);
            finish(result, report);
        }
    }

    private void verifyClicks(Activity activity) {
        boolean[] checked = new boolean[2];
        runOnMainSync(
                () -> {
                    try {
                        for (int id : new int[] {R.id.wifi, R.id.le, R.id.direct, R.id.aware}) {
                            View row = activity.findViewById(id);
                            require(
                                    row.isShown()
                                            && row.<TextView>findViewById(R.id.state).length() > 0);
                        }
                        require(!activity.findViewById(R.id.duration).isShown());
                        require(activity.findViewById(R.id.record).performClick());
                        require(
                                activity.<TextView>findViewById(R.id.record)
                                        .getText()
                                        .equals(activity.getString(R.string.finish)));
                        checked[0] = true;
                    } catch (RuntimeException | AssertionError failed) {
                        checked[0] = false;
                    }
                });
        require(checked[0]);
        SystemClock.sleep(120);
        runOnMainSync(
                () -> {
                    try {
                        require(activity.findViewById(R.id.record).performClick());
                        require(activity.findViewById(R.id.duration).isShown());
                        require(!activity.findViewById(R.id.record).isShown());
                        require(activity.findViewById(R.id.clear).performClick());
                        require(!activity.findViewById(R.id.duration).isShown());
                        require(!activity.findViewById(R.id.energy).isShown());
                        require(activity.findViewById(R.id.record).isShown());
                        checked[1] = true;
                    } catch (RuntimeException | AssertionError failed) {
                        checked[1] = false;
                    }
                });
        require(checked[1]);
    }
}
