# How the connector chooses between two of your relays

[Русский](mesh-adaptive.ru.md) · [One relay](mesh-group-lan.md) · [Diagnostics](diagnostics.md)

**Windows and Linux on `feature/dynamic-mesh`.** Suppose your desktop
has two approved paths to the dispatcher. Your mini PC uses the local
provider and your laptop can reach the internet through another uplink.
All three computers belong to you and share a LAN. Only the dispatcher
needs a stable address.

```mermaid
flowchart LR
    W["pc_desk · desktop"] -. "0 · direct first" .-> D["Dispatcher"]
    W -- "1 · pair key" --> A["pc_mini · mini PC"]
    W -- "2 · separate key" --> B["pc_spare · laptop"]
    A -- "local provider" --> D
    B -- "other uplink" --> D
```

## What happens during an outage

The connector tries direct WSS first. If the network path fails, it chooses
one fallback order for the round. In `adaptive` mode it can use evidence
from its own earlier connections. The following example ran on local test
connections with simulated address changes.

| Event | Attempts after the break | What you see |
|---|---|---|
| The mini PC is unavailable | 0 → 1 → 2 | The laptop worked once. |
| The mini PC is still unavailable at the next break | 0 → 1 → 2 | Each pair now has two consistent results. |
| The mini PC returns while the stream is healthy | None | The stream stays on the laptop. |
| Another break on the same network | 0 → 2 | The laptop can go first. Its path number is still 2. |
| The desktop gets a different address | 0 → 1 | The connector needs fresh observations for this network. |
| Direct WSS works at the next break | 0 | No neighbor lookup is needed. |

In this example one agent request survived five interruptions. Resumption
depends on both ends retaining the session. If a receipt is missing, look
up the original ID in [diagnostics](diagnostics.md). A new path does not
resubmit the task.

## Prepare three computers

Each computer needs a separate active pairing and the same saved dispatcher
WSS address. As in the [single-relay guide](mesh-group-lan.md), verify
certificates with each neighbor and prepare private directories.
Substitute the real registered IDs for those in the example.

On the dispatcher, create the invitation from three registrations.

```console
acpgw mesh group invite home --member exchange/desk.reg worker --member exchange/mini.reg relay --member exchange/spare.reg relay --ttl 3600 --out exchange/three.invite
```

On all three computers, verify the same document, code and roles. Collect
all three votes and apply the result on each computer using the
[group instructions](mesh-groups.md). Adding a member requires fresh
consent for the new revision.

[Exchange pair consent](mesh-links.md) twice. Start with
`pc_desk → pc_mini`, then repeat for `pc_desk → pc_spare`. Change the
relay ID and use fresh filenames for the second exchange. Each pair must
have its own key and show `ready` at both ends. Relays do not need each
other's keys. Decide separately which networks and costs each PC can use.

## Configure the paths once

Substitute your actual interfaces and exact subnet. On the **desktop**,
declare both paths. In this example their costs are equal.

```yaml
connector:
  mesh:
    route_selection: adaptive
    fallback_costs: {pc_mini: 0, pc_spare: 0}
    paths:
      - [pc_desk, pc_mini]
      - [pc_desk, pc_spare]
    lan_interfaces:
      - {name: wlan0, network: 192.168.10.0/24}
    peers:
      pc_mini: {discovery: group, group: home, port: 8768}
      pc_spare: {discovery: group, group: home, port: 8768}
```

On the **mini PC**, allow only the first path.

```yaml
connector:
  mesh:
    paths:
      - [pc_desk, pc_mini]
    lan_interfaces:
      - {name: eth0, network: 192.168.10.0/24}
    listen: {discovery: group, group: home, port: 8768, max_connections: 4}
```

On the **laptop**, allow only the second path.

```yaml
connector:
  mesh:
    paths:
      - [pc_desk, pc_spare]
    lan_interfaces:
      - {name: wlan0, network: 192.168.10.0/24}
    listen: {discovery: group, group: home, port: 8768, max_connections: 4}
```

On each PC check the adapter names and the local settings.

```console
acpgw mesh interfaces
acpgw mesh check
```

On the desktop look for `Adaptive order`, `Passive only`, two fixed path
numbers and their costs. The next launch picks up the configuration.
Each relay has to connect to the dispatcher before it can forward.
Optionally check both network paths from the desktop. An explicit probe
uses the original number even after the order changes.

```console
acpgw mesh check --probe 1
acpgw mesh check --probe 2
```

## How to read the measurements

- The example needs no background probes. If you separately enable
  `probe_interval_seconds`, automatic probes still skip LAN discovery.
  A real fallback attempt or an explicit `--probe` can request a neighbor
  address. A manual probe runs in its own process.
- A comparison needs two consistent observations less than 15 minutes
  old. Full registrations compare with registrations, and automatic
  probes with automatic probes. Other devices' reports, task content and
  model response times do not participate.
- Two successes can move ahead of two transport failures. For two usable
  paths even the slower time of the candidate must beat the faster time
  of the other by at least 100 ms and 25%. A third path with no measurements
  keeps its position. New promotions are at least one minute apart.
- `fallback_costs` sets comparison boundaries by first hop, from 0 to 100.
  An omitted neighbor has cost 0. Giving the laptop cost 20 keeps it after
  the mini PC even when it is faster. Configured order is preserved across
  different costs. Traffic can still use the laptop when the first path
  fails. Remove the path if you must prohibit that traffic. The separate
  `lan_interfaces[].cost` selects the local adapter for one neighbor.
- Samples live in memory. A changed set of local addresses, a detected
  suspend gap or an unreadable interface list clears the measurements.
  Two networks with identical addresses and no OS notice may look alike.
  The connector still requests a fresh neighbor address.
- An explicit remote denial or a trust failure stops the connection. A
  missing local group permission ends the current round. A recorded time
  never grants access.

To restore manual ordering remove `fallback_costs` and `route_selection`.
Before using an older build also check [group journal compatibility](mesh-links.md).
Existing `configured` and `quality` modes retain their rules.
