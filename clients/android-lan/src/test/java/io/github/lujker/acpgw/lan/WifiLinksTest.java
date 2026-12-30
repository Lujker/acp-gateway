package io.github.lujker.acpgw.lan;

import static android.net.NetworkCapabilities.*;

import static org.junit.Assert.*;
import static org.robolectric.Shadows.shadowOf;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.ConnectivityManager.NetworkCallback;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.RuntimeEnvironment;
import org.robolectric.annotation.Config;
import org.robolectric.shadows.ShadowConnectivityManager;
import org.robolectric.shadows.ShadowNetwork;
import org.robolectric.shadows.ShadowNetworkCapabilities;

import java.io.IOException;
import java.net.InetAddress;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;
import java.util.concurrent.atomic.AtomicInteger;

@RunWith(RobolectricTestRunner.class)
@Config(sdk = 35)
public final class WifiLinksTest {
    private static final Ipv4Lan LAN = Ipv4Lan.parse("192.168.10.0/24");
    private static final String HERE = "192.168.10.9/24";
    private final AtomicInteger changes = new AtomicInteger();
    private Network first, second;
    private ConnectivityManager manager;
    private ShadowConnectivityManager host;
    private NetworkCallback callback, defaults;
    private WifiLinks links;

    @Before
    public void begin() throws Exception {
        manager = RuntimeEnvironment.getApplication().getSystemService(ConnectivityManager.class);
        host = shadowOf(manager);
        host.setActiveNetworkInfo(null);
        first = ShadowNetwork.newInstance(70);
        second = ShadowNetwork.newInstance(71);
        links = new WifiLinks(RuntimeEnvironment.getApplication(), LAN, changes::incrementAndGet);
        assertEquals(0, host.getNetworkCallbacks().size());
        links.start();
        Set<NetworkCallback> registered = new HashSet<>(host.getNetworkCallbacks());
        assertEquals(2, registered.size());
        callback = links.observer;
        assertTrue(registered.remove(callback));
        defaults = registered.iterator().next();
    }

    @After
    public void end() {
        if (links != null) links.close();
    }

    static NetworkCapabilities wifi() {
        NetworkCapabilities caps = ShadowNetworkCapabilities.newInstance();
        ShadowNetworkCapabilities setup = shadowOf(caps);
        setup.addTransportType(TRANSPORT_WIFI);
        setup.addCapability(NET_CAPABILITY_NOT_VPN);
        setup.addCapability(NET_CAPABILITY_NOT_RESTRICTED);
        setup.addCapability(NET_CAPABILITY_NOT_SUSPENDED);
        setup.addCapability(NET_CAPABILITY_TRUSTED);
        setup.removeCapability(NET_CAPABILITY_INTERNET);
        return caps;
    }

    static LinkProperties ip(String... values) throws Exception {
        LinkProperties properties = new LinkProperties();
        properties.setInterfaceName("test_wlan");
        ArrayList<LinkAddress> addresses = new ArrayList<>();
        for (String value : values) {
            String[] parts = value.split("/");
            addresses.add(
                    LinkAddress.class
                            .getConstructor(InetAddress.class, int.class)
                            .newInstance(
                                    InetAddress.getByName(parts[0]), Integer.parseInt(parts[1])));
        }
        properties.setLinkAddresses(addresses);
        return properties;
    }

    private void connect(Network net, NetworkCapabilities caps, LinkProperties properties) {
        host.setNetworkCapabilities(net, caps);
        host.setLinkProperties(net, properties);
        callback.onAvailable(net);
        callback.onCapabilitiesChanged(net, caps);
        callback.onLinkPropertiesChanged(net, properties);
        callback.onBlockedStatusChanged(net, false);
    }

