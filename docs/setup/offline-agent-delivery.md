# Send one saved agent check to the dispatcher

[По-русски](offline-agent-delivery.ru.md) · [Check an agent](offline-agent.md) · [Test reports](offline-delivery.md) · [Check a receipt](diagnostics.md)

**Dynamic mesh development branch.** The PC named `home` checked its local
agent while disconnected. You can select one observation for delivery when
WSS is available. The dispatcher can record what happened, even if the
connection drops before the PC receives confirmation. Delivery never runs the
check again. Only the original PC can select a result.

## Set up the two machines

[Verify a backup](standby.md) before the first normal dispatcher start.
This build upgrades the dispatcher to **schema 18** even with delivery
disabled. Existing reports retain their type. Keep a pre-upgrade backup
for rollback. Early PC builds have a [local journal upgrade](offline.md).

Merge the following keys into the existing `connector` sections. Both
permissions default to off. The switches for test reports do not grant
either permission. Use your own certificate paths on the **dispatcher**
running `acpgw serve`. The listener itself needs TLS, even behind a
reverse proxy. Verify the certificate on that hop too.

```yaml
connector:
  enabled: true
  tls_cert: /private/tls/dispatcher.crt
  tls_key: /private/tls/dispatcher.key
  accept_offline_agent_results: true
```

On the **original PC** keep the [selected profile](offline-agent.md)
in the allowed list. Use its saved `wss://` enrollment.

```yaml
connector:
  offline_agent_checks: [lab]
  publish_offline_agent_results: true
```

Apply the settings at the next start of each process. The running connector
and dispatcher negotiate support on each new connection. Older peers keep
their existing capabilities. A [relay](mesh.md) can forward the encrypted
connection. A `relay_only` node cannot select or receive checks for itself.

## Select one ID on home

Use the ID from `offline agent prepare` and an active [local grant](offline.md).
Replace `CHECK_ID` throughout. For a custom configuration put
`--config config.yaml` before the subcommand.

```console
acpgw offline agent show CHECK_ID --explain --json
acpgw offline agent publish CHECK_ID --ttl 900
acpgw offline agent delivery CHECK_ID --json
```

Read the observation first. A `prepared` or `unknown` check cannot be sent.
If a check may still be running, use `show` again with the same ID. The
default delivery window is 900 seconds, adjustable from 1 to 86400.
It ends earlier if the grant runs out or the outcome reaches 24 hours of
age. UTC and elapsed time both apply. Selecting the ID again cannot extend
the deadline or restart delivery.

## Look up the result on the dispatcher

The first command reads one ID. The second lists recent checks for this PC.
Both open the existing database read-only.

```console
acpgw computers agent-checks home --task-id CHECK_ID
acpgw computers agent-checks home
```

```json
[
  {
    "computer": "home",
    "received_at": 1798588825,
    "task_id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "action": "agent-check",
    "state": "failed",
    "created_at": 1798588800,
    "expires_at": 1798588920,
    "updated_at": 1798588803,
    "result": {"endpoint": "unavailable", "model": "unverified"}
  }
]
```

Here the agent was unavailable at `updated_at` on the PC. The dispatcher
recorded the observation at `received_at`. Times are Unix seconds.
`expires_at` was the deadline to **start the check**. It does not describe
the delivery window. A response of `reachable` means the protocol answered.
Other failure codes include `auth-required` and `incompatible`. The check
never calls a model. Model access stays `unverified`. A `cancelled` or
`expired` check carries no observation. This delivery omits the profile
name, agent address, credentials, paths and conversation text.

## If confirmation is missing

| Delivery state | What to do |
| --- | --- |
| `not_published`, `queued` | Check the selected ID, both permissions and the WSS session. |
| `unconfirmed` | Look up this ID. The connector can resend the same result. |
| `delivered` | Storage was confirmed for this attempt. |
| `conflict` | Compare the two records. The dispatcher kept the first result for this ID. |
| `stopped`, `expired` | No attempt was admitted. |
| `stopped_unconfirmed`, `expired_unconfirmed` | Sending has ended. A copy may have arrived. Check the dispatcher. |

To stop future attempts explicitly, run this on the original PC.

```console
acpgw offline agent stop-delivery CHECK_ID
```

An admitted copy can still arrive. The connector retires pending selections
when it observes removal of the profile or permission, including at startup.
It cannot observe a switch turned off and back on while stopped. Use
`stop-delivery` before changing settings. Reconnecting never grants permission.

The dispatcher shares the limit of 512 records per enrollment and 8192
overall with test reports. A full inbox delays new records. Results remain
visible for up to 24 hours after the outcome and at most one day after
receipt. Revoking or rotating the connector credential clears its records.
Backups have their own retention.
