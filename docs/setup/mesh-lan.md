# Reach a trusted neighbor after an IP change

[По-русски](mesh-lan.ru.md) · [Routes and certificates](mesh.md) · [Offline tasks](offline.md)

**Development branch `feature/dynamic-mesh`.** Windows and Linux.
Discovery is off by default. Existing configurations with `host` use
their configured addresses without sending discovery packets.

This guide covers a manually shared discovery key. For a confirmed pair
in your own group, [select the group on both PCs](mesh-group-lan.md) instead.

Your PC `home` and a small relay `mini` are on the same LAN. Both receive
their IP addresses from the router. If `home` loses its direct connection
to the dispatcher while `mini` stays connected, the next attempt can find
`mini` at its new address. You only need to configure how to recognize it.

```text
home  ───── direct WSS available ────────────────────▶ dispatcher
  │
  └── direct link unavailable
       1. Send a short query on the permitted LAN
       2. mini answers from its current address
       3. home ◀──── mutual TLS check ────▶ mini
       4. home ═══════ secure WSS through mini ═════▶ dispatcher
```

The dispatcher keeps a stable endpoint. Each hop requires a previously
authorized neighbor. The network cannot enroll nearby devices. If the
dispatcher is completely unavailable, the owner can still use
[separately enabled local tasks](offline.md). You can also
[temporarily share one task with your other PC](offline-share.md).

## 1. Prepare both computers

Start with the [normal two-way certificate checks](mesh.md). Replace
`home` and `mini` with the registered IDs. Use the same full dispatcher
WSS address and each PC's own connector key. For a separate profile put
the path first, as in `acpgw --config config.yaml mesh interfaces`.

On each PC list the local interface IDs. This sends no packets. On Windows
the ID may be a GUID surrounded by braces. Quote it in YAML.

```console
acpgw mesh interfaces
```

Use `acpgw mesh interfaces --subnets` to see the exact subnet in a second
column. Host addresses stay out of the list. For the phone controller, see
[Android pairing and recovery](android-lan.md).

On `home`, generate a separate discovery secret for this pair only.

```console
acpgw mesh lan-key mini
```

The command prints the path to the **private** file `lan-mini.key`.
Transfer just this file to the owner of `mini` through a secure channel
and place it in a private directory. Use directory mode `0700` and file
mode `0600` on Linux. Windows checks access permissions. Keep it out of
public messages, Git and shared folders. On `mini` import the copy,
substituting your actual path.

```console
acpgw mesh lan-key home --from-file ./private/lan-mini.key
```

Two independent generations would give different keys. The file is bound
to both certificate pins and an existing entry cannot be overwritten.
Keep `identity.key`, the dispatcher credentials and the rest of the
profile private. Discovery never needs a copy of them on a neighbor.

## 2. Select the permitted interfaces

Example for `home`. Use the names from `mesh interfaces` and remove
unneeded entries. Lower `cost` wins (0 to 100). At the same cost the
fastest response is tried first.

```yaml
connector:
  mesh:
    paths:
      - [home, mini]
    lan_interfaces:
      - {name: wlan0, cost: 0}
      - {name: usb0, cost: 20}
    peers:
      mini: {discovery: lan, port: 8768}
```

In this example, discovery starts on both adapters at once. If `wlan0`
answers and the TCP connection passes the local checks, a silent `usb0`
does not delay TLS. If only `usb0` answers, the connector gives `wlan0`
its full discovery window. Equal costs also require waiting for both
lookups to finish to compare response times. Each lookup uses at most
two 200 ms windows, plus scheduling overhead. A failed TCP connection
can still use the other result. A TLS rejection stops the attempt.

Example for `mini`. The exact home subnet here must be replaced with
your own. Omitting `network` enables discovery on **any** eligible private
network on that adapter, including guest Wi-Fi. For a dedicated relay,
follow the [relay_only rules](mesh.md).

```yaml
connector:
  mesh:
    paths:
      - [home, mini]
    lan_interfaces:
      - {name: eth0, network: 192.168.10.0/24}
    listen: {discovery: lan, port: 8768, max_connections: 16}
```

- Select one to four adapters with private IPv4 addresses or link-local
  `169.254.0.0/16`. The subnet must allow at least two hosts. Ambiguous
  addresses and overlapping subnets are excluded. Narrow the selection
  with `network` or choose a different adapter.
- Agree on `discovery: lan` and the port on both sides. Each endpoint
  takes either `host` or `discovery`. Other hops can stay static.
  Every participant must allow the full path. A static client cannot skip
  the required discovery check on a dynamic listener.
- Queries use IPv4 multicast `239.255.87.68` with TTL 1. The relay binds
  a UDP port for multicast reception and a TCP port on the approved
  addresses, both 8768 in this example. The query and the reply use
  ephemeral source ports. Local firewall policy matters. Keep the ports
  private. The application does not modify firewall rules or your router.