    @Test
    public void onlyNetworkPermissionsNoProviderOrBackgroundComponents() throws Exception {
        Context app = RuntimeEnvironment.getApplication();
        android.content.pm.PackageInfo info =
                app.getPackageManager()
                        .getPackageInfo(
                                app.getPackageName(),
                                PackageManager.GET_PERMISSIONS
                                        | PackageManager.GET_SERVICES
                                        | PackageManager.GET_RECEIVERS
                                        | PackageManager.GET_PROVIDERS);
        Set<String> allowed =
                new HashSet<>(
                        Arrays.asList(
                                Manifest.permission.INTERNET,
                                Manifest.permission.ACCESS_NETWORK_STATE,
                                Manifest.permission.ACCESS_LOCAL_NETWORK));
        assertEquals(allowed, new HashSet<>(Arrays.asList(info.requestedPermissions)));
        assertNull(info.services);
        assertNull(info.receivers);
        assertNull(info.providers);
        NetworkRequest request = WifiLinks.request();
        assertTrue(request.hasTransport(TRANSPORT_WIFI));
        assertFalse(request.hasTransport(TRANSPORT_CELLULAR));
        assertTrue(request.hasCapability(NET_CAPABILITY_NOT_VPN));
        assertFalse(request.hasCapability(NET_CAPABILITY_INTERNET));
    }

    @Test
    public void completeWifiWithoutInternetIsSufficientAndMulticastIsFixed() throws Exception {
        NetworkCapabilities caps = wifi();
        LinkProperties properties = ip(HERE, "fd00::7/64");
        host.setNetworkCapabilities(first, caps);
        host.setLinkProperties(first, properties);
        callback.onAvailable(first);
        callback.onCapabilitiesChanged(first, caps);
        callback.onLinkPropertiesChanged(first, properties);
        assertThrows(IOException.class, links::route);
        callback.onBlockedStatusChanged(first, false);
        LocalExchange.Route route = links.route();
        assertEquals(WifiLinks.State.READY, links.state());
        route.check();
        assertEquals("239.255.87.68", route.destination().getHostAddress());
        assertTrue(route.permits(InetAddress.getByName("192.168.10.11")));
        for (String text :
                new String[] {
                    "192.168.10.0",
                    "192.168.10.9",
                    "192.168.10.255",
                    "192.168.11.11",
                    "127.0.0.1",
                    "::1"
                }) {
            assertFalse(route.permits(InetAddress.getByName(text)));
        }
        callback.onCapabilitiesChanged(first, wifi());
        callback.onLinkPropertiesChanged(first, ip(HERE));
        assertSame(route, links.route());
        assertEquals(1, changes.get());
        assertEquals(0, shadowOf(first).boundSocketCount());
    }

    @Test
    public void cellularTunnelSuspensionOrMissingPermissionNeverSubstitute() throws Exception {
        for (int transport :
                new int[] {
                    TRANSPORT_CELLULAR,
                    TRANSPORT_VPN,
                    TRANSPORT_ETHERNET,
                    TRANSPORT_BLUETOOTH,
                    TRANSPORT_WIFI_AWARE
                }) {
            NetworkCapabilities bad = wifi();
            shadowOf(bad).addTransportType(transport);
            connect(first, bad, ip(HERE));
            assertThrows(IOException.class, links::route);
        }
        for (int capability :
                new int[] {
                    NET_CAPABILITY_NOT_VPN,
                    NET_CAPABILITY_NOT_SUSPENDED,
                    NET_CAPABILITY_NOT_RESTRICTED,
                    NET_CAPABILITY_TRUSTED
                }) {
            NetworkCapabilities bad = wifi();
            shadowOf(bad).removeCapability(capability);
            connect(first, bad, ip(HERE));
            assertThrows(IOException.class, links::route);
        }
        NetworkCapabilities onlyCell = wifi();
        shadowOf(onlyCell).removeTransportType(TRANSPORT_WIFI);
        shadowOf(onlyCell).addTransportType(TRANSPORT_CELLULAR);
        connect(first, onlyCell, ip(HERE));
        assertThrows(IOException.class, links::route);
        assertEquals(0, changes.get());
    }

