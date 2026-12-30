# A local controller for one report

[Local tasks](../setup/offline.md) · [LAN pairing](../setup/mesh-lan.md) · [Sharing a report](../setup/offline-share.md) · [Returning a result](../setup/offline-delivery.md)

This specification applies to the development branch. A computer can show a
paired foreground client one pre-existing test report without a dispatcher.
The PC chooses the task, peer, permitted actions, network and expiry time.
Its journal owns the result. A phone cannot supply a path, create work,
submit a prompt, reach an agent, publish the result or become a relay
through this protocol.

## What happens if the link drops

```mermaid
sequenceDiagram
    participant C as Controller
    participant P as Paired PC
    participant D as Dispatcher
    C->>P: Show the known task on a fresh connection
    P-->>C: Prepared, allowed actions, session label, time left
    C->>P: User chooses one allowed action with this label
    P->>P: Check the live permission and journal, save the outcome
    P--xC: Reply lost
    C->>P: Show the same task after explicit refresh
    P-->>C: Saved outcome, no second run
    opt Owner selects this result on the PC and both sides allow delivery
        P->>D: Submit the saved report with its original ID
        D-->>P: Acknowledge the stored record
    end
```

A missing reply leaves the outcome unconfirmed. Clear any action buttons
until a new read. Never resubmit the last action on reconnect, rotation,
process restart or a timeout. A locally confirmed count says nothing about
delivery to a dispatcher. A request to the owner to run a task is still
pending until the PC decides. The remote side cannot approve that request.

## Compatibility

Both versions use the existing single-hop, paired LAN discovery and TLS 1.3
with mutual certificate checks. ALPN selects exactly one version per connection.
There is one fresh challenge and one request per connection. A network hint
alone never identifies the PC. A refusal, unknown protocol or failed pin
ends that attempt. Never retry a mutation using another protocol.

| Client | PC | Behavior |
| --- | --- | --- |
| Existing desktop CLI | Old or new | Uses `acpgw-offline-task/1` with its existing rights |
| Controller reading a report | Old | A negotiated v1 response allows display only on this client |
| Controller reading a report | New | Prefers `acpgw-offline-task/2` and displays the PC's current choices |
| Controller taking an action | New | Offers only v2 and returns the label from the viewed session |

A v1 `show` response is identical for the same challenge and task across
six combinations of rights, three access durations and two issuances.
A deadline on the task cannot tell a client whether a button is safe to show.

## Message layout

All offsets start at zero. Integers are unsigned and use network byte order.
The PC sends a fresh 16-byte challenge inside TLS. A v1 request is 33 bytes.
A v2 request is 49 bytes.

| Bytes | Contents |
| --- | --- |
| 0–15 | Challenge from this connection |
| 16–31 | Task ID decoded from its 32 lowercase hexadecimal characters |
| 32 | Report action. 0 reads, 1 reads the local test counters once, 2 cancels, 3 asks the owner to run |
| 33–48 | v2 only. All zero for a read. Otherwise the displayed 16-byte session label |

A v1 reply is 70 bytes. A v2 reply is 115 bytes. Validate the ID, action,
challenge, lengths, state, time bounds and counter ranges before display.

| Bytes | Contents |
| --- | --- |
| 0–32 | Exact echo of the common request prefix |
| 33 | State. 0 prepared, 1 queued, 2 succeeded, 3 failed, 4 cancelled, 5 expired, 6 unknown |
| 34–57 | Creation, deadline and latest change, three 64-bit Unix timestamps in seconds |
| 58–69 | Passed, failed and skipped, three 32-bit counts up to 1,000,000,000 each. All zero outside success |
| 70–85 | Random nonzero label for this foreground share. Independent of the journal generation |
| 86 | Flags. 1 display, 2 run, 4 cancel, 8 request approval, 16 awaiting the PC's decision |
| 87–110 | Access issue, latest possible UTC expiry and time of observation, three 64-bit Unix timestamps |
| 111–114 | Remaining access and task lifetimes in whole seconds, two 16-bit integers |

Action flags reflect the state at observation. The access period is at
most 600 seconds. A task may have a different deadline, up to 900 seconds
from creation. The PC computes remaining time from both elapsed and wall
clocks, rounded down. Never extend those limits using the phone's clock.
Budget for the time spent in the exchange. Hide actions when either limit
is exhausted, time is uncertain, the network changes or the app leaves
the foreground. A saved result can remain readable past the task deadline
while the owner explicitly shares it.

The session label is a check against stale screens. It grants no access.
Even if the task and rights are unchanged, replacing a foreground share
invalidates the old label. The PC still verifies the selected peer, current
certificate, operation, task, deadlines and journal generation for each
request. The existing v1 agent operations are outside the v2 report protocol.

## Reproduce the checks

```sh
uv run --frozen --offline pytest -q tests/unit/test_offline_access.py tests/unit/test_offline_clock.py tests/integration/test_offline_mobile.py tests/integration/test_offline_share.py
```

These tests use temporary profiles, simulated interface changes and local
sockets. Tests that move the wall and elapsed clocks separately check
that a pause cannot extend a button's lifetime. They do not measure Wi-Fi
performance, background reliability or battery use on an Android device.
