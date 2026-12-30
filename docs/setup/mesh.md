# Reach a computer through trusted connectors

[Русский](mesh.ru.md) · [Device groups](mesh-groups.md) · [Pairing](connector-pairing.md) · [WebView](webview.md) · [Documentation](../README.md)

> Mesh first appeared in 0.5.0 development. Dedicated relays, health reports
> and route quality require the reliability branch. The published 0.3.0
> packages lack these commands. Mesh is off by default. Use only your own computers.

Suppose your home computer `home` can reach a small server `mini` but cannot
open a connection to your dispatcher. The PC opens a protected link to `mini`
and establishes its usual WSS connection to the dispatcher inside that link.
Tasks travel in the opposite direction. Your agent still runs on `home`,
which needs no inbound port.

If `mini` is down, the next path in this example uses the office gateway
`office` and a VPS called `edge`. The map shows the direction of task delivery.

![A task goes from the dispatcher through a VPS and office gateway to a home computer](images/mesh.png)

This example uses fictitious computers and data. The map shows the current
or last known path for the selected PC. The map never scans the network.

If the neighboring PC changes IP addresses, the dynamic mesh branch adds
[opt-in LAN discovery for a pinned pair](mesh-lan.md). Members of your own
group can [use a jointly approved key](mesh-group-lan.md). The static examples
below continue to work without discovery packets.

## How a path is selected