    @Test
    public void exactAddressAndOneUnambiguousWifiRequired() throws Exception {
        for (String[] addr :
                new String[][] {
                    {},
                    {"fd00::7/64"},
                    {HERE, "192.168.10.11/24"},
                    {"192.168.10.9/25"},
                    {"192.168.10.255/24"},
                    {"192.168.9.9/24"},
                    {"192.168.10.0/24"}
                }) {
            connect(first, wifi(), ip(addr));
            assertThrows(IOException.class, links::route);
        }
        LinkProperties unnamed = ip(HERE);
        unnamed.setInterfaceName(null);
        connect(first, wifi(), unnamed);
        assertThrows(IOException.class, links::route);
        connect(first, wifi(), ip(HERE));
        LocalExchange.Route initial = links.route();
        connect(second, wifi(), ip("192.168.11.4/24"));
        assertSame(initial, links.route());
        connect(second, wifi(), ip("192.168.10.77/24"));
        assertEquals(WifiLinks.State.AMBIGUOUS, links.state());
        assertThrows(IOException.class, links::route);
        assertThrows(IOException.class, initial::check);
        callback.onLost(second);
        assertNotSame(initial, links.route());
        assertThrows(IOException.class, initial::check);
    }

    @Test
    public void observedAddressChangeHidesOldRouteUntilFreshProperties() throws Exception {
        connect(first, wifi(), ip(HERE));
        WifiRoute old = links.route();
        LinkProperties next = ip("192.168.10.44/24");
        host.setLinkProperties(first, next);
        assertThrows(IOException.class, old::check);
        assertEquals(WifiLinks.State.WAITING, links.state());
        assertThrows(IOException.class, links::route);
        callback.onCapabilitiesChanged(first, wifi());
        callback.onBlockedStatusChanged(first, false);
        assertThrows(IOException.class, links::route);
        callback.onLinkPropertiesChanged(first, next);
        assertNotSame(old, links.route());
        links.route().check();
        assertThrows(IOException.class, old::check);
    }

    @Test
    public void observedSuspensionWaitsForCapabilitiesEvenIfAddressIsUnchanged() throws Exception {
        connect(first, wifi(), ip(HERE));
        WifiRoute old = links.route();
        NetworkCapabilities suspended = wifi();
        shadowOf(suspended).removeCapability(NET_CAPABILITY_NOT_SUSPENDED);
        host.setNetworkCapabilities(first, suspended);
        assertThrows(IOException.class, old::check);
        assertThrows(IOException.class, links::route);
        callback.onLinkPropertiesChanged(first, ip(HERE));
        callback.onBlockedStatusChanged(first, false);
        assertThrows(IOException.class, links::route);
        NetworkCapabilities working = wifi();
        host.setNetworkCapabilities(first, working);
        callback.onCapabilitiesChanged(first, working);
        WifiRoute next = links.route();
        assertNotSame(old, next);
        next.check();
    }

    @Test
    public void workerNoticeCannotCancelNewerSelectionAfterAddressCallback() throws Exception {
        connect(first, wifi(), ip(HERE));
        WifiRoute old = links.route();
        LinkProperties next = ip("192.168.10.74/24");
        host.setLinkProperties(first, next);
        assertThrows(IOException.class, old::check);
        callback.onLinkPropertiesChanged(first, next);
        WifiRoute moved = links.route();
        assertNotSame(old, moved);
        assertEquals(2, changes.get());
        shadowOf(android.os.Looper.getMainLooper()).idle();
        assertEquals(2, changes.get());
        assertSame(moved, links.route());
        moved.check();
    }

