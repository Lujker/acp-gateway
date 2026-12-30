# Deliver one offline test report to the dispatcher

[По-русски](offline-delivery.ru.md) · [Prepare a report](offline.md) · [Two PCs without the server](offline-share.md) · [Local agent checks](offline-agent.md)

**Dynamic mesh development branch.** Your home PC finished its tests while
the dispatcher was offline. You select one result. In the morning the
dispatcher shows its ID, state and three counts. The rest stay on the PC.
Reconnecting by itself never publishes a result.
[Agent checks](offline-agent-delivery.md) need their own permissions and commands.

```mermaid
sequenceDiagram
    participant PC as Home PC
    participant D as Dispatcher
    participant DB as Dispatcher database
    Note over PC: Disconnected. Outcome saved.
    PC->>PC: publish TASK_ID
    PC->>D: WSS reconnect and capability offer
    D-->>PC: Supported for this connection
    PC->>D: Selected outcome
    D->>DB: Computer + credential generation + ID
    DB-->>D: Committed
    D--xPC: Acknowledgement lost
    PC->>D: New session and attempt, same outcome
    D->>DB: Compare with saved record
    DB-->>D: Match
    D-->>PC: Acknowledge this attempt
    Note over PC: delivered
```

When upgrading an early connector build, first read about the
[local journal v2 upgrade](offline.md). The PC checks both UTC and elapsed
time before transmission, including time spent waiting in the queue.
Expiry establishes nothing about the arrival of an earlier copy.

## Enable both ends

[Verify a backup](standby.md) before the first normal start. This branch
upgrades the dispatcher to **schema 18** even with delivery disabled.
Rolling back to the previous version requires a compatible data backup.
Use an enrolled PC, a saved `wss://` endpoint and the regular dispatcher
`acpgw serve` with secure connector ingress already configured.
The standalone `acpgw dispatcher` command only handles registration.

Allow incoming reports in the existing `connector` section **on the dispatcher**.
Keep other settings. Substitute your actual certificate and key paths.
The listener itself must use TLS. If a reverse proxy terminates TLS,
configure a second TLS connection from the proxy to the dispatcher
with certificate verification. Keep incoming reports off when using
plain WS on that hop. Proxy headers do not establish channel security.

```yaml
connector:
  enabled: true
  tls_cert: /private/tls/dispatcher.crt
  tls_key: /private/tls/dispatcher.key
  accept_offline_results: true
```

In that section **on the PC**, allow sending.

```yaml
connector:
  publish_offline_results: true
```

Both options default to off. Changes take effect at the next start of each
process. Older peers keep working without this feature. No new port is
needed. A `relay_only` node cannot publish or accept reports for itself.
On an [approved route](mesh.md) an intermediate hop forwards the encrypted
WSS connection.

## Choose a result

On the original PC, take the ID from the [local journal](offline.md).
You need a current local grant. A previously shared task is eligible too.
Check that the task has reached a final state. For a custom profile put
`--config config.yaml` before the subcommand.

```console
acpgw offline results --json
acpgw offline publish TASK_ID --ttl 900
acpgw offline delivery TASK_ID --json
```

The running connector sends the record on a new or existing connection
that negotiated support. The default lifetime is 900 seconds, with a range
of 1 to 86400. It ends earlier if the grant expires or the outcome reaches
24 hours of age. Repeating `publish` cannot extend a deadline or undo a stop.
[Check the local grant](offline.md) on the PC.

Inspect results locally on the dispatcher. Replace `home` with the computer's
registered ID, including when a different `leaf_id` is used on the LAN.

```console
acpgw computers reports home --task-id TASK_ID
acpgw computers reports home
```

A sample answer for the first command follows.

```json
[
  {
    "computer": "home",
    "received_at": 1798000061,
    "task_id": "d78c75ad4f7445db90a509bae6f82512",
    "action": "test-report",
    "state": "succeeded",
    "created_at": 1798000000,
    "expires_at": 1798000120,
    "updated_at": 1798000025,
    "result": {"passed": 47, "failed": 1, "skipped": 2}
  }
]
```

`succeeded` means the PC read the report. One test failed in this example.
Timestamps are Unix seconds. The dispatcher supplies `received_at`.
The PC supplies the others. Outcomes marked `failed`, `expired`, `cancelled`
or `unknown` carry no counts. A delivered `unknown` still requires checking
the original computer.

## Check or stop delivery

| `delivery` | What it means |
| --- | --- |
| `not_published` | No delivery was requested for this ID. |
| `queued` | Waiting for a suitable session. No acknowledgement yet. |
| `unconfirmed` | An attempt was admitted. A copy may have reached the dispatcher. |
| `delivered` | The dispatcher confirmed storage. The record may expire or be removed later. |
| `conflict` | The dispatcher already holds a different result for this ID. It kept the original. Check both machines. |
| `stopped`, `expired` | Delivery stopped or expired before any attempt. |
| `stopped_unconfirmed`, `expired_unconfirmed` | No further attempts. Look up the ID on the dispatcher. |

```console
acpgw offline stop-delivery TASK_ID
```

Stopping prevents future attempts. A copy already handed to the writer
cannot be recalled. `acpgw offline disable` stops further attempts for
all tasks and cancels work that has not started. If the journal is busy,
check state again. Revoke the local grant before changing enrollment.

## Limits

- The channel accepts only the task ID, action, state, timestamps and,
  on success, three counts. No prompt, file contents, paths, command
  authority, new conversation or re-execution. These are counts reported
  by the PC. The dispatcher cannot independently verify the tests.
- Acknowledgements belong to one connection, attempt and task. An identical
  copy gets a fresh acknowledgement. If the database is busy or the link
  drops, the same outcome can be sent again before the deadline. Check
  both clocks. Clock errors may prevent delivery.
- Test reports and agent checks share a limit of 512 records per enrollment, 8192 in total.
  At capacity a new record must wait for space. Reports remain visible
  for up to 24 hours after the outcome and at most one day after receipt.
  Cleanup runs in batches. Revocation or credential rotation deletes that
  PC's records. Backups have their own retention.
- The local inspection command opens an existing database read-only and
  never migrates it. Reports are available to the local administrator.
  They stay outside [agent task history](result-recovery.md).