| Event | Connector behavior |
| --- | --- |
| Direct WSS works | Connect directly and leave the relays idle. |
| An address is unreachable or the connection times out | Prefer shorter paths by default and configuration order for ties. [Measured ordering](#choosing-fallbacks-by-link-quality) is optional. |
| A neighbor is busy or cannot reach its next hop | Try the next permitted path. |
| Certificate error, wrong fingerprint, access denial or path refusal | Stop the current selection. Check trust, the exact URL and access rights. |
| Direct service returns | Keep the working connection. Try direct first on the next reconnect. |
| The dispatcher itself stops | Mesh cannot replace it. [Local standby](standby.md) can take over after a process crash on the same host. [Verify PC results](result-recovery.md) before repeating work. |

If a neighbor disconnects between requesting a path and receiving a reply,
the connector retries that same hop once before sending any WSS data. An
explicit refusal or certificate verification error prevents this retry.

Connections originate at the computers. Each entry in `paths` starts at
the source PC and ends at the last connector before the dispatcher. Enter
the **entire** allowed path on each participant. Use one to three relays
without repeats. Each computer may originate up to six fallback paths.
One configuration may contain up to 32 paths in total.

### When a connection returns

A network failure starts a new round after 1, 2, 5, 10 and then 30 seconds.
The delay starts **after** the previous round finishes. A round can try the
direct connection and several approved paths. It never repeats a task.

Starting with the five-second wait, the connector can hear local address
changes on [Windows](https://learn.microsoft.com/en-us/windows/win32/api/netioapi/nf-netioapi-notifyunicastipaddresschange) or local link and address changes on
[Linux](https://github.com/torvalds/linux/blob/master/include/uapi/linux/rtnetlink.h).
It also checks for an interruption of the running timer, such as a resume
from sleep. This step sends no probes. The connector keeps a timestamp,
without storing addresses. If the OS cannot provide events the timer still
works. A reachable dispatcher on an unchanged network may give no signal.

For example, fast failures at 0, 1, 3, 8 and 18 seconds would normally
leave a gap until second 48. A change at second 20 can bring the next
attempt into a short contact before second 27. The connector checks the
signal at most one second apart while waiting and spreads retries over
0.25–3.75 seconds. It allows one early attempt per 15 seconds. Changes
during a dial can only affect the next wait and expire after four seconds.
A timer already overdue after a long pause gets a single staggered retry.
A round already in progress, a late signal or the connection handshake
can still outlast the contact.

The connector stops listening after registration. It leaves an active
session in place. A refusal, a changed identity or a certificate error
requires attention. Check the ID, permissions and certificate before
restarting. If a reply was lost, [check the original result](result-recovery.md)
before starting another task.

## 1. Prepare the computers

Start with two PCs. Both use the same full dispatcher address, such as
`wss://gateway.example.org/acpgw/connect`. The domain, port and path must
match. Give the personal WebView a separate hostname. Keep existing
`config.yaml` settings, including `data_dir`. Place custom `--config` and
`--env-file` options before the command.

The saved explicit URL `wss://host.example` uses the root path `/`.
The shorthand `host.example` defaults to `/connect`. During pairing, enter
the full path explicitly, even for `/`. Environment variables including
`ACPGW_CONNECTOR__MESH` and `ACPGW_DATA_DIR` take precedence over YAML.
Ensure your service has the same effective settings.

- For computers already paired, use the permanent IDs from `acpgw computers status`.
  Your actual IDs might look like `pc_…` instead of `home` or `mini`.
  Display names and the dispatcher's address book aliases do not work here.
- Each relay registers with the dispatcher. A worker also needs a local agent.
  A dedicated relay can forward without one. It accepts neighbors only
  while connected to the dispatcher. Schedule
  changes to working computers for a maintenance window.
- Allow incoming connections to the relay's chosen interface only from its
  neighbors. It needs a reachable TCP port, by default 8768. Set `listen.host`
  to a specific local IP. For `peers`, use an IP or fully qualified DNS name
  resolvable by the dialing PC. ACP Gateway does not modify DNS, NAT or firewalls.

**New PC with no direct route.** Prepare its local configuration, set
`leaf_id: home` inside `connector.mesh` in the example below and create its
certificate with the name `home`. This name is available only on an originating
computer without a listener. Keep `home` first in the same path on its neighbors.
The dispatcher will allocate the real ID later. Neighbors can keep their settings.
With direct access, you can [pair first](connector-pairing.md) and use the
assigned ID without a `leaf_id`.

## 2. Verify each neighbor

Run these commands on `home`.

```console
acpgw mesh init home
acpgw mesh show
```

Run these on `mini`.

```console
acpgw mesh init mini
acpgw mesh show
```

`init` creates a private key and a public certificate valid for a year.
It refuses to overwrite an existing identity. `show` prints the path to
`identity.crt`, its SHA-256 fingerprint and expiry date. Exchange **only**
the public certificates. In this example the copy of the certificate from
`mini` is called `mini.crt` on the home PC, and vice versa. Verify each
fingerprint over a separate trusted channel. Keep `identity.key`, pairing
state and dispatcher credentials private.

On `home`, substitute the complete fingerprint displayed on `mini`.

```console
acpgw mesh trust mini ./mini.crt --fingerprint MINI_SHA256
```

On `mini`, substitute the fingerprint shown on `home`.

```console
acpgw mesh trust home ./home.crt --fingerprint HOME_SHA256
```

## 3. Configure the short path

Add the following settings on `home`. Merge them into any existing
`connector` section. Uncomment `leaf_id` when pairing without an assigned ID.

```yaml
connector:
  mesh:
    # leaf_id: home
    paths:
      - [home, mini]
    peers:
      mini: {host: mini.home.arpa, port: 8768}
```

On `mini`, specify an address of its own network interface. Replace
the example addresses and names throughout with your own.

```yaml
connector:
  mesh:
    # relay_only: true   # Dedicated relay without agents
    paths:
      - [home, mini]
    listen: {host: 192.168.10.8, port: 8768, max_connections: 16}
```

Configure exactly one `peers` entry for each immediate next hop. The
last relay opens the dispatcher address from its own local settings.
A network request cannot supply another destination.

### Dedicated VPS

For a VPS that only forwards traffic, uncomment `relay_only: true` on
`mini`. Start with a separate data directory and an enrolled computer ID.
Use its existing WSS connection or select **advanced credential file** in
`acpgw setup --role connector` with that ID and its private key file.
Use the same ID for `mesh init`. A new applicant with `leaf_id` cannot
accept incoming traffic. Start the dispatcher with relay support first.
An older dispatcher cannot confirm the role and the listener stays closed.

Use an empty `agents` list. Keep dispatcher ingress, remote profiles and
result recovery off here. The relay has no agent sessions, shell, remote
updates or runtime controls. Maintain its software locally. It checks the
same neighbors and complete paths as a worker. Revoking the registration
stops forwarding when the control connection closes. Remove neighbor trust
separately. The map shows the last role reported during this dispatcher run.

## 4. Check and connect

Run this on each computer with a saved connection.

```console
acpgw mesh check
```

To prepare an unpaired computer, supply the endpoint explicitly.

```console
acpgw mesh check --dispatcher-url wss://gateway.example.org/acpgw/connect
```

This local check loads certificates, checks keys and neighbors, and lists
paths in priority order. It does not test reachability or port availability.
Apply the settings on `mini` at its next scheduled connector start. Once
it registers, connect `home`.

If `home` has not yet been paired, run

```console
acpgw connect
```

Choose owner approval. Enter the **full** WSS address including the path,
the owner ID and PC display name. Leave the previous ID empty for a new PC.
Compare both screens and [approve that exact request](connector-pairing.md).
For a rebind that keeps history, enter the actual previous ID even when
the mesh path uses a different name. Mesh disables alternative URL discovery.
If the reply is lost, resume the same request with `acpgw connect`.
If a worker has no local profile yet, set up at least one with `acpgw agents configure`
before starting the connector.

## 5. Add a second path

Check that `office` and `edge` are already paired to this dispatcher.
Create their own certificates and repeat mutual verification for
`home ↔ office` and `office ↔ edge`. Non-adjacent computers do not need
each other's certificates.

Replace the `mesh` block on `home`. Preserve `leaf_id` if you used it
earlier. Leave `mini` unchanged.

```yaml
connector:
  mesh:
    # leaf_id: home
    # report_health: true
    # probe_interval_seconds: 120
    # route_selection: quality
    paths:
      - [home, mini]
      - [home, office, edge]
    peers:
      mini: {host: mini.home.arpa}
      office: {host: office.example.org}
```

On `office`, the first path serves the gateway's own connection. The second
carries the connection from home. This lets the gateway stay registered
through `edge` even if its own direct link is down.

```yaml
connector:
  mesh:
    paths:
      - [office, edge]
      - [home, office, edge]
    peers:
      edge: {host: edge.example.org}
    listen: {host: 192.0.2.10}
```

Allow the same two paths on `edge`.

```yaml
connector:
  mesh:
    paths:
      - [office, edge]
      - [home, office, edge]
    listen: {host: 192.0.2.20}
```

Run `acpgw mesh check` on each PC. Apply changes starting at the dispatcher
end of the chain, first `edge`, then `office`, then `home`. Running connections
do not reload these files. Account for work on every PC using a relay.

## 6. Test a fallback while keeping the working connection

On `home` with a saved connection, check the path numbers. In this example
`0` is direct, `1` goes through `mini`, and `2` goes through `office` and `edge`.
To test the longer path, run

```console
acpgw mesh check --probe 2
```

In `mesh check`, only `--probe` contacts the network. It checks one path to the saved
WSS endpoint using the usual TLS checks, including the saved pin if set.
Neighbors authenticate each other. The PC's dispatcher credential is never sent.
The expected response at a protected entry point is `HTTP 401`. It means
the endpoint is reachable and requires authentication. A proxy can give the
same response. Registration and agent readiness are separate checks. You
cannot combine this option with `--dispatcher-url`.

### Mesh diagnostics

Diagnostics are off by default. Enable them per computer.
Reports require a dispatcher that confirms support. An older dispatcher
continues normal operation without them.

- `report_health: true` reports relay occupancy, last refusal and certificate
  expiry for this node and visible neighbors without additional connections.
  Reports exclude keys and certificate fingerprints.
- `probe_interval_seconds: 120` also enables rotating checks of configured
  standby paths. Use zero to disable checks or 60–3600 seconds between
  starts. Each check uses one path, skipping the working one. Direct WSS
  is a standby when connected via a relay. Each relay admits one check at a
  time. The check yields its slot to new work. It stops at a relay that
  cannot distinguish checks from work. Older relays still forward normal traffic.

The dispatcher keeps the latest report in memory and estimates check times
relative to receipt. Reports normally arrive every 30 seconds. Disconnects
and 90 seconds of silence mark a report stale. Individual checks go stale
after 15 minutes. A check includes TLS setup and the endpoint response.
RTT measures round trips on an established connection.

| Observation | What to check |
|---|---|
| Relay busy | Check active connections and maintenance at that hop. |
| Trust or path refused | Compare paths, neighbor pins, clocks and certificate dates. |
| Exit offline | Check the dispatcher's reachability from the last relay. |
| Cause unknown | Older relays may return a generic failure. Check each segment. |
| Stream overflow | Inspect the task history and stored result. Other streams may still work. |

### Choosing fallbacks by link quality

On an originating PC with two or more fallback paths, uncomment
`probe_interval_seconds: 120` and `route_selection: quality` in the example.
Direct WSS stays first. The order is fixed for one connection attempt.
Working streams stay open and the connector never resubmits commands.

1. The connector uses its own last two checks of each fallback path.
   Both must be less than 15 minutes old. Samples live only in memory.
   Restart, missing data, inconsistent outcomes or unsupported checks leave
   the configured order in place. Peer reports cannot influence selection.
2. Paths that worked twice move ahead of paths that were unavailable twice.
   To pass a reachable neighbor, even a candidate's slower time must beat
   its neighbor's faster time by at least 100 ms and 25%. For example,
   110 and 120 ms beat 700 and 730 ms. A single spike from 110 to 700 ms
   is insufficient.
3. Only locally approved paths, pins and addresses participate. A certificate,
   access or path refusal during connection stops selection. Initial pairing
   and path numbers in `mesh check` keep their original order.

Checks rotate across standby paths. For two fallback paths try 120 seconds.
For six start with 60 seconds. Two rounds must fit inside 15 minutes.
Slow checks and interruptions may still leave insufficient data. WebView
and `acpgw inbox --nodes` show the reason for the last fallback order when
the whole current path is visible. The first choice may have failed.
`unavailable` counts actual failed attempts, including direct WSS.
Before the first relay attempt, the connector logs `order_reason` and
`path_numbers`. Compare the numbers with `mesh check` if every path fails.
To restore the original order, remove `route_selection` or set it to
`configured`. Set the check interval to 0 as well to disable probes.

With [two relays of your own](mesh-adaptive.md), the `feature/dynamic-mesh`
branch also supports `adaptive`. It can learn from existing connection
attempts, keep an unmeasured path in its slot and respect cost boundaries.
Automatic probes are optional.

## 7. See how a task travels

Use [connection diagnostics](diagnostics.md) to compare the age of the last
report, route evidence and delivery without issuing a probe.

On the dispatcher, run

```console
acpgw inbox --nodes --lang en
acpgw inbox -i --lang en
```

Press `m` in the interactive inbox. For a phone, enable the
[personal WebView](webview.md) and grant computer inventory access.

```console
acpgw devices pair Phone --nodes --lang en
```

Open **Computers** and choose a PC. The `--nodes` permission grants
map access. Task control requires separate permissions. Restrict a grant to
one PC with `--computer` to hide the names of relays outside its scope.
The map shows when the PC connected or dropped, an end-to-end round-trip
time (RTT) when measured, and the number of unavailable paths at connection
time. Older connectors may have no route report. After a dispatcher restart
the path will appear only after a new registration.
Expand **Mesh diagnostics** below the map. A single-PC grant hides other
nodes' certificates and standby paths through hidden neighbors. Reports are
the connector's observations. They cannot change the trusted address list.

![A phone shows the last known path while the session waits to reconnect](images/mesh-recovery.png)

When a connection drops, the connector tries to resume existing streams.
If both sides support recovery, the waiting period is bounded to five
minutes. After reconnect, the peers have up to 30 seconds to reclaim a
stream. A process restart or revocation can interrupt this earlier.
If the outcome is unknown, open the original job by ID and check its status
or saved answer. Do not blindly resubmit the same command. There is no
offline task queue or guarantee of execution during an outage.

## Trust and maintenance

Neighbors authenticate each other with TLS 1.3. The inner WSS connection
independently verifies the dispatcher up to its TLS termination point.
A reverse proxy terminating TLS is part of the trusted dispatcher.
Relays can see the path, server address, timing and traffic volume. They can
delay or interrupt traffic. Forwarding grants no access to the PC's bearer
credential, task content or human decisions. Treat reported routes as
diagnostics supplied by the connector. Never use them for authorization.

| Situation | What to check |
| --- | --- |
| PC did not connect | Run `mesh check` at each hop. Check identical URLs, clocks, expiry, listener addresses and the nearest relay's registration. |
| Path refused | Verify the full ordered list of IDs and the fingerprints on both adjacent PCs. Keep TLS checks enabled. |
| Relay busy | Check active connections and maintenance. `max_connections` accepts 1–64 and defaults to 16. |
| Lost device | Revoke the PC credential on the dispatcher. Separately withdraw neighbor trust on adjoining PCs, remove affected paths and its `peer-ID.crt` from `data_dir/mesh`. Restart affected connectors to apply changes. |
| Expiring certificate | Schedule downtime. On the stopped node, secure the old `mesh` directory separately, create a fresh identity with the same ID, then verify neighbors again in both directions. Remove the old trust entry on each neighbor before importing the replacement. |
| Return to direct only | Verify direct access first. Remove `connector.mesh`, keep the separate dispatcher binding, and restart the connector. Remove new fields before downgrading. |

Deleting a file does not close an existing connection. In case of compromise,
isolate the affected PC immediately. Do not restore compromised trust from
backups. Keep private keys in a directory restricted to the connector account.

For background, see the [Python TLS reference](https://docs.python.org/3.12/library/ssl.html)
and [OWASP TLS guidance](https://cheatsheetseries.owasp.org/cheatsheets/Transport_Layer_Security_Cheat_Sheet.html).
