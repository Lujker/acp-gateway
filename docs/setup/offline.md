# Read a local test report without the dispatcher

[По-русски](offline.ru.md) · [Pair a computer](connector-pairing.md) · [Recover a normal task](result-recovery.md)

**Development branch `feature/dynamic-mesh`.** Off by default.
Suppose your home PC finished its tests while the dispatcher was offline.
As the local owner you can save the three counters from a completed report,
restart the connector and look up the same outcome by ID after the input
file changes. This action never launches a test, shell or model. The local
report commands below keep your data on this PC.
For a short, explicit session on a private LAN, see
[share one task with your other PC](offline-share.md).
You can separately [select a result for the dispatcher](offline-delivery.md).
The same local grant allows an [agent check](offline-agent.md) if you
explicitly list the profile in `connector.offline_agent_checks`.

> **Earlier builds of this branch.** The first access upgrades the local
> journal to v2 and closes old grants. Read “Local journal v2 upgrade”
> below before updating.

## Who gets access

| Action | Required permission | Who sees the result |
| --- | --- | --- |
| Read a report | Run `offline enable`, then prepare and run a task on the original PC | The owner on the original PC |
| Read in the background | Also enable `offline_worker` and queue the specific ID | The result stays on the original PC |
| Check an agent | List the profile in `offline_agent_checks`, prepare a separate ID and run the check | The PC shows protocol status. No model is called |
| Share one ID | Verify the fingerprint and open a temporary `share` session | The selected PC can read one outcome. Running and cancelling need separate flags |
| Deliver a test report | Enable `publish_offline_results` on the PC and `accept_offline_results` on the dispatcher, then select a report ID | The dispatcher administrator sees that report summary |
| [Deliver an agent check](offline-agent-delivery.md) | Enable `publish_offline_agent_results` on the PC and `accept_offline_agent_results` on the dispatcher, then select a check ID | The administrator sees one saved status without the profile name |

`offline disable` closes the local grant, the second PC's access and future
send attempts. A copy already handed off may arrive. The connector keeps its
regular enrollment and [discovery settings](mesh-lan.md). Reading a single
report locally needs no mesh setup.

## Try it once

Use Windows or Linux, a local agent profile and a saved connector connection
with access to its key under the same OS account. A `relay_only` machine
cannot accept tasks. To select a specific configuration, put it first, as
in `acpgw --config config.yaml offline status`. A one-off action works with
both the connector process and dispatcher stopped.

```console
acpgw offline status
acpgw offline enable --ttl 3600 --json
```

Check the `computer` and copy the absolute `report_path`. For a plain path
without JSON escaping, use `acpgw offline status`. Place `--json` after
the action. The grant defaults to an hour, up to 86,400 seconds. Repeating
`enable` leaves a live grant's expiry unchanged.

The only input is `offline/test-report.json` in the data directory. Supply
one UTF-8 object up to 1024 bytes with exactly three integer counters
between 0 and 1,000,000,000. Your test process can produce it. For a first
trial run this Python 3 example, then paste the plain path when prompted.
It refuses to overwrite an existing report.

```python
import json
import os
from pathlib import Path

path = Path(input("report_path: ").strip())
if not path.is_absolute() or path.name != "test-report.json":
    raise ValueError("Check report_path")
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
    stream.write(json.dumps({"passed": 47, "failed": 1, "skipped": 2}).encode())
```

```console
acpgw offline prepare --ttl 120 --json
```

Replace `TASK_ID` in each command with the returned `task_id`.
An ID allows one read of the report as it exists at execution time.
Start strictly before `expires_at` (UTC Unix seconds). The default and
maximum window are 900 seconds, capped by the remaining grant.

```console
acpgw offline run TASK_ID
acpgw offline show TASK_ID --json
acpgw offline results --json
```

Expect `succeeded` and `{"passed": 47, "failed": 1, "skipped": 2}` under
`result`. The report was read successfully. One of the tests in the report
failed. Running the same ID again returns its saved outcome. Use `list` to
find a forgotten ID and `results` to read retained outcomes including
uncertain ones. Both operations are local.

For saved outcomes, `Last update` is the record's update time in UTC on
the computer that owns the task (`updated_at` in JSON). The tests may
have run earlier. Reading the same ID leaves this time unchanged.

## How expiry works

When a journal exists, `remaining_seconds` in `offline status --json`
estimates the maximum whole seconds left on the local grant, rounded up
at the time of the check. The PC enforces two limits, UTC and elapsed time
according to its system counter. As soon as either limit is reached, the
action can no longer start. Closing the app or waiting for the network
adds no time. The counter readings stay on the PC.