    @Test
    @Config(sdk = 29)
    public void unconfirmedWifiDoesNotOverrideDefaultProtection() throws Exception {
        connect(first, wifi(), ip(HERE));
        WifiRoute old = links.route();
        LinkProperties next = ip("192.168.10.77/24");
        host.setLinkProperties(first, next);
        assertThrows(IOException.class, old::check);
        assertThrows(IOException.class, links::route);
        defaults.onAvailable(second);
        assertEquals(WifiLinks.State.PROTECTED, links.state());
        assertThrows(IOException.class, links::route);
        defaults.onLost(second);
        assertEquals(WifiLinks.State.WAITING, links.state());
        assertThrows(IOException.class, links::route);
        callback.onLinkPropertiesChanged(first, next);
        assertEquals(WifiLinks.State.READY, links.state());
        links.route().check();
        assertThrows(IOException.class, old::check);
    }

    @Test
    public void unconfirmedFirstNetworkCannotYieldToSecondBeforeTheQueuedNotice() throws Exception {
        connect(first, wifi(), ip(HERE));
        WifiRoute old = links.route();
        LinkProperties next = ip("192.168.10.44/24");
        host.setLinkProperties(first, next);
        assertThrows(IOException.class, old::check);
        connect(second, wifi(), ip("192.168.10.77/24"));
        assertThrows(IOException.class, () -> links.route().check());
        callback.onCapabilitiesChanged(first, wifi());
        callback.onBlockedStatusChanged(first, false);
        assertThrows(IOException.class, links::route);
        callback.onLinkPropertiesChanged(first, next);
        assertEquals(WifiLinks.State.AMBIGUOUS, links.state());
        assertThrows(IOException.class, links::route);
        callback.onLost(second);
        links.route().check();
        assertThrows(IOException.class, old::check);
        shadowOf(android.os.Looper.getMainLooper()).idle();
        assertEquals(3, changes.get());
    }

    @Test
    public void unconfirmedCapabilitiesRequireOriginalProofOrLoss() throws Exception {
        connect(first, wifi(), ip(HERE));
        WifiRoute old = links.route();
        NetworkCapabilities suspended = wifi();
        shadowOf(suspended).removeCapability(NET_CAPABILITY_NOT_SUSPENDED);
        host.setNetworkCapabilities(first, suspended);
        assertThrows(IOException.class, old::check);
        connect(second, wifi(), ip("192.168.10.77/24"));
        callback.onLinkPropertiesChanged(first, ip(HERE));
        assertThrows(IOException.class, links::route);
        callback.onAvailable(first);
        callback.onCapabilitiesChanged(first, wifi());
        callback.onBlockedStatusChanged(first, false);
        assertThrows(IOException.class, links::route);
        callback.onLost(first);
        links.route().check();
        assertThrows(IOException.class, old::check);
    }

    @Test
    public void networkLossBlocksOldOperationsEvenAfterTheSameAddressReturns() throws Exception {
        connect(first, wifi(), ip(HERE));
        LocalExchange.Route v1 = links.route();
        callback.onBlockedStatusChanged(first, true);
        assertThrows(IOException.class, v1::check);
        callback.onBlockedStatusChanged(first, false);
        assertNotSame(v1, links.route());
        LocalExchange.Route v2 = links.route();
        LinkProperties moved = ip("192.168.10.33/24");
        host.setLinkProperties(first, moved);
        // Re-check at the write boundary, even if the callback has yet to arrive.
        assertThrows(IOException.class, v2::check);
        callback.onLinkPropertiesChanged(first, moved);
        LocalExchange.Route v3 = links.route();
        assertNotSame(v2, v3);
        v3.check();
        callback.onLost(first);
        callback.onCapabilitiesChanged(first, wifi());
        callback.onLinkPropertiesChanged(first, moved);
        callback.onBlockedStatusChanged(first, false);
        assertThrows(IOException.class, links::route);
        connect(first, wifi(), ip(HERE));
        assertThrows(IOException.class, v1::check);
        assertThrows(IOException.class, v2::check);
        assertThrows(IOException.class, v3::check);
    }

