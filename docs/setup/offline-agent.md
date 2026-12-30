# Check one agent on your other PC without the dispatcher

[По-русски](offline-agent.ru.md) · [Local tasks](offline.md) · [Pair setup](offline-share.md) · [Confirm on the PC](offline-confirm.md)

**Development branch `feature/dynamic-mesh` for Windows and Linux.**
Your mini PC, `mini`, runs Goose or Hermes. The internet goes down.
From a laptop, `home`, you can check whether the agent on `mini` answers.
The check never opens a conversation, sends a prompt, starts an agent
process or calls a model. An agent can answer even when its cloud provider is down.

```mermaid
sequenceDiagram
    participant H as home · laptop
    participant M as mini · connector
    participant A as Agent on mini
    M->>M: Allow one profile and issue an ID
    M->>M: Verify home and select permissions
    H->>M: Find the pair on the LAN and verify both TLS certificates
    H->>M: run with the ID, if authorized
    M->>M: Check the profile and record admission
    M->>A: Goose initialize or Hermes ping
    A-->>M: Protocol response
    M->>M: Save only the status
    M--xH: Connection lost
    H->>M: Find the new address and use show with the same ID
    M-->>H: Recorded status, model unverified
```

Before upgrading an early build, see the v2 journal section in
[Local tasks](offline.md). If elapsed time runs out before the UTC deadline,
the PC stops the pending check as `cancelled`. Moving the clock back cannot
extend the elapsed limit.

## 1. Select the profile on mini

Use a paired connector with a saved connection, its own data directory
and an existing local agent profile. A `relay_only` machine cannot run
these checks. In the existing `connector` section on the original PC,
allow only the names you want to check. The default list is empty.
It accepts up to 16 distinct aliases. This example uses `lab`.

```yaml
connector:
  offline_agent_checks: [lab]
```

The next two examples are **alternatives**. Keep the rest of your
`agents` entries. Use the actual paths, port and settings for your
running agent. Windows requires absolute paths such as `'C:\Users\Alex\Work'`.

**Goose.** Use a numeric loopback address and WSS. Replace
`GOOSE_CERT_SHA256` with the independently verified certificate fingerprint
of Goose. `GOOSE_LOCAL_KEY` names the variable holding the key if required.
The value stays on `mini`. The only agent call is `initialize`.

```yaml
agents:
  - alias: lab
    kind: goose
    url: wss://127.0.0.1:9100/acp
    tls_fingerprint: GOOSE_CERT_SHA256
    secret_env: GOOSE_LOCAL_KEY
    default_cwd: /home/alex/work
```

**Hermes.** Specify the exact local `lock_dir` for the running process,
its role and profile. Use your own trusted machine. Check that the port
owner and private startup record are current. The connector checks the
record against the process response and issues one `ping` RPC.

```yaml
agents:
  - alias: lab
    kind: hermes
    backend: hermes
    default_cwd: /home/alex/work
    hermes:
      role: desktop-serve
      profile: default
      lock_dir: /home/alex/.local/state/hermes/gateway-locks
```

## 2. Try it locally

Run the commands one at a time. Replace `CHECK_ID` with the `task_id`
from `prepare`. Preparation binds the ID to the profile, credentials
and computer enrollment. It only contacts the agent on `run`.

```console
acpgw offline enable --ttl 3600
acpgw offline agent prepare lab --ttl 300 --json
acpgw offline agent run CHECK_ID
acpgw offline agent show CHECK_ID --json
acpgw offline agent list --json
```

The local grant is shared with [reports](offline.md). Repeating `enable`
leaves its expiry unchanged. By default, start the check within 120 seconds.
The permitted range is 1 to 900 seconds, capped by the remaining grant.
After a profile, key or Hermes process change, cancel the old ID and
prepare a new one. You can still look up a recorded outcome locally by ID.

For a saved outcome, `Last update` shows when the computer running the
check last updated the record, in UTC (`updated_at` in JSON). For example,
`Endpoint was reachable` means the agent answered at that check. The agent
may have since disconnected. `show` and `list` read the saved status without
querying the agent or model. Use a new ID for a fresh check.

### Understand a saved check

```console
acpgw offline agent show CHECK_ID --explain
acpgw offline agent show CHECK_ID --explain --json
```