| Event | Outcome |
| --- | --- |
| Prepared at 10:00:00 UTC for 120 seconds | Start strictly before 10:02:00 UTC and before 120 seconds have elapsed. |
| 120 seconds elapsed, the clock still reads 10:01:58 UTC | The PC stops the pending action as `cancelled`. |
| The clock reads 10:02:00 UTC, only 119 seconds elapsed | The UTC deadline has passed. The state is `expired`. |
| Admission before expiry, answer later | The result can still be saved and checked by the original ID. |

The connector uses `CLOCK_BOOTTIME` on Linux and `QueryPerformanceCounter`
on Windows to include time asleep. Physical sleep and reboot tests are
still pending.

If the counter falls below the saved value, the PC closes the old grant.
This also applies when UTC moves backwards at the same time. Access stays
blocked while UTC is below the last recorded time. You can still revoke
the grant with `offline disable` even if the clock is wrong.

A busy or unavailable journal can prevent durable revocation. Close the
temporary session, restore access to the journal and check `offline status`.
Repeat `offline disable` if needed. Before issuing a new grant, check the
clock and look up the original IDs. Recovery depends on the OS clocks and
journal integrity. It cannot cover a full rollback, manipulation of both
clocks or a reboot indistinguishable from normal readings.

### Local journal v2 upgrade

This affects earlier development builds of this branch. The first
access to a v1 journal, including `status` or the background queue,
upgrades it to v2. Close old sessions on the PC and keep a consistent
copy of the directory for comparison before upgrading. An older client
will no longer open this journal.

Recorded outcomes and `unknown` survive within retention. V1 cannot
establish time remaining. Pending tasks and agent checks are cancelled,
temporary access ends and pending deliveries stop. For `stopped_unconfirmed`,
check the dispatcher for a copy. After checking, enable local work again
if needed. The separate dispatcher database upgrade is covered in
[the delivery guide](offline-delivery.md).

## Queue work for the connector

Add the following option to the existing `connector` section. Use the same
profile at the next normal start of the connector. A live local grant is
also required.

```yaml
connector:
  offline_worker: true
```

```console
acpgw offline prepare --json
acpgw offline queue TASK_ID
acpgw offline list
```

Use the **new** ID here. The running connector consumes only `queued`
tasks even while disconnected. Time continues to pass during maintenance
and while the connector is stopped. The foreground `run` command cannot
take over a queued ID. To cancel one unstarted task or revoke the whole
grant, use the corresponding command.

```console
acpgw offline cancel TASK_ID
acpgw offline disable
```

`disable` revokes local permission and cancels all `prepared` and `queued`
tasks. A read that has begun may finish. If busy, check the original ID
and retry revocation. To stop the background checks, remove
`offline_worker` and restart the connector when convenient. Changing this
flag alone leaves the queue in place. It could resume before the deadline.

## If something goes wrong

| State | Action |
| --- | --- |
| `prepared` / `queued` | Start a prepared task, wait for the queue or cancel before it starts. |
| `succeeded` | Read the saved result. |
| `failed` | Check the report format, location and permissions. Prepare a new ID after fixing the input. |
| `cancelled` / `expired` | This ID is closed. A new task needs an explicit decision. |
| `unknown` | Admission was recorded but the outcome is uncertain. Check the original PC. There is no automatic retry. |

Exit code 0 means the command succeeded, including a successful lookup of
a failed task. For `run` or `queue`, 2 means the task did not succeed or
enter the queue as requested. Grant or journal rejection returns 1.
After a storage error, use `show` on the same ID. Restore correct local
time if the clock moved backwards. You can still revoke permission with
a broken clock or a missing key.

## Local storage and recovery

- Use the dedicated `offline` directory on a local disk. On Linux use
  directory mode `0700` and file mode `0600`. Windows requires private
  access for the owner and trusted system accounts. Avoid shared storage,
  links and file substitutions.
- The journal holds at most 512 tasks. Outcomes are removed on access
  24 hours after their last change. The input file stays with the owner.
  Outcomes remain readable by the same enrollment after the grant expires.
  After `disable`, re-enable the original enrollment to read them.
  Revoke the old grant before changing computer ID, key, dispatcher address
  or certificate pin. A different enrollment cannot access old results.
- Keep `tasks.db`, `tasks.lock` and SQLite side files together. Restoring
  an older database alone trips the revision check. Rolling the **entire
  directory** back together cannot be detected locally. When restoring a
  PC, leave the worker off, preserve a copy for inspection and revoke the
  grant before starting the connector. If integrity checks fail, keep the
  queue off until the records are reconciled. Never delete the database
  to bypass an error.