## 3. Verify and apply

```console
acpgw mesh check
```

Check the route and keys on both PCs. This command validates the local
files without network access. Apply the changes on the next normal start
of each connector. Let `mini` connect to the dispatcher first. On `home`
you can explicitly test the fallback path with the next command. This
uses the network without logging in or starting an agent.

```console
acpgw mesh check --probe 1
```

Expect HTTP 401 at the WSS endpoint requesting authentication. If the
peer cannot be found, check its registration, the shared subnet, client
isolation, multicast, the paired key on both sides and adapter selection.
On a certificate or path refusal, check pins and complete routes. A
refusal ends the current selection.

## What happens during an outage

Direct WSS is always first. For a dynamic hop the connector sends up to two
52-byte queries on each permitted interface. A random challenge and
HMAC-SHA-256 bind the answer to the query, port and source. These packets
contain no machine names, URLs or task content. Addresses, timing and
traffic volume are still observable on the LAN.

The source of the verified response supplies an address for this attempt
only. The destination port comes from local configuration. A TCP failure
before TLS may allow another interface. Both certificates and the full
route are still checked. An answer can admit a single mutually authenticated
connection for up to four seconds. TCP needs an address observed less than
two seconds ago. On Linux and Windows these intervals include system
sleep. If elapsed time is unavailable, the connector skips discovery or
refuses the new connection. An expired reply cannot authorize a connection
after wake. If the elapsed clock moves backwards, the connector drops
the current lookup results or the listener’s outstanding admissions.

Each interface check for discovery or admission has a 200 ms budget. An
error or timeout pauses new connections. Existing streams stay open while
the pair remains authorized. Late results are discarded. Concurrent
requests for the same inventory can share an OS read only if they all
arrived before it started.

Background diagnostics do not issue discovery queries. Upgrade the hops
preceding a dynamic segment to enable explicit checks of that segment.

### If the listener changes address

While LAN reception is enabled, the listener checks its local interfaces
four seconds after the last check. On Windows and Linux an OS notification
can bring this check forward. The listener groups events for 50 ms and
allows up to two early checks in two seconds, enough for separate removal
and replacement notices. The normal timer remains available if notifications
are missing. The listener rechecks the selected interfaces and current
pairs. The notification itself never starts discovery or sends a command.

Losing an address can interrupt a route. Conversation recovery depends on
the dispatcher retaining the session. Commands are never replayed automatically.
If the controller missed a reply, wait for the selected network to return
and check the **same ID**.
Do not start a second job because the reply was lost.

## When the neighbor cannot find the listener

Check `reason` in the receiving computer's log. It describes local
discovery, including [group pairs](mesh-group-lan.md) and
[local access](offline-share.md). A `LAN discovery listener issue`
with `partial=true` means another permitted link still has a listener.
With `partial=false` no working listener is confirmed.

| Log field | What to check |
|---|---|
| `inventory-unavailable` | The interface list was unavailable or the check took at least 200 ms. Wait for the next check. This does not establish that the address disappeared. |
| `no-matching-interface` | The list was read. Compare the exact name and subnet with `acpgw mesh interfaces --subnets`. Check for overlapping subnets. |
| `no-current-pair` | No valid incoming pair. Check consent, expiry and keys. Do not pair again after withdrawal without both owners' agreement. |
| `tcp-in-use`, `udp-in-use` | The port is busy for that protocol. Check for a second instance. Both TCP and UDP need the same port number. |
| `tcp-denied`, `udp-denied` | The OS refused access. Check port restrictions and reservations without weakening host protections. |
| `tcp-open-failed`, `udp-open-failed` | A socket could not open. Check the current interface address and local settings. |
| `multicast-unavailable`, `multicast-partial` | The multicast join failed on all or some selected interfaces. Check multicast support on the intended link. |
| `udp-read-failed` | An open listener could no longer read UDP. Check the adapter after sleep or reconnection. |

`LAN discovery waiting` means the receiver is waiting for a link or
a pair. Each reason and state is logged once per outage. After a fault,
`LAN discovery listener restored` requires the same reader to be running
at the next check on all currently selected links. This is a local check.
Verify peer contact and dispatcher access separately. If local access
failed to start, check whether the `share` command exited.

## Revoke or return to static routes

On each PC use the **other** PC's ID. For instance, on `home` revoke the
local discovery key for `mini` as follows.

```console
acpgw mesh lan-key mini --revoke
```

This removes local discovery permission. An established session may
continue. If a device is compromised, revoke its dispatcher registration,
stop the affected connections and remove neighbor trust as described in
the [main guide](mesh.md). To return to static addresses, replace
`discovery` with `host` at both ends, remove unused `lan_interfaces` and
restart both connectors at a convenient time.

These development checks use temporary profiles with multicast delivery
replaced by loopback. Real Wi-Fi, router changes, Bluetooth, Android and
cross-owner transit still need separate testing.
