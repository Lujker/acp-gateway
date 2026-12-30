package io.github.lujker.acpgw.lan;

import static android.net.NetworkCapabilities.*;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;

import java.io.Closeable;
import java.io.IOException;
import java.net.Inet4Address;
import java.util.EnumSet;
import java.util.HashMap;
import java.util.Map;
import java.util.function.Consumer;

/**
 * Passive subscription for one selected subnet. Start and close on the UI thread. Callback data is
 * the only source for selection. A worker also rechecks before sending.
 */
final class WifiLinks implements Closeable {
    enum State {
        WAITING,
        AMBIGUOUS,
        PROTECTED,
        PERMISSION,
        READY
    }

    static final class Address {
        final String device;
        final Inet4Address local;

        private Address(String device, Inet4Address local) {
            this.device = device;
            this.local = local;
        }

        boolean same(Address other) {
            return other != null && device.equals(other.device) && local.equals(other.local);
        }
    }

    private enum Detail {
        CAPABILITIES,
        ADDRESS,
        BLOCKED
    }

    private static final class Entry {
        final EnumSet<Detail> awaiting = EnumSet.noneOf(Detail.class);
        boolean allowed;
        boolean blocked = true;
        Address address;
    }

    private final Context context;
    private final ConnectivityManager manager;
    private final Ipv4Lan lan;
    private final Runnable changed;
    private final Map<Network, Entry> wifi = new HashMap<>();
    private final Handler ui = new Handler(Looper.getMainLooper());
    private Network defaultNetwork;
    private boolean defaultAllowed = true;
    private boolean registered;
    private boolean closed;
    private long revision;
    private State state = State.WAITING;
    private WifiRoute selected;

    WifiLinks(Context context, Ipv4Lan lan, Runnable changed) {
        this.context = context.getApplicationContext();
        this.manager = this.context.getSystemService(ConnectivityManager.class);
        this.lan = lan;
        this.changed = changed;
    }

    static boolean allowed(Context context) {
        if (Build.VERSION.SDK_INT < 37) return true;
        try {
            return context.checkSelfPermission(Manifest.permission.ACCESS_LOCAL_NETWORK)
                    == PackageManager.PERMISSION_GRANTED;
        } catch (RuntimeException unavailable) {
            return false;
        }
    }

    static NetworkRequest request() {
        return new NetworkRequest.Builder()
                .addTransportType(TRANSPORT_WIFI)
                .addCapability(NET_CAPABILITY_NOT_VPN)
                .build();
    }

    void start() throws IOException {
        if (!allowed(context)) throw unavailable();
        synchronized (this) {
            if (registered || closed || manager == null) throw unavailable();
            registered = true;
        }
        try {
            manager.registerDefaultNetworkCallback(defaults, ui);
            manager.registerNetworkCallback(request(), observer, ui);
        } catch (RuntimeException failure) {
            close();
            throw new IOException("Cannot observe Wi-Fi", failure);
        }
    }

    @Override
    public void close() {
        synchronized (this) {
            if (closed) return;
            closed = true;
            wifi.clear();
            selected = null;
            state = State.WAITING;
            if (!registered) return;
            registered = false;
        }
        unregister(observer);
        unregister(defaults);
    }

    private void unregister(ConnectivityManager.NetworkCallback subscription) {
        try {
            manager.unregisterNetworkCallback(subscription);
        } catch (IllegalArgumentException | SecurityException ignored) {
            /* Already gone or access revoked. */
        }
    }

    synchronized State state() {
        return state;
    }

    WifiRoute route() throws IOException {
        // Both the foreground reservation and each exchange checkpoint must still be allowed.
        boolean permitted = allowed(context);
        synchronized (this) {
            if (selected == null) throw unavailable();
            if (permitted) return selected;
            selected = null;
            state = State.PERMISSION;
            notifyUi();
        }
        throw unavailable();
    }

    private static boolean eligible(NetworkCapabilities caps) {
        return caps != null
                && caps.hasTransport(TRANSPORT_WIFI)
                && !caps.hasTransport(TRANSPORT_CELLULAR)
                && !caps.hasTransport(TRANSPORT_VPN)
                && !caps.hasTransport(TRANSPORT_ETHERNET)
                && !caps.hasTransport(TRANSPORT_BLUETOOTH)
                && !caps.hasTransport(TRANSPORT_WIFI_AWARE)
                && caps.hasCapability(NET_CAPABILITY_TRUSTED)
                && caps.hasCapability(NET_CAPABILITY_NOT_RESTRICTED)
                && caps.hasCapability(NET_CAPABILITY_NOT_SUSPENDED)
                && caps.hasCapability(NET_CAPABILITY_NOT_VPN);
    }

    private Address address(LinkProperties link) {
        if (link == null || link.getInterfaceName() == null || link.getInterfaceName().isEmpty())
            return null;
        Address result = null;
        for (LinkAddress entry : link.getLinkAddresses()) {
            if (!(entry.getAddress() instanceof Inet4Address)) continue;
            Inet4Address local = (Inet4Address) entry.getAddress();
            if (result != null || entry.getPrefixLength() != lan.prefix || !lan.member(local))
                return null;
            result = new Address(link.getInterfaceName(), local);
        }
        return result;
    }

