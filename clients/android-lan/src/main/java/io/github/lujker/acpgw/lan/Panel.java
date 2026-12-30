package io.github.lujker.acpgw.lan;

import android.app.Activity;
import android.graphics.Insets;
import android.os.Build;
import android.text.Editable;
import android.text.TextUtils;
import android.text.TextWatcher;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageButton;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/** Native, read-only rendering. Navigation and work reservations belong to the activity. */
final class Panel {
    private static final String SUBNETS = "acpgw mesh interfaces --subnets";
    private final Activity host;
    private final View.OnClickListener tap;
    private final FrameLayout stage;
    private final ScrollView root;
    private final ImageButton navigation;
    private int page;
    private boolean busy, online;

    Panel(Activity host, View.OnClickListener tap) {
        this.host = host;
        this.tap = tap;
        host.setContentView(R.layout.gateway);
        root = host.findViewById(R.id.screen);
        root.setSaveFromParentEnabled(false);
        if (Build.VERSION.SDK_INT >= 30)
            root.setImportantForContentCapture(
                    View.IMPORTANT_FOR_CONTENT_CAPTURE_NO_EXCLUDE_DESCENDANTS);
        stage = host.findViewById(R.id.stage);
        navigation = host.findViewById(R.id.navigation);
        navigation.setOnClickListener(tap);
        if (Build.VERSION.SDK_INT >= 35)
            root.setOnApplyWindowInsetsListener(
                    (view, info) -> {
                        Insets inset =
                                info.getInsets(
                                        WindowInsets.Type.systemBars()
                                                | WindowInsets.Type.displayCutout()
                                                | WindowInsets.Type.ime());
                        view.setPadding(inset.left, inset.top, inset.right, inset.bottom);
                        return info;
                    });
        if (host.getResources().getConfiguration().screenWidthDp >= 600) {
            View body = host.findViewById(R.id.body);
            ViewGroup.LayoutParams params = body.getLayoutParams();
            params.width = Math.round(580 * host.getResources().getDisplayMetrics().density);
            body.setLayoutParams(params);
        }
    }

    private <T extends View> T find(int id) {
        return host.findViewById(id);
    }

    private String string(int id, Object... args) {
        return host.getString(id, args);
    }

    private void text(int id, CharSequence value) {
        TextView label = find(id);
        if (!TextUtils.equals(label.getText(), value)) label.setText(value);
    }

    private void title(int id, int string) {
        text(id, host.getString(string));
    }

    private void tone(int id, int color) {
        this.<TextView>find(id).setTextColor(host.getColor(color));
    }

    private void visible(int id, boolean yes) {
        find(id).setVisibility(yes ? View.VISIBLE : View.GONE);
    }

    boolean at(int layout) {
        return page == layout;
    }