    @SuppressWarnings("deprecation") // Robolectric's fixture for the system default network.
    @Test
    public void defaultVpnPreventsBindingAndTrafficEvenBeforeItsCallback() throws Exception {
        connect(first, wifi(), ip(HERE));
        LocalExchange.Route route = links.route();
        route.check();
        android.net.NetworkInfo vpn =
                org.robolectric.shadows.ShadowNetworkInfo.newInstance(
                        android.net.NetworkInfo.DetailedState.CONNECTED,
                        ConnectivityManager.TYPE_VPN,
                        0,
                        true,
                        true);
        host.setActiveNetworkInfo(vpn);
        Network active = manager.getActiveNetwork();
        assertNotNull(active);
        NetworkCapabilities caps = wifi();
        shadowOf(caps).addTransportType(TRANSPORT_VPN);
        shadowOf(caps).removeCapability(NET_CAPABILITY_NOT_VPN);
        host.setNetworkCapabilities(active, caps);
        assertThrows(IOException.class, route::check);
        try (java.net.Socket tcp = new java.net.Socket(java.net.Proxy.NO_PROXY);
                java.net.MulticastSocket udp = new java.net.MulticastSocket(null)) {
            assertThrows(IOException.class, () -> route.bind(tcp));
            assertThrows(IOException.class, () -> route.bind(udp));
            assertFalse(udp.isBound());
            assertFalse(tcp.isBound());
        }
        assertEquals(0, shadowOf(first).boundSocketCount());
        host.setActiveNetworkInfo(null);
        assertThrows(IOException.class, route::check);
    }

    @Test
    @Config(sdk = 29)
    public void minimumPlatformCancelsOnBlockedWifiAndIgnoresIrrelevantChanges() throws Exception {
        connect(first, wifi(), ip(HERE));
        LocalExchange.Route route = links.route();
        route.check();
        for (int i = 0; i < 256; i++) {
            callback.onCapabilitiesChanged(first, wifi());
            callback.onLinkPropertiesChanged(first, ip(HERE));
            callback.onBlockedStatusChanged(first, false);
        }
        assertSame(route, links.route());
        assertEquals(1, changes.get());
        callback.onBlockedStatusChanged(first, true);
        assertThrows(IOException.class, route::check);
        assertEquals(2, changes.get());
        assertNull(manager.getBoundNetworkForProcess());
    }

    @Test
    public void vpnAppearingBetweenReadsInvalidatesTheOriginalWifiRoute() throws Exception {
        connect(first, wifi(), ip(HERE));
        LocalExchange.Route saved = links.route();
        NetworkCapabilities vpn = wifi();
        shadowOf(vpn).addTransportType(TRANSPORT_VPN);
        shadowOf(vpn).removeCapability(NET_CAPABILITY_NOT_VPN);
        defaults.onAvailable(second);
        defaults.onCapabilitiesChanged(second, vpn);
        assertEquals(WifiLinks.State.PROTECTED, links.state());
        assertThrows(IOException.class, links::route);
        defaults.onLost(second);
        defaults.onCapabilitiesChanged(second, wifi());
        assertEquals(WifiLinks.State.READY, links.state());
        assertNotSame(saved, links.route());
        assertThrows(IOException.class, saved::check);
        assertEquals(3, changes.get());
        links.route().check();
    }

    @Test
    public void onLeavingTheForegroundUnregisterOnceAndRejectLateCallbacks() throws Exception {
        connect(first, wifi(), ip(HERE));
        LocalExchange.Route route = links.route();
        links.close();
        links.close();
        assertEquals(0, host.getNetworkCallbacks().size());
        int before = changes.get();
        connect(first, wifi(), ip(HERE));
        assertEquals(before, changes.get());
        assertThrows(IOException.class, links::route);
        assertThrows(IOException.class, route::check);
        assertThrows(IOException.class, links::start);
    }
}
