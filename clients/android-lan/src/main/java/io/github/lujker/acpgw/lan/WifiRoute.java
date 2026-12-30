package io.github.lujker.acpgw.lan;

import android.net.Network;
import android.os.ParcelFileDescriptor;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.MulticastSocket;
import java.net.NetworkInterface;
import java.net.Socket;
import java.net.UnknownHostException;

/** Binds individual sockets only. Never change the network for other process traffic. */
final class WifiRoute implements LocalExchange.Route {
    private static final InetAddress GROUP = group();
    private final WifiLinks owner;
    private final Network network;
    private final WifiLinks.Address address;
    private final Ipv4Lan lan;

    WifiRoute(WifiLinks owner, Network network, WifiLinks.Address address, Ipv4Lan lan) {
        this.owner = owner;
        this.network = network;
        this.address = address;
        this.lan = lan;
    }

    private static InetAddress group() {
        try {
            return InetAddress.getByAddress(new byte[] {(byte) 239, (byte) 255, 87, 68});
        } catch (UnknownHostException impossible) {
            throw new AssertionError(impossible);
        }
    }

    boolean same(Network selected, WifiLinks.Address other) {
        return network.equals(selected) && address.same(other);
    }

    @Override
    public InetAddress destination() {
        return GROUP;
    }

    @Override
    public boolean permits(InetAddress host) {
        return lan.neighbor(address.local, host);
    }

    @Override
    public void check() throws IOException {
        owner.verify(this, network, address);
    }

    @Override
    public void bind(MulticastSocket udp) throws IOException {
        check();
        if (udp.isBound() || udp.isConnected()) throw WifiLinks.unavailable();
        NetworkInterface device = NetworkInterface.getByInetAddress(address.local);
        if (device == null || !device.getName().equals(address.device))
            throw WifiLinks.unavailable();
        network.bindSocket(udp);
        udp.bind(new InetSocketAddress(address.local, 0));
        udp.setNetworkInterface(device);
        udp.setTimeToLive(1);
        if (!address.local.equals(udp.getLocalAddress())) throw WifiLinks.unavailable();
        check();
    }

    @Override
    public void bind(Socket tcp) throws IOException {
        check();
        if (tcp.isBound() || tcp.isConnected()) throw WifiLinks.unavailable();
        network.bindSocket(tcp);
        tcp.bind(new InetSocketAddress(address.local, 0));
        // API 29+ duplicates the descriptor, so the wrapper can be closed immediately.
        try (ParcelFileDescriptor copy = ParcelFileDescriptor.fromSocket(tcp)) {
            if (copy == null) throw WifiLinks.unavailable();
            Os.setsockoptInt(
                    copy.getFileDescriptor(), OsConstants.IPPROTO_IP, OsConstants.IP_TTL, 1);
        } catch (ErrnoException error) {
            throw new IOException("Cannot limit the connection to this link", error);
        }
        if (!address.local.equals(tcp.getLocalAddress())) throw WifiLinks.unavailable();
        check();
    }
}
