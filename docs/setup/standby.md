# Recover from a local dispatcher crash

[Русский](standby.ru.md) · [Task history](client-hub.md) · [PC results](result-recovery.md) · [Mesh](mesh.md)

**Development branch only.** This optional mode covers the loss of one
dispatcher process on a working machine. The published 0.3.0 package has no
standby command. No service is installed or reconfigured by enabling the flag.

For example, the dispatcher exits while a home PC is finishing a task.
A waiting process on the **same host** can reopen the same history and take
over the same listener addresses. When the home PC reconnects, a saved final
answer may become available. An interrupted task is never submitted again.

## Before the first start

The first ordinary start of this branch upgrades the dispatcher database
to **schema 18**, even with standby disabled. Finish work and approvals,
pause incoming requests and check uncertain deliveries before an upgrade.
Keep the previous binary and a consistent private backup of the data,
configuration, enrollment keys, pins and managed sessions. Use a SQLite
backup or stop all writers and back up the full directory. A copy of
`gateway.db` alone can omit recent WAL transactions. Verify that the backup
can be read before proceeding.

Use one native Linux or Windows installation, one trusted account and one
private, absolute data directory. On Linux use a supported local filesystem
such as ext4 or XFS, with directory mode 0700 and file mode 0600. In WSL use
the Linux filesystem. On Windows use a fixed local drive with private ACLs.
Keep the database, side files, `daemon.lock` and `dispatcher.guard` in place.
Do not use a network share, a synchronized folder, a link, a container or
a second VM. Keep owner endpoints private. Do not expose `/standby/check`
through a proxy.

Choose one restart policy. If your service manager already restarts a failed
dispatcher, keep that policy or plan a change before using a waiting process.
Do not run the steps below beside a live managed instance.

## Arm one observer

1. Merge this flag into the existing dispatcher configuration. Preserve
   existing ports, agents, keys, channels and listener settings.

```yaml
gateway:
  local_standby: true
```

2. Check the configuration and run the primary in the first terminal.

```console
acpgw config check
acpgw serve
```

3. In a second terminal under the same account, use the same installation,
   working directory, configuration and environment. If you use `--config`
   or `--env-file`, pass the same paths before each command. Check
   `gateway.standby` for `primary` and `ready`, then leave the observer running.

```console
acpgw status
acpgw serve --standby
```

The observer prints `Standby armed` after authenticating the live primary
on loopback and opening an OS handle to that process. The check uses fresh
challenge data bound to the current run. It sends no owner bearer, agent
credential or reusable access grant. The observer has no application
listener, agent, Telegram poller or installation lease while waiting.
The status of the primary shows its own role and phase. Check the second
terminal to see whether an observer is actually waiting.

## What will happen

| Event | Outcome |
| --- | --- |
| The network fails, a relay disconnects or the primary stops responding | The observer waits. A timeout gives it no right to serve. |
| The primary shuts down normally or exits while reserved for maintenance | The observer disarms. Start it again after the primary is ready. |
| The enrolled process crashes while ready | One process may acquire both exclusive locks, recheck the run and promote once. Others cannot serve the same directory. |
| The configuration, credentials, installation, guard, database identity or generation changes | The previous enrollment is unusable. Inspect the active configuration before starting a new observer. |
| The database is unavailable, corrupt, out of date, outside WAL mode or missing its original nonempty WAL | Promotion fails. Inspect the existing history and backup. A standby never creates or migrates a replacement database. |
| The entire machine, disk or OS fails | Both processes are unavailable. A separate host cannot claim ownership through mesh. |

The primary records its run in SQLite and arms the local guard only after
startup. Normal shutdown and maintenance withdraw eligibility in both places.
Promotion checks the current schema, database integrity and foreign keys,
then atomically replaces the previous ready generation before starting any
channel. An interrupted promotion can require a manual primary restart.

If storage fails during a maintenance reservation, admissions remain blocked.
Inspect `acpgw maintenance status`. Repair storage and check that no update
is running. Use the original reservation to resume. If its token was lost,
the owner can explicitly run `acpgw maintenance resume --force` after these checks.
Do not force a restart with only the checkpoint file. It may show a completed
delivery as pending or omit a recent revocation.

## After a takeover

Check `acpgw status` for `promoted` and `ready`. Reconnect clients and pair
personal devices again. Old grants and pending human decisions cannot be
reused. The original observer is now the primary. To restore standby coverage,
arm another observer against this live process.

```console
acpgw inbox --attention
acpgw inbox JOB_ID --timeline
```

Replace `JOB_ID` with the actual task ID. A saved result is available only
when [result recovery](result-recovery.md) was enabled and negotiated on
both ends before the interruption. The interrupted status remains in the
history. Without a verified result, check the original computer for side
effects before deciding whether to send another command.

## Disable or roll back

End the waiting command first, then stop the active process normally.
Remove `local_standby` or set it to `false` and run the same binary normally.
This keeps the history at schema 18. Never delete locks to force activation.

For a binary rollback, retain the current data for reconciliation, stop all
writers and restore the matching pre-upgrade backup and installation together.
Do not edit the schema number. Check pending deliveries, PC enrollments and
work completed since the backup before resuming incoming requests.
