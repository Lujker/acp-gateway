# Find the last confirmed step

[По-русски](diagnostics.ru.md) · [Network map](mesh.md) · [Device access](client-hub.md)

**Dynamic mesh development branch.** Keep the ID when an answer goes missing.
Start with the latest evidence you can read. None of these commands runs a
task, calls a model or selects a result for delivery.

## When the dispatcher answers

```console
acpgw inbox --nodes --explain --lang en
acpgw inbox --channel telegram --explain --lang en --limit 5
acpgw inbox JOB_ID --explain --lang en
```

The first command reads computer status. The next two read task metadata.
Replace `JOB_ID` with an ID from the list. These two examples show separate
records at the same point in time.

```text
Computer  ·  home
  Device   online
  Contact   health report · 25s ago
  Path   via relay
    Two successes raised a path's priority
    · direct / transport / 50s ago / 8 ms
      Timed out. Check connectivity and proxy timeouts.
    · via relay / response / 50s ago / same path / 8 ms
      WSS responded · no login attempted
  Agent and model unverified. No task selected.

Task  ·  job_1
  Execution   completed · 12s ago
  Delivery   Telegram · failed
  Check delivery separately. Do not rerun the task.
```

Contact shows the latest visible evidence, either a health report or
registration of the current session. Other packets may have arrived in
between. A disconnect recorded for an old credential cannot establish
contact. A computer can be online while its agent is unavailable. The
second observation shows that a task finished and delivery failed.
It cannot establish why Telegram failed or tie that task to the first record.

| Observation | Meaning |
|---|---|
| Direct or relay | An offline computer shows its last known path. An older client can omit it. |
| Order and “same path” | The order describes the last fallback choice. A matching sample covers that route. A hidden hop prevents comparison. |
| Stale sample | The computer disconnected, the report aged out, the sample is at least 15 minutes old or the clock is unreliable. Do not rely on it for the current address. |
| Refusal, TLS failure or timeout | Check permissions and certificates after a refusal. Silence alone cannot establish Wi-Fi isolation, a server outage or revocation. |
| No sample | This path has no automatic check. Its response time is unknown. The [owned neighbors example](mesh-adaptive.md) shows how a real connection can still inform the next choice. |
| WSS responded | The probe received an authentication challenge. It leaves login, execution and access to a model unverified. |

Open **Mesh diagnostics** on the WebView computer map. In this example
with test data, the direct check timed out. The `office → edge` path
answered in 131 ms. The path through `edge` alone has no sample and the
response through `laptop` is too old to describe the current connection.
Check labels list hops from the connector to the dispatcher. The [map](mesh.md)
shows tasks traveling in the opposite direction.

![Four different transport observations in WebView](images/mesh-checks.png)

`inbox` explicitly calls the API once for metadata. Owner access also opens
and closes a temporary session. With `--device-file` only the delegated
credential is used. Inventory needs `nodes`. No `results` permission or
message contents are needed. If closing the temporary session cannot be
confirmed, check `acpgw devices list`. The snapshot may already have
printed. Omit `--watch`, `-i` and `--timeline` when
using `--explain`.

For a missing LAN neighbor check the receiving PC's log. The
[listener codes](mesh-lan.md) distinguish a missing interface,
a port conflict and a failed multicast join. A restored local listener
does not confirm contact with a peer.

## When the dispatcher or its receipt is missing

On the original PC find the local ID for the [agent check](offline-agent.md)
or [test report](offline.md). Substitute it for `CHECK_ID` or `REPORT_ID`
and use the relevant command. Local IDs are separate from inbox job IDs.

```console
acpgw offline agent delivery CHECK_ID --explain --lang en
acpgw offline delivery REPORT_ID --explain --lang en
```

The local journal applies its usual expiry and permission checks. First
access to an older journal can upgrade it. No network connection is needed.
A check can confirm that the agent answered at that time. Model calls
are disabled for that check.

After [explicit publication](offline-agent-delivery.md), look up the same
ID and record type on the dispatcher machine. Local read access requires
a matching database version. The dispatcher service can be stopped.

```console
acpgw computers agent-checks home --task-id CHECK_ID --explain --lang en
acpgw computers reports home --task-id REPORT_ID --explain --lang en
```

| PC | Dispatcher | Meaning |
|---|---|---|
| `not_published` | No visible copy | The PC has no publication record for this ID. |
| `queued` | No visible copy | The PC saved the selection. Delivery remains unconfirmed. |
| `unconfirmed` | `stored` | The dispatcher committed the copy. Its receipt may have been lost. Compare the same ID. |
| `stopped_unconfirmed` or `expired_unconfirmed` | Unknown | Further attempts have stopped. An earlier copy may have arrived. |
| `delivered` | No visible copy | The PC got a receipt. The record may have expired or become inaccessible after rotation. |

The PC timestamps execution and the dispatcher timestamps receipt. Clock skew
affects ages. An update dated later than receipt has an unknown execution
age. Do not estimate network delay from these values. Cancellation
before execution and stopping delivery are separate actions. Check the same
ID if the outcome is uncertain. Relays do not store copies in this mode.

## For another client

Add `--json` to any of the commands with `--explain`. Version 1 returns
`observations` and a task pagination cursor `next_before`. The `source`
is `node`, `task`, `connector` or `receipt`. Observations have separate
`device`, `path`, `endpoint`, `model_access`, `model_availability`,
`execution`, `channel` and `delivery` fields. Missing status is `unknown`.
Ages are in seconds or `null` if unavailable. An explicitly uncertain
task delivery sets `receipt_uncertain` to `true`. A stored copy alone
cannot prove the PC received its confirmation.