    private boolean choose() {
        // Losing permission ends this subscription even if the same address immediately returns.
        if (state == State.PERMISSION) return false;
        Network found = null;
        Address address = null;
        State next = State.WAITING;
        for (Map.Entry<Network, Entry> pair : wifi.entrySet()) {
            Entry entry = pair.getValue();
            // The previous selection may still match the subnet. Don't silently switch to a
            // second Wi-Fi until the missing detail arrives for the first one, or it is lost.
            if (!entry.awaiting.isEmpty()) {
                next = State.WAITING;
                break;
            }
            if (!entry.allowed || entry.blocked || entry.address == null) continue;
            if (found != null) {
                next = State.AMBIGUOUS;
                break;
            }
            next = State.READY;
            found = pair.getKey();
            address = entry.address;
        }
        if (!defaultAllowed) next = State.PROTECTED;
        if (next == state && (next != State.READY || selected.same(found, address))) return false;
        selected = next == State.READY ? new WifiRoute(this, found, address, lan) : null;
        state = next;
        return true;
    }

    // Ignore late updates after onLost. Reappearing with the same IP still creates a new route.
    private void change(Runnable edit) {
        boolean notify;
        synchronized (this) {
            if (closed || !registered) return;
            edit.run();
            notify = choose();
            if (notify) revision++;
        }
        if (notify) changed.run();
    }

    private void update(Network network, Detail detail, Consumer<Entry> edit) {
        change(
                () -> {
                    Entry row = wifi.get(network);
                    if (row == null) return;
                    edit.accept(row);
                    row.awaiting.remove(detail);
                });
    }

    final ConnectivityManager.NetworkCallback observer =
            new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network network) {
                    change(
                            () -> {
                                Entry row = new Entry();
                                Entry previous = wifi.put(network, row);
                                if (previous != null && !previous.awaiting.isEmpty()) {
                                    row.awaiting.addAll(EnumSet.allOf(Detail.class));
                                }
                            });
                }

                @Override
                public void onCapabilitiesChanged(Network network, NetworkCapabilities caps) {
                    update(network, Detail.CAPABILITIES, row -> row.allowed = eligible(caps));
                }

                @Override
                public void onLinkPropertiesChanged(Network network, LinkProperties properties) {
                    update(network, Detail.ADDRESS, row -> row.address = address(properties));
                }

                @Override
                public void onBlockedStatusChanged(Network network, boolean blocked) {
                    update(network, Detail.BLOCKED, row -> row.blocked = blocked);
                }

                @Override
                public void onLost(Network network) {
                    change(() -> wifi.remove(network));
                }
            };

    // A VPN can appear and disappear while the Wi-Fi callback remains silent.
    private final ConnectivityManager.NetworkCallback defaults =
            new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network network) {
                    change(
                            () -> {
                                defaultNetwork = network;
                                defaultAllowed =
                                        false; // Wait for capabilities before accepting a new path.
                            });
                }

                @Override
                public void onCapabilitiesChanged(Network network, NetworkCapabilities caps) {
                    change(
                            () -> {
                                if (network.equals(defaultNetwork)) defaultAllowed = regular(caps);
                            });
                }

                @Override
                public void onLost(Network network) {
                    change(
                            () -> {
                                if (network.equals(defaultNetwork)) {
                                    defaultNetwork = null;
                                    defaultAllowed =
                                            true; // An isolated Wi-Fi need not be the system
                                    // default.
                                }
                            });
                }
            };

    private static boolean regular(NetworkCapabilities caps) {
        return caps != null
                && !caps.hasTransport(TRANSPORT_VPN)
                && caps.hasCapability(NET_CAPABILITY_NOT_VPN);
    }

    private synchronized void protect(WifiRoute route, Network active) {
        if (closed || selected != route) return;
        defaultNetwork = active;
        defaultAllowed = false;
        choose();
        notifyUi();
    }

    private synchronized void invalidate(WifiRoute route, Network network, EnumSet<Detail> stale) {
        if (closed || selected != route) return;
        // A selected route has an entry until the next callback. Only callbacks can restore it.
        Entry row = wifi.get(network);
        if (row != null) row.awaiting.addAll(stale);
        choose();
        notifyUi();
    }

    // Under the same lock as the transition. A newer callback already notified the UI and
    // may have allowed a fresh manual read by the time this message runs.
    private void notifyUi() {
        long ticket = ++revision;
        ui.post(
                () -> {
                    synchronized (this) {
                        if (closed || revision != ticket) return;
                    }
                    changed.run();
                });
    }

    /** Called on a worker, never from a network callback. */
    void verify(WifiRoute route, Network network, Address expected) throws IOException {
        if (route() != route) throw unavailable();
        try {
            Network active = manager.getActiveNetwork();
            if (active != null
                    && !active.equals(network)
                    && !regular(manager.getNetworkCapabilities(active))) {
                protect(route, active);
                throw unavailable();
            }
            if (!eligible(manager.getNetworkCapabilities(network))) {
                invalidate(route, network, EnumSet.of(Detail.CAPABILITIES));
                throw unavailable();
            }
            if (!expected.same(address(manager.getLinkProperties(network)))) {
                invalidate(route, network, EnumSet.of(Detail.ADDRESS));
                throw unavailable();
            }
        } catch (RuntimeException error) {
            invalidate(route, network, EnumSet.of(Detail.CAPABILITIES, Detail.ADDRESS));
            throw new IOException("Cannot verify Wi-Fi", error);
        }
        if (route() != route) throw unavailable();
    }

    static IOException unavailable() {
        return new IOException("No single authorized local Wi-Fi");
    }
}
