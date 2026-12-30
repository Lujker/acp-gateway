package io.github.lujker.acpgw.lan;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.view.WindowManager;

/** Only the visible instance can give a single confirmation. */
final class Confirmation {
    private final Activity host;
    private AlertDialog current;

    Confirmation(Activity host) {
        this.host = host;
    }

    boolean showing() {
        return current != null;
    }

    void dismiss() {
        AlertDialog previous = current;
        current = null;
        if (previous != null) previous.dismiss();
    }

    void ask(String title, String message, int positive, Runnable accepted) {
        if (showing() || host.isFinishing() || host.isDestroyed()) return;
        AlertDialog item =
                new AlertDialog.Builder(host)
                        .setTitle(title)
                        .setMessage(message)
                        .setNegativeButton(R.string.keep, null)
                        .setPositiveButton(positive, null)
                        .create();
        item.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        item.setOnDismissListener(
                dialog -> {
                    if (current == item) current = null;
                });
        current = item;
        item.show();
        // The default negative listener queues its dismiss. Revoke this decision synchronously
        // so a second tap cannot be accepted while that message is still waiting in the looper.
        item.getButton(DialogInterface.BUTTON_NEGATIVE)
                .setOnClickListener(
                        v -> {
                            if (current == item) dismiss();
                        });
        android.widget.Button button = item.getButton(DialogInterface.BUTTON_POSITIVE);
        button.setFilterTouchesWhenObscured(true);
        button.setOnClickListener(
                v -> {
                    if (current != item || !item.isShowing()) return;
                    dismiss();
                    if (!host.isFinishing() && !host.isDestroyed()) accepted.run();
                });
    }
}