    private void events(View view, boolean install) {
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) events(group.getChildAt(i), install);
        } else if (view instanceof Button || view instanceof EditText) {
            if (install && view instanceof Button && !(view instanceof CheckBox))
                view.setOnClickListener(tap);
            boolean enabled = !busy || view.getId() == R.id.stop_wait;
            int id = view.getId();
            if (id == R.id.open
                    || id == R.id.refresh
                    || id == R.id.op_run
                    || id == R.id.op_ask
                    || id == R.id.op_cancel) enabled &= online;
            view.setEnabled(enabled);
            view.setAlpha(enabled ? 1f : 0.55f);
        }
    }

    private void display(int layout, boolean back, boolean settings) {
        page = layout;
        root.requestFocus();
        stage.removeAllViews();
        if (layout != 0) host.getLayoutInflater().inflate(layout, stage, true);
        navigation.setImageResource(back ? R.drawable.back : R.drawable.preferences);
        navigation.setContentDescription(string(back ? R.string.back : R.string.settings));
        visible(R.id.navigation, back || settings);
        visible(R.id.badge, !back && !settings);
        busy = false;
        online = false;
        navigation.setEnabled(true);
        visible(R.id.progress, false);
        visible(R.id.notice, false);
        events(stage, true);
        root.scrollTo(0, 0);
    }

    void notice(int message, boolean warning) {
        visible(R.id.notice, message != 0);
        if (message == 0) return;
        title(R.id.notice, message);
        tone(R.id.notice, warning ? R.color.amber : R.color.text);
        find(R.id.notice).setBackgroundResource(warning ? R.drawable.warn : R.drawable.note);
        root.scrollTo(0, 0);
    }

    void busy(boolean working, boolean contacting) {
        busy = working;
        if (working) clearTiming();
        visible(R.id.progress, working);
        if (find(R.id.stop_wait) != null) visible(R.id.stop_wait, working && contacting);
        navigation.setEnabled(!working);
        events(stage, false);
        notice(working ? (contacting ? R.string.busy_link : R.string.busy_text) : 0, false);
    }

    void loading() {
        display(0, false, false);
        busy(true, false);
        notice(R.string.wait_loading, false);
    }

    void welcome() {
        display(R.layout.welcome, false, false);
    }

    void locked() {
        display(R.layout.locked, false, false);
    }

    private String fingerprint(byte[] pin) {
        return rows(ClientIdentity.display(pin));
    }

    private String rows(String value) {
        int pairs = host.getResources().getConfiguration().fontScale > 1.3f ? 4 : 8;
        String[] parts = value.split(":");
        StringBuilder result = new StringBuilder();
        for (int i = 0; i < parts.length; i++) {
            if (i > 0) result.append(i % pairs == 0 ? '\n' : ':');
            result.append(parts[i]);
        }
        return result.toString();
    }

    void phone(PhoneStore.Profile profile) {
        display(R.layout.identity, false, false);
        text(R.id.phone_name, profile.self.name);
        text(R.id.phone_fingerprint, fingerprint(profile.self.pin()));
        String name = profile.self.name;
        text(
                R.id.commands,
                "acpgw mesh show\n\nacpgw mesh trust "
                        + name
                        + " ./"
                        + name
                        + ".pem --fingerprint "
                        + ClientIdentity.display(profile.self.pin())
                        + "\n\nacpgw mesh lan-key "
                        + name
                        + "\n\n"
                        + SUBNETS);
    }

    void commands() {
        boolean reveal = find(R.id.instructions).getVisibility() != View.VISIBLE;
        visible(R.id.instructions, reveal);
        title(R.id.setup_help, reveal ? R.string.hide_help : R.string.setup_help);
    }

    void verify(PairOffer file) {
        display(R.layout.verify, true, false);
        text(R.id.network_help, string(R.string.network_help, SUBNETS));
        text(R.id.pc_fingerprint, rows(file.fingerprint()));
        text(R.id.port, "8769");
    }

    void network(PhoneStore.Profile profile) {
        display(R.layout.network, true, false);
        text(R.id.network_help, string(R.string.network_help, SUBNETS));
        text(R.id.computer_id, profile.pc.name);
        text(R.id.pc_fingerprint, fingerprint(profile.pc.pair.peer()));
        text(R.id.phone_name, profile.self.name);
        text(R.id.phone_fingerprint, fingerprint(profile.self.pin()));
        text(R.id.subnet, profile.pc.lan.toString());
        text(R.id.port, Integer.toString(profile.pc.port));
    }

    private void desktop(PhoneStore.Profile profile) {
        text(R.id.computer_id, profile.pc.name);
        text(R.id.route_info, profile.pc.lan.toString() + "  ·  " + profile.pc.port);
    }

    void choose(PhoneStore.Profile profile) {
        display(R.layout.choose, false, true);
        desktop(profile);
        EditText task = find(R.id.task_id);
        task.addTextChangedListener(
                new TextWatcher() {
                    @Override
                    public void beforeTextChanged(
                            CharSequence value, int start, int count, int after) {}

                    @Override
                    public void onTextChanged(
                            CharSequence value, int start, int before, int count) {}

                    @Override
                    public void afterTextChanged(Editable text) {
                        if (task == find(R.id.task_id)) clearTiming();
                    }
                });
        visible(R.id.back_report, profile.last != null);
        title(R.id.command_info, R.string.task_help);
        title(R.id.command_tail, R.string.task_share_note);
        text(
                R.id.commands,
                SUBNETS
                        + "\n\n"
                        + "acpgw offline prepare --json\n\n"
                        + "acpgw offline share TASK_ID --with "
                        + profile.self.name
                        + " --fingerprint "
                        + ClientIdentity.display(profile.self.pin())
                        + " --link \"INTERFACE\" "
                        + profile.pc.lan
                        + " --port "
                        + profile.pc.port);
    }

    void clearTiming() {
        if (find(R.id.timing_area) == null) return;
        visible(R.id.timing_area, false);
        visible(R.id.timing_steps, false);
        this.<Button>find(R.id.read_times).setTag(null);
        for (int id :
                new int[] {
                    R.id.read_times,
                    R.id.timing_contact,
                    R.id.timing_secure,
                    R.id.timing_reply,
                    R.id.timing_queries,
                    R.id.timing_bytes
                }) {
            text(id, "");
        }
    }

    private void elapsed(int id, int ms) {
        text(id, ms < 0 ? string(R.string.timing_missing) : string(R.string.timing_ms, ms));
        tone(id, ms < 0 ? R.color.amber : R.color.mint);
    }

    void timing(ReportChannel.Timing times) {
        clearTiming();
        if (times == null || busy || !online || find(R.id.timing_area) == null) return;
        elapsed(R.id.timing_contact, times.contact);
        elapsed(R.id.timing_secure, times.connected);
        elapsed(R.id.timing_reply, times.reply);
        text(R.id.timing_queries, string(R.string.timing_queries, times.queries));
        text(
                R.id.timing_bytes,
                times.sentBytes < 0
                        ? string(R.string.timing_bytes_unknown)
                        : string(R.string.timing_bytes, times.sentBytes, times.receivedBytes));
        String title =
                times.reply < 0
                        ? string(R.string.timing_interrupted)
                        : string(R.string.timing_button, times.reply);
        this.<Button>find(R.id.read_times).setTag(title);
        text(R.id.read_times, title);
        visible(R.id.timing_area, true);
    }

    void toggleTiming() {
        Button button = find(R.id.read_times);
        if (button == null || button.getTag() == null || busy || !online) return;
        boolean open = find(R.id.timing_steps).getVisibility() != View.VISIBLE;
        visible(R.id.timing_steps, open);
        text(R.id.read_times, open ? string(R.string.timing_hide) : (String) button.getTag());
    }

    void connection(WifiLinks.State state) {
        online = state == WifiLinks.State.READY;
        if (!online) clearTiming();
        int label = R.string.wifi_missing, help = R.string.wifi_missing_note;
        visible(R.id.allow_wifi, state == WifiLinks.State.PERMISSION);
        if (online) {
            label = R.string.wifi_ready;
            help = 0;
        } else if (state == WifiLinks.State.PERMISSION) {
            label = R.string.lan_missing;
            help = R.string.lan_help;
        } else if (state == WifiLinks.State.WAITING) {
            label = R.string.wifi_wait;
            help = R.string.wifi_wait_note;
        } else if (state == WifiLinks.State.PROTECTED) {
            label = R.string.wifi_blocked;
            help = R.string.wifi_blocked_note;
        } else if (state == WifiLinks.State.AMBIGUOUS) {
            label = R.string.wifi_ambiguous;
            help = R.string.wifi_ambiguous_note;
        }
        title(R.id.connection, label);
        int color = online ? R.color.mint : R.color.amber;
        tone(R.id.connection, color);
        this.<TextView>find(R.id.connection)
                .setCompoundDrawableTintList(host.getColorStateList(color));
        visible(R.id.connection_help, help != 0);
        if (help != 0) title(R.id.connection_help, help);
        events(stage, false);
    }

    private static int state(Report.State state) {
        switch (state) {
            case PREPARED:
                return R.string.state_prepared;
            case QUEUED:
                return R.string.state_queued;
            case SUCCEEDED:
                return R.string.state_succeeded;
            case FAILED:
                return R.string.state_failed;
            case CANCELLED:
                return R.string.state_cancelled;
            case EXPIRED:
                return R.string.state_expired;
            default:
                return R.string.state_unknown;
        }
    }

    private String age(long seconds) {
        if (seconds < 0) return string(R.string.age_unknown);
        if (seconds < 60) return string(R.string.age_seconds, seconds);
        if (seconds < 3600) return string(R.string.age_minutes, seconds / 60);
        if (seconds < 86400) return string(R.string.age_hours, seconds / 3600);
        return string(R.string.age_days, seconds / 86400);
    }

    private void counters(ReportData report) {
        text(R.id.count_passed, Integer.toString(report.passed));
        text(R.id.count_failed, Integer.toString(report.failed));
        text(R.id.count_skipped, Integer.toString(report.skipped));
        this.<CountBar>find(R.id.bars).counts(report);
        int largest = Math.max(report.passed, Math.max(report.failed, report.skipped));
        if (largest > 9999 || host.getResources().getConfiguration().fontScale > 1.15f) {
            LinearLayout counts = find(R.id.counts);
            counts.setOrientation(LinearLayout.VERTICAL);
            for (int i = 0; i < counts.getChildCount(); i++) {
                LinearLayout group = (LinearLayout) counts.getChildAt(i);
                group.setLayoutParams(
                        new LinearLayout.LayoutParams(
                                ViewGroup.LayoutParams.MATCH_PARENT,
                                ViewGroup.LayoutParams.WRAP_CONTENT));
                TextView number = (TextView) group.getChildAt(0);
                number.setTextSize(20);
            }
        }
    }

    void report(ReportController app) {
        PhoneStore.Profile profile = app.profile();
        display(R.layout.report, false, true);
        desktop(profile);
        ReportData data = profile.last;
        if (host.getResources().getConfiguration().screenWidthDp < 350)
            this.<TextView>find(R.id.result_id).setTextSize(12);
        text(R.id.result_id, data.task);
        boolean success = data.state == Report.State.SUCCEEDED;
        visible(R.id.counts, success);
        if (success) counters(data);
        visible(R.id.delivery, success);
        tick(app);
    }

    void tick(ReportController app) {
        if (!at(R.layout.report)) return;
        PhoneStore.Profile profile = app.profile();
        Report answer = app.live();
        boolean need = profile.needsCheck;
        boolean waiting = app.busy();
        int status =
                waiting
                        ? R.string.actions_running
                        : need
                                ? R.string.uncertain
                                : answer == null ? R.string.cached : R.string.fresh;
        title(R.id.freshness, status);
        // tick() also runs when the existing screen loses its live answer.
        int heading = state(profile.last.state);
        if (need) heading = R.string.state_unknown;
        else if (answer == null && profile.last.state == Report.State.SUCCEEDED)
            heading = R.string.state_previous;
        title(R.id.result_title, heading);
        tone(R.id.freshness, need ? R.color.amber : answer == null ? R.color.blue : R.color.mint);
        text(R.id.age, age(app.age()));
        visible(R.id.choose_other, !need && !waiting);
        title(R.id.refresh, need ? R.string.uncertain_read : R.string.refresh);
        boolean run = app.allows(Report.Op.RUN, answer);
        boolean ask = app.allows(Report.Op.ASK, answer);
        boolean cancel = app.allows(Report.Op.CANCEL, answer);
        boolean any = run || ask || cancel;
        visible(R.id.op_ask, ask);
        visible(R.id.op_run, run);
        visible(R.id.op_cancel, cancel);
        visible(R.id.countdown, any);
        if (any) text(R.id.countdown, string(R.string.actions_time, app.seconds()));
        int message = 0;
        if (!waiting) {
            if (need) message = R.string.unknown_note;
            else if (answer == null) message = R.string.copy_note;
            else if (answer.legacy) message = R.string.legacy_note;
            else if (answer.pending()) message = R.string.ask_wait;
            else if (!any
                    && (answer.permits(Report.Op.RUN)
                            || answer.permits(Report.Op.CANCEL)
                            || answer.permits(Report.Op.ASK))) message = R.string.expired_actions;
            else if (!any && answer.state == Report.State.PREPARED) message = R.string.read_only;
        }
        visible(R.id.hint, message != 0);
        if (message == R.string.unknown_note)
            text(R.id.hint, string(message, string(state(profile.last.state))));
        else if (message != 0) title(R.id.hint, message);
    }

    String value(int id) {
        return this.<TextView>find(id).getText().toString().trim();
    }

    boolean matched() {
        return this.<CheckBox>find(R.id.pin_matches).isChecked();
    }
}