The explanation uses the same saved record and omits the profile name.
`model_access=disabled` describes this action. It cannot call a model.
`model_availability=unverified` means the provider's status is unknown.
The two facts can hold even if the agent answered successfully.

| Admission | Meaning |
| --- | --- |
| `pending` | Prepared. Starting still requires permission. |
| `not-started` | Cancelled or expired before the check. |
| `reserved` | The ID is committed. A check may still be running or may have stopped. Use `show` again with the same ID. |
| `completed` | The PC recorded a response or a connection failure. Look at `endpoint` and `next_step`. |

## 3. Let home read one result

Both of your computers must already be enrolled. Follow the
[pair setup](offline-share.md), including certificate verification and
a separate discovery key from `lan-key`. With the dispatcher offline,
you confirm that both devices belong to you. On each PC check its mesh
name, fingerprint and eligible interfaces.

```console
acpgw mesh show
acpgw mesh interfaces
```

On `mini`, replace `HOME_PIN` with the verified fingerprint of **home**.
Use each PC's own interface name and subnet. Quote adapter GUIDs on
Windows. Keep the terminal open. Access defaults to read-only for 180
seconds, up to 600 seconds within the local grant. This session needs a
direct LAN connection on the selected private IPv4 subnet over UDP and TCP
port 8769. If using `--port`, match the port on both devices.

```console
acpgw offline agent share CHECK_ID --with home --fingerprint HOME_PIN --link eth0 192.168.10.0/24
```

On `home`, query the same ID. If using `leaf_id`, use the mesh certificate
names for both devices.

```console
acpgw offline agent remote mini show CHECK_ID --link wlan0 192.168.10.0/24 --json
acpgw offline agent remote mini show CHECK_ID --link wlan0 192.168.10.0/24 --explain --json
```

## 4. Allow one run or cancellation

On `mini`, press Ctrl+C to stop the previous session. Prepare a **new**
ID and share it before running it. The two flags are independent.
Keep only the ones you need. Only `mini` chooses the profile and issues an ID.

```console
acpgw offline agent prepare lab --ttl 120 --json
acpgw offline agent share CHECK_ID --with home --fingerprint HOME_PIN --link eth0 192.168.10.0/24 --allow-run --allow-cancel
```

On `home`, choose **one** command. Cancellation works before the check starts.

```console
acpgw offline agent remote mini run CHECK_ID --link wlan0 192.168.10.0/24 --json
acpgw offline agent remote mini cancel CHECK_ID --link wlan0 192.168.10.0/24 --json
```

A successful `run` can return the following. The agent alias, address,
fingerprint, working directory, credentials and raw response stay on `mini`.

```json
{
  "action": "agent-check",
  "computer": "mini",
  "task_id": "17201d628efe4a7e9ef36c9d7ddc9ccc",
  "state": "succeeded",
  "created_at": 1798531200,
  "expires_at": 1798531320,
  "updated_at": 1798531214,
  "result": {"endpoint": "reachable", "model": "unverified"}
}
```

| What you see | What it means |
| --- | --- |
| `reachable` | The agent answered as expected. Model availability remains `unverified`. |
| `auth-required` | Check the local credentials and pinned fingerprint. |
| `unavailable` | No response, connection refused or timeout. |
| `incompatible` | The expected protocol could not be verified. |
| `unknown` | Admission was recorded. The check may be running or interrupted. This ID cannot run again. |
| No verified result | The request may have arrived. Use `show` with the same ID, locally on `mini` if needed. |

After an IP change in the same subnet, `show` discovers the PC again.
Another subnet needs explicit permission. If the LAN blocks multicast or
isolates clients, only local access may work. Restarting the terminal
requires a new grant to the other PC.

## 5. End access

Press Ctrl+C to stop `share`. The first command on `mini` cancels one pending
check. The second revokes the shared local grant and cancels **all** checks
and report tasks that have yet to start.

```console
acpgw offline agent cancel CHECK_ID
acpgw offline disable
```

An admitted check may finish locally. To stop future checks for a profile,
remove it from `offline_agent_checks`. The PC keeps up to 128 checks.
Terminal entries are removed on journal activity after 24 hours. Avoid
restoring an old snapshot of the entire offline directory, which could
restore spent permissions. Run checks in the foreground. With separate permission on
both machines the original PC can [send one saved check to the dispatcher](offline-agent-delivery.md).
