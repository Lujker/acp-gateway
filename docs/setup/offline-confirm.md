# Ask the other PC for a single local decision

[По-русски](offline-confirm.ru.md) · [Pair your computers](offline-share.md) · [Choose an agent](offline-agent.md)

**Development branch `feature/dynamic-mesh` on both computers.** Use this
when you want to check one request on the computer that will perform it.
Someone must be at that computer. The dispatcher can be offline.

Suppose `home` is the laptop and `mini` holds the test report.
The devices share a local network and you have already verified their
identities. Prepare one [report](offline.md) on `mini`. Keep its task ID.
For a [local agent check](offline-agent.md) use the second example below.

| What the owner chooses on mini | What home can do |
|---|---|
| Plain `share` | Read the saved state |
| `share --confirm-run` | Read and ask once. The owner decides on mini |
| `share --allow-run` | Read and start the prepared task directly |
| Optional `--allow-cancel` | Also cancel before the start |

The two run modes are mutually exclusive. Approval applies to a single ID
during one foreground session. It gives no shell or model access.

## 1. Share the prepared report

On `mini`, replace `TASK_ID` and `HOME_PIN` with the prepared ID and the
verified fingerprint of `home`. Use the actual interface and subnet on
each PC. The terminal must be interactive. Leave it open.

```console
acpgw offline share TASK_ID --with home --fingerprint HOME_PIN --link eth0 192.168.10.0/24 --confirm-run
```

On `home`, ask once.

```console
acpgw offline remote mini request TASK_ID --link wlan0 192.168.10.0/24 --json
```

The reply carries `"state":"prepared"` and `"confirmation":"requested"`.
It acknowledges the question. Execution still needs a decision. A lost
reply can leave a question visible on `mini`. Reconnect with `show`.

## 2. Decide on mini

Check both computer names, the action and the full ID. For an agent
check, verify the local profile too. Type the six characters printed in
this terminal and press Enter. Keep the code on this PC. Press Enter
without a code to decline.

The decision window lasts **up to 30 seconds from receipt**. The task,
share and local permission can expire sooner. An incorrect answer,
timeout or closed session grants nothing. The same share cannot ask a
second time. Declining leaves an otherwise unchanged task prepared.
Use local `cancel` to cancel the task itself.

```mermaid
sequenceDiagram
    participant H as home
    participant M as mini
    actor O as Owner at mini
    H->>M: request ID
    M-->>H: Question received
    M->>O: Check peer, ID and action
    O->>M: Local answer
    M->>M: Check authority and time again
    opt Approved and still prepared
        M->>M: Record admission, read once, save result
    end
    H->>M: show ID in a new connection
    M-->>H: Current state of this ID
```

## 3. Read the result

On `home`, use the original ID even after a connection loss.

```console
acpgw offline remote mini show TASK_ID --link wlan0 192.168.10.0/24 --json
```

A `prepared` snapshot alone cannot tell you whether the owner is still
reading the question. If the share ended, check the ID locally on `mini`
or share it again for reading. A status of `unknown` means the task might
have started. Preserve that ID and investigate on the original PC.
Approving after a disconnect can still run the action. Closing the share
cannot undo work that already started.

## Instead, check one agent

Prepare a separate `CHECK_ID` on `mini` using an allowed profile.
Use the same decision flow. Start the first command on `mini` and use
the next two on `home`, with the local decision between them.

```console
acpgw offline agent share CHECK_ID --with home --fingerprint HOME_PIN --link eth0 192.168.10.0/24 --confirm-run
acpgw offline agent remote mini request CHECK_ID --link wlan0 192.168.10.0/24 --json
acpgw offline agent remote mini show CHECK_ID --link wlan0 192.168.10.0/24 --json
```

An endpoint can be reachable while its cloud provider is offline.
`model: unverified` means the check made no model call. No prompt,
local profile or approval code is sent to the laptop. Press Ctrl+C on
`mini` to end the share. Older versions do not support `request`. Keep
read-only access when the other end cannot confirm this mode.
