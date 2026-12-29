# Read a PC result after a dispatcher restart

[Русский](result-recovery.ru.md) · [Task inbox](client-hub.md) · [WebView](webview.md) · [Mesh](mesh.md)

Development branch only. This feature is off by default. It requires a matching
dispatcher and connector with WSS, stream resume and the result extension.
An older peer can continue the normal live interaction without this protection.

## Decide whether to enable storage

Use this only on a trusted PC. It creates a private SQLite database in
`result-recovery/turns.db` under the connector data directory. It can contain
sensitive answer text in readable form. Gateway redaction applies to recognized
secrets. It cannot recognize every private fact a model might include. The
database relies on local account permissions. It has no application-level
encryption. Scope local backups accordingly.

Back up the dispatcher database consistently before upgrading to schema 16.
This also applies when [local process standby](standby.md) is off.
A rollback needs the matching pre-upgrade database and binary. Reconcile
pending deliveries before resuming the sender.

Merge the following setting into the existing configuration **on both ends**.
Keep the existing listener, agent definitions and TLS settings. Apply changes
during a planned restart with no active turns.

```yaml
connector:
  result_recovery: true
```

The connector requires a private directory. On POSIX it must belong to the
service user and disallow group and other access. On Windows the service
account needs a private ACL. An unsafe directory or a link fails setup.
When support is negotiated, the PC must reserve a record before forwarding
a tracked prompt. A full or unwritable journal can prevent new tracked turns.

## What happens during a failure

1. The dispatcher binds one attempt to a job, owner, enrollment generation,
   agent, stream and native session before transfer. The connector keeps this
   metadata outside the ACP prompt. A replay of the same relay frame is
   deduplicated. A second reservation of the same job is refused.
2. The PC stores only a non-empty final text answer from a matching
   `end_turn`, up to 8192 UTF-8 bytes after redaction. Oversized, cancelled,
   failed or partial responses have no recoverable answer. The journal
   excludes prompts, tool arguments, thoughts and permission RPCs.
3. After a restart the dispatcher marks unfinished jobs `interrupted`. When
   the same enrollment returns, it may ask for that specific attempt.
   A changed owner, profile, endpoint, credential or expired binding prevents
   recovery. A short link outage still uses normal stream resume first.
4. Only after committing the answer does the dispatcher acknowledge it. The PC
   clears its answer and keeps a spent marker until expiry. Lost receipts are
   safe to repeat. The protocol has no command to rerun an agent.
5. The PC holds at most 4096 records including spent markers. Results expire
   within 24 hours of reservation. Cleanup runs at startup, on reservation and
   every five minutes while enabled. Offline and disabled installations may
   retain expired files until cleanup runs again. Saved dispatcher answers
   follow job retention.

## Read the result

Open **Task history** in WebView or run `acpgw inbox JOB_ID --timeline`.
A new `result_recovered` event appears alongside the original interruption.
Read the answer with `acpgw inbox JOB_ID`, the existing Telegram chat's
`/result JOB_ID`, or the original MCP thread's result tool. The versioned API
adds `recovered_at` on affected tasks. Only clients with `results` may read
the text. The original delivery and permission audit remain untouched.

An interrupted job without a recovered answer is still uncertain. A tool may
already have acted. Check the original PC before issuing any new command.
After reconnection an old stream that the dispatcher cannot reclaim has only
a limited window to finish. A PC power loss before the final write can leave
no result to recover.
