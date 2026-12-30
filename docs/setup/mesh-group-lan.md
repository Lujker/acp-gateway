# Reach the dispatcher through your own relay after an IP change

[Русский](mesh-group-lan.ru.md) · [Device groups](mesh-groups.md) · [Pair consent](mesh-links.md) · [LAN settings](mesh-lan.md)

Your desktop lost its direct route to the dispatcher. Your mini PC still has
another way out, and both machines can reach the home LAN. On Windows and
Linux, the `feature/dynamic-mesh` branch lets you explicitly select a discovery
key agreed by this pair within your group.

```mermaid
flowchart LR
    W["pc_desk · desktop"] -. "1 · direct WSS unavailable" .-> D["Dispatcher · stable address"]
    W -- "2 · local discovery and mutual TLS" --> R["pc_mini · new IP"]
    R -- "3 · exit to dispatcher" --> D
```

The desktop opens its own WSS connection to the dispatcher through the
mini PC. Tasks still belong to the desktop. If the relay also loses the
dispatcher, [separately enabled local actions](offline.md) remain available.

For a second approved neighbor, see [how to choose between two relays](mesh-adaptive.md).

## Prepare both ends

1. Pair both computers with the same owner first. Save a separate connection
   on each PC with the same dispatcher WSS address. Initial enrollment cannot
   use this mode. Use the actual registered IDs without a `leaf_id` alias.
   [Verify and pin each other's certificates](mesh.md).
2. Prepare [private transfer directories](mesh-groups.md) on each device.
   In this example the mini PC acts as a relay. If the group is already
   active with these roles, skip to pair consent.

### Form a group for this route

Run the first command on the desktop and the second on the mini PC.
Give both files only to your dispatcher.

```console
acpgw mesh group identity --out exchange/desk.reg
acpgw mesh group identity --out exchange/mini.reg
```

On the **dispatcher**, issue a one-hour invitation. Send the same file to
both participants. Starting at issuance, you have **ten minutes** to
approve and apply the result on both computers.

```console
acpgw mesh group invite home --member exchange/desk.reg worker --member exchange/mini.reg relay --ttl 3600 --out exchange/home.invite
```

On **each PC**, check the roster, fingerprints, roles and expiry. Compare
all 64 characters of the code with the dispatcher over an independent channel.
Stop if they differ.

```console
acpgw mesh group inspect exchange/home.invite
```

Replace `CODE` with the verified code. Run the first command on the **desktop**
and the second on the **mini PC**. The second command limits the relay's
local permission to half an hour from approval. Send both votes to the
dispatcher.

```console
acpgw mesh group accept exchange/home.invite --compare CODE --roles worker --out exchange/desk.vote
acpgw mesh group accept exchange/home.invite --compare CODE --roles relay --ttl 1800 --out exchange/mini.vote
```

On the **dispatcher**, collect both votes. Copy the result to both PCs.

```console
acpgw mesh group finish home --vote exchange/desk.vote --vote exchange/mini.vote --out exchange/home.grant
```

On **each PC**, apply the result and look for `active`.

```console
acpgw mesh group apply exchange/home.grant
acpgw mesh group status home
```

### Agree on discovery and select interfaces

[Exchange pair consents](mesh-links.md) for `pc_desk → pc_mini`.
Check for `ready` on each side. You do not need a separate `lan-*.key`
file. No discovery starts during these steps.

List the interface names locally on each PC. Substitute **your own** IDs,
interface names and exact shared network. A Windows interface may need a
quoted GUID. Edit the existing `connector.mesh` section.

```console
acpgw mesh interfaces
```

Set one fallback path and the next neighbor on the desktop.

```yaml
connector:
  mesh:
    paths:
      - [pc_desk, pc_mini]
    lan_interfaces:
      - {name: wlan0, network: 192.168.10.0/24}
    peers:
      pc_mini: {discovery: group, group: home, port: 8768}
```

Allow the same path and incoming connections from the client on the mini PC.

```yaml
connector:
  mesh:
    paths:
      - [pc_desk, pc_mini]
    lan_interfaces:
      - {name: eth0, network: 192.168.10.0/24}
    listen: {discovery: group, group: home, port: 8768, max_connections: 4}
```

Each group pair has a single direction. The `listen` group applies to all
incoming neighbors. Each needs its own confirmed pair. List the entire route
on every participant. Discovery stays within the selected IPv4 segment. The
relay uses UDP and TCP 8768 inside this LAN. Keep both ports private. The
[LAN guide](mesh-lan.md) covers multicast, cost and interface selection.

## Check readiness and reachability separately

**Locally on both computers**, use the saved connection and omit
`--dispatcher-url`. The check validates local files and deadlines and may
persist an expiry or withdrawal. It sends no network traffic.

```console
acpgw mesh check
```

Look for your neighbor and `group home`. The next connector launch picks up
the configuration. Wait for the mini PC to connect to the dispatcher. The
connector prefers direct WSS and keeps a working direct session through
address changes on the fallback hop.

**Optionally, on the desktop**, test route 1 over the network. In this example
expect HTTP 401 from the protected endpoint. The probe sends no application
credential and starts no agent.

```console
acpgw mesh check --probe 1
```

| Event | What happens |
|---|---|
| The router assigns a new IP | The next attempt needs a fresh verified answer. No address edit is needed. |
| No matching interface | Check the selected adapter, subnet, client isolation and multicast. Silence does not prove a withdrawal. |
| A journal write is in progress | New requests wait for a verified state. An existing stream has a short window to recheck. |
| Consent is withdrawn locally | The pair stops accepting new requests. A running stream closes on the next permission check, normally once per second. |
| A fallback neighbor lacks active local permission | The current round ends. The next one starts with direct WSS again. An explicit remote denial or failure to establish trust stops the connection. |
| Configuration changes | Check the settings and restart the connector. A new group revision or key requires fresh consent. |
| A certificate or credential disappears, or the clock moves back | Once detected, the connector stops using the old permission. Keep the entire `groups` directory. The next local journal operation applies the stop even if the missing file returns. |

To withdraw discovery on the desktop, run the following local command.

```console
acpgw mesh link revoke home pc_mini
```

On the mini PC use `pc_desk` instead. For a lost PC, revoke its enrollment
and [deliver the group retirement](mesh-groups.md) to the remaining members.
An isolated node learns a new withdrawal only on delivery. Its local
deadline still applies.

A group refusal never selects a manual discovery key. Independently
configured manual pairs and direct WSS retain their own policies. Withdrawing
discovery does not cancel tasks. Check the original ID in
[diagnostics](diagnostics.md) before deciding whether to repeat an action.
