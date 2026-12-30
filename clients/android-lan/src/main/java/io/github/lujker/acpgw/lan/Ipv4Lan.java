package io.github.lujker.acpgw.lan;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.nio.ByteBuffer;
import java.util.regex.Pattern;

/** Only an explicitly selected, exact IPv4 LAN. Parsing never performs a lookup. */
final class Ipv4Lan {
    private static final Pattern CIDR =
            Pattern.compile("[0-9]{1,3}(?:\\.[0-9]{1,3}){3}/[0-9]{1,2}");
    private final String cidr;
    private final int network, mask;
    final int prefix;

    private Ipv4Lan(String cidr, int network, int prefix) {
        this.cidr = cidr;
        this.network = network;
        this.prefix = prefix;
        this.mask = -1 << (32 - prefix);
    }

    static Ipv4Lan parse(String cidr) {
        if (cidr == null || !CIDR.matcher(cidr).matches()) throw invalid();
        String[] parts = cidr.split("[./]");
        int value = 0;
        for (int i = 0; i < 4; i++) value = (value << 8) | number(parts[i]);
        int prefix = number(parts[4]);
        if (prefix > 30
                || !((prefix >= 8 && value >>> 24 == 10)
                        || (prefix >= 12 && value >>> 20 == 0xac1)
                        || (prefix >= 16 && (value >>> 16 == 0xc0a8 || value >>> 16 == 0xa9fe))))
            throw invalid();
        Ipv4Lan result = new Ipv4Lan(cidr, value, prefix);
        if ((value & result.mask) != value) throw invalid();
        return result;
    }

    boolean member(InetAddress address) {
        if (!(address instanceof Inet4Address)) return false;
        int ip = ByteBuffer.wrap(address.getAddress()).getInt();
        return (ip & mask) == network && ip != network && ip != (network | ~mask);
    }

    boolean neighbor(InetAddress local, InetAddress remote) {
        return member(local) && member(remote) && !local.equals(remote);
    }

    private static int number(String part) {
        int value = Integer.parseInt(part);
        if (value > 255 || !Integer.toString(value).equals(part)) throw invalid();
        return value;
    }

    private static IllegalArgumentException invalid() {
        return new IllegalArgumentException("Expected an exact private IPv4 subnet");
    }

    @Override
    public String toString() {
        return cidr;
    }
}
