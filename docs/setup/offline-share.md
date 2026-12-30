# Read one result from a second PC while the dispatcher is down

[По-русски](offline-share.ru.md) · [Local task](offline.md) · [Pair setup](mesh-lan.md) · [Check one agent](offline-agent.md) · [Confirm on the PC](offline-confirm.md)

**Development branch `feature/dynamic-mesh` for Windows and Linux.**
Your tests finished on `mini` without internet access. You are nearby with
your other computer, `home`, on the same LAN. You can temporarily share
one report that you prepared on `mini`. The session has no shell, model
calls, access to other tasks or access to other files. Mesh membership
alone grants no task permissions.
If the second device is a phone, follow [the Android guide](android-lan.md).

```mermaid
sequenceDiagram
    participant H as home · your other PC
    participant M as mini · report owner
    participant J as Journal on mini
    M->>J: Prepare one ID
    M->>M: Confirm home, rights and expiry
    H->>M: Find the pair on an approved subnet
    M-->>H: Answer from the current IP
    H->>M: Verify both certificates
    M-->>H: Fresh connection challenge
    H->>M: Authorized run with the challenge and ID
    M->>J: Record admission before reading
    M->>J: Store result
    M--xH: Reply lost
    H->>M: New connection, show with the same ID
    M->>J: Read the saved outcome
    M-->>H: Three counts from the journal
```

When upgrading an early build, see the [local journal v2 notes](offline.md).
A session ends by its own limit or the remaining local grant, whichever
comes first. Both UTC and elapsed time apply.

## 1. Prepare both of your computers

Each computer needs a saved enrollment, a local profile and its own key.
A `relay_only` machine cannot participate. Use the computer IDs from the mesh certificates.
They usually match the enrolled IDs. If you have a `leaf_id`, use that
name for contact. The remote `computer` field uses this mesh name too.
The local journal stays bound to the enrollment. Verify fingerprints
directly with each device. Complete the first
section of the [pair discovery guide](mesh-lan.md), including the private
`lan-key` file exchange. You can skip the relay configuration and `paths`
for this task. While disconnected, **you** verify that both computers
belong to you. The software cannot check account ownership with the server.

Check the local ID, fingerprint and eligible adapters on **each** computer.

```console
acpgw mesh show
acpgw mesh interfaces
```

Replace the example adapters and subnet with your values. Check the subnet
in your OS network settings. Quote any Windows adapter GUID, including
the braces. Each `--link` specifies an adapter and its exact private IPv4
subnet. Select one to four links in preference order per computer.
When a device changes its IP within the subnet, the next request can
find it again. A new subnet needs explicit authorization.

## 2. Try a read-only session first

On `mini`, enable [local tasks](offline.md) and supply the completed
`test-report.json` as described there. Prepare a task and run it locally.
Replace `TASK_ID` with the returned `task_id` and `HOME_PIN` with the
verified fingerprint from `mesh show` **on the other PC**.

```console
acpgw offline enable --ttl 3600
acpgw offline prepare --ttl 300 --json
acpgw offline run TASK_ID
acpgw offline share TASK_ID --with home --fingerprint HOME_PIN --link eth0 192.168.10.0/24
```

Keep the terminal open. The session defaults to 180 seconds, up to 600
seconds, capped by the remaining local permission. This explicit action
opens a temporary listener. Both computers need a direct LAN path over UDP
and TCP on port 8769. To change it, specify the same `--port` on each side.
Discovery uses the local group 239.255.87.68. IP addresses and timing are
visible on the network. Multicast filtering or wireless client isolation
may prevent contact.

On `home`, request that same task ID.

```console
acpgw offline remote mini show TASK_ID --link wlan0 192.168.10.0/24 --json
```

Look for `mini` under `computer`, the original task ID, `succeeded` and
the `passed`, `failed`, `skipped` counts. No other task IDs, file paths or
file contents are sent. End the session by pressing Ctrl+C on `mini`.

## 3. Permit one report read or cancellation

Prepare a **new ID** on `mini`. This time skip the local `run`. Enable
only the permissions you need. The following example permits both actions.

```console
acpgw offline prepare --ttl 120 --json
acpgw offline share TASK_ID --with home --fingerprint HOME_PIN --link eth0 192.168.10.0/24 --ttl 300 --allow-run --allow-cancel
```

On `home`, use the **new** ID and choose one action. To read the report
as it exists at the time of execution, run this command.

```console
acpgw offline remote mini run TASK_ID --link wlan0 192.168.10.0/24 --json
```

To cancel before execution, choose the following command instead.

```console
acpgw offline remote mini cancel TASK_ID --link wlan0 192.168.10.0/24 --json
```

A cancellation that arrives first remains in the journal. This example
allows 120 seconds to start. An earlier result remains readable through
the end of the session. For another read-only session, use the same ID,
valid local permission on `mini` and `share` without the action flags.

## 4. Recover by ID

| Observation | Action |
| --- | --- |
| Lost reply | Use only `remote mini show` with the same ID. Open another read-only session on `mini` if needed. |
| `unknown` | Admission was recorded. Inspect `mini` for evidence. The ID cannot execute again. |
| `expired` or `cancelled` | The ID is closed. An old permission or duplicate packet cannot revive it. |
| Access unavailable | Check rights, fingerprints, adapters, subnets, clocks and expiry. Avoid unconfirmed targets. |

Exit 0 means the request was confirmed. For `run` and `cancel`, exit 2
means the state is known but the requested outcome was not reached. Exit
1 means there is no verified answer. Check state before any new action.
There is no automatic forwarding through a relay or the dispatcher.

Ctrl+C stops only this session. A new grant on the same journal supersedes
the previous one. To revoke **all** offline permission and cancel pending
tasks on `mini`, run this command there.

```console
acpgw offline disable
```

If the journal is busy, check state and retry revocation on the PC.
Revocation cannot recall a response already queued for sending. A read
that already started may have completed. Server-side revocation is unknown
during a partition. This prototype does not sync grants or history with
the dispatcher. Results are [retained locally for up to 24 hours](offline.md).
The two profiles were tested on loopback. Router and radio acceptance
remain open.

The original PC can separately [send one outcome to the dispatcher](offline-delivery.md).
A peer in this session cannot request that transfer.
