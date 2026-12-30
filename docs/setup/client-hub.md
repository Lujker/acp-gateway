# Personal task inbox

[Русский](client-hub.ru.md) · [Documentation](../README.md) · [OpenAPI](../client-v1.openapi.json)

> The inbox is available in 0.3.0. Task history and
> [PC result recovery](result-recovery.md) require the development branch.
> Use matching client and dispatcher versions.
> Before upgrading an existing dispatcher, read the
> [database backup and rollback guide](update-0.3.0.ru.md).

Find a task that finished while Telegram was disconnected, read the saved answer
and leave the delivery record untouched. The inbox runs locally on the dispatcher.
Use the normal owner configuration or a separate reader file.

```console
acpgw inbox -i
acpgw inbox --attention
acpgw inbox --channel telegram --delivery unknown
acpgw inbox 2b34ac56d7e8
```

Open **inbox** in `acpgw menu` or run `acpgw inbox -i`. Choose a row by number
and press Enter to return. Use `n` and `p` to page through older and newer tasks,
`r` to reopen the first page, and `q` to exit. Local time appears in the
terminal. Use `--lang en` or `--lang ru` and set `NO_COLOR` to suppress color.

| Question | Command |
| --- | --- |
| What needs a decision or investigation? | `acpgw inbox --attention` |
| Which tasks are still running? | `acpgw inbox --status running` |
| What happened on one computer? | `acpgw inbox --computer home` |
| What ran on one agent? | `acpgw inbox --agent home/codex` |
| Which computers and agents are available? | `acpgw inbox --nodes` |
| [Did the task finish before delivery failed?](diagnostics.md) | `acpgw inbox JOB_ID --explain` |
| Can I watch for changes? | `acpgw inbox --watch --limit 10` |
| How can another program consume updates? | `acpgw inbox --attention --watch --json` |

`completed` describes the agent turn. `delivered` means Telegram acknowledged all
parts, with no read receipt implied. For `unknown`, the message may have arrived.
Read the saved turn by ID. The inbox never resubmits a prompt, acknowledges a
delivery, or makes an approval decision. A waiting indicator directs you to your
existing human approval channel. Pending tasks also include `approval_windows`
with live channels and their deadline. An empty channel list means nobody can
answer right now. A read does not open an approval stream. See
[per-decision browser handoff](webview.md#open-one-task-on-another-device).

## Follow one task through a disconnect

```console
acpgw inbox 3419f52be1ab --timeline
acpgw inbox 3419f52be1ab --timeline --json
```

In the interactive inbox, enter `t 1` for the first row. History is available
with list access, even while the turn runs. The result remains a separate read.
A queued prompt shows that the dispatcher accepted it for transfer. A restored
stream shows that the link returned. Neither proves that a tool ran. An agent
can finish its turn after a tool was declined. If delivery is unconfirmed,
check the original task before considering a new request.

The client shows the start, the most recent 64 transitions, and known final
facts. Equal timestamps preserve recorded order. With `nodes`, a connector's
report can add a relay count, including zero for direct. Missing counts mean
no visible report. History never copies today's route to older jobs. Legacy
delivery times may be unknown. Expiring an audit also removes its decision
from history. Job retention removes all associated history.

The first dispatcher start on this branch migrates the database to schema 18. Keep a consistent
pre-upgrade backup before rollout. To roll back, restore the matching database
and application together. Check pending deliveries before resuming the sender.

## Separate reader sessions

The owner CLI normally issues a temporary reader scoped to the requested view
and revokes it on exit. A one-shot session lasts at most one minute, browsing or
watching up to 15 minutes. A separate local client only needs its own short-lived
file. Anyone who can read the file can use its permissions. Protect the owner
configuration separately using OS permissions.

Create a private directory outside the repository and synced folders. On Linux
use `mkdir -m 700 ~/.acpgw-readers`. In PowerShell use
`New-Item -ItemType Directory -Path "$env:LOCALAPPDATA\acpgw-readers"`.
Change to that directory. The CLI checks permissions and refuses to replace
existing files. In the owner terminal, issue a reader and inspect its grants.

```console
acpgw devices issue reader --out ./reader.json
acpgw devices list
```

In a separate terminal on the same host, use `acpgw inbox --device-file ./reader.json`.
This mode skips the owner's config and `.env`. The default grant covers only CLI
task metadata for 15 minutes. To read saved prompts and answers add `--results`.
To read computer inventory add `--nodes`. Repeat `--channel` to combine sources.

```console
acpgw devices issue desktop --channel cli --channel telegram --computer home --results --nodes --ttl-minutes 10 --out ./desktop.json
acpgw inbox --device-file ./desktop.json --json
acpgw devices revoke DEVICE_ID
```

Use the ID shown by `devices list`. Revocation closes event subscriptions.
Expiration and dispatcher restarts also invalidate access. The file remains on
disk. Lifetime is 1–60 minutes with up to 32 simultaneous sessions. The name
is a label. A label or device ID alone cannot authenticate a request.

CLI and MCP refer to the local owner's history in each channel. Telegram access
requires an enabled channel, a [bootstrapped owner](connector-pairing.md) and
private chat IDs present in both the owner profile and the configured allowlist.
Unavailable Telegram access drops out of a combined grant. A request with no
remaining channel fails. Read `/api/v1/me` for the effective permissions.
Treat prompts, answers and exported JSON as private even after secret masking.

## Dispatcher address and computer names

Use the server's **addresses** setup section or merge these values into its
existing configuration. The example uses a TLS reverse proxy on the same host.

```yaml
gateway:
  host: 127.0.0.1
  port: 8765
connector:
  enabled: true
  host: 127.0.0.1
  port: 8766
  connect_path: /acpgw/connect
  public_url: gateway.example.org
  aliases:
    desk.example.org: home
    lab.example.org: work
```

```console
acpgw addresses --json
acpgw config check
acpgw sessions --agent desk.example.org/codex
acpgw inbox --computer desk.example.org
```

`acpgw addresses` reads configuration offline. DNS, certificate provisioning and
the proxy remain external. A bare public domain implies WSS and inherits the
listener path. Provide a complete URL such as `wss://gateway.example.org:8443/team`
for a proxy that rewrites the path.

| External WebSocket route | Internal listener in this example |
| --- | --- |
| `wss://gateway.example.org/acpgw/connect` | `ws://127.0.0.1:8766/acpgw/connect` |
| `wss://gateway.example.org/acpgw/connect/pair` | `ws://127.0.0.1:8766/acpgw/connect/pair` |

Forward only the connector route and the pairing route when pairing is enabled.
Keep the owner API, MCP, `/api/v1` and port 8765 local. Enter the full WSS URL
in `acpgw connect` on each PC. The explicit `--dispatcher-url` option also accepts
a bare domain and defaults to `wss://` and `/connect` in that form.
See [pairing and discovery](connector-pairing.md#connecting-by-domain-name).

Computer names are configured locally on the dispatcher. ASCII domains, including
Punycode, are case-insensitive. They resolve directly to stable IDs without DNS,
access to new machines or inbound ports on those PCs. Try
`/computers id desk.example.org`, `/agent desk.example.org/codex` or
`/new desk.example.org/codex` in Telegram. Check the ID before submitting work.
Sessions, access controls and credentials stay bound to the stable ID.
Direct WSS is the default. Development version 0.5.0 adds
[optional paths through trusted connectors](mesh.md). For the selected
device grant, use `acpgw inbox --nodes` or press `m` in the interactive
inbox to see the available routes.

## Client contract

[OpenAPI 3.1](../client-v1.openapi.json) describes the read-only v1 surface.
A local process reads `version` (1), `host`, `port` and `token` from its protected
file. Use a direct loopback connection with `Authorization: Bearer <device-token>`.
Disable environment proxies and redirect following. Keep the token out of URLs,
logs, process arguments and browser storage. Browser-origin and forwarded requests
are rejected here. [Personal WebView](webview.md) uses a separate
HTTPS listener and a scoped cookie after QR pairing.

| GET under `/api/v1` | Response |
| --- | --- |
| `/me` | Device ID, effective sources, computer restriction, permissions and expiry |
| `/tasks` | Newest first, at most 50 rows, plus `next_before` or null |
| `/tasks/{job_id}` | One visible task including delivery and `needs_approval` |
| `/tasks/{job_id}/result` | Retained prompt and saved answer, including a confirmed PC result tagged with `recovered_at`. Requires `results` |
| `/tasks/{job_id}/timeline` | Status-only history, scoped like the list. Events have `source`, `kind`, nullable `at` and optional `hops`. Check `truncated` before assuming completeness |
| `/nodes` | Granted computers, names, state, online agents and optional `link`. Requires `nodes` |
| `/events` | Server-sent refresh hints for visible tasks |
| `/openapi.json` | The runtime client schema |

In 0.5.0, `link.via` lists relay IDs in outbound order, starting at the PC.
An empty list means direct, a null list means unknown and a null entry
hides an out-of-scope relay. `unavailable` counts unavailable paths when
connecting. `since` is the connection or disconnection time. `latency_ms`
is the measured round-trip time when online, if available. `recovering`
indicates parked streams. Disabled computers have no link information.
Never use a connector's diagnostic report to grant access.

Combine `channel`, `status`, `agent`, `computer`, `delivery` and `attention=true`.
The last filter includes failed or interrupted turns, pending human decisions and
failed or unknown delivery. Pass `next_before` as `before` with the same filters and
`limit` (default 20). If a cursor disappears, refresh the first page.

```http
GET /api/v1/tasks?channel=telegram&attention=true&limit=10 HTTP/1.1
Host: 127.0.0.1:8765
Authorization: Bearer <device-token>
```

The events stream starts with `event: refresh` and `data: {"reason":"snapshot"}`.
Later hints carry `{"reason":"changed"}`. Fetch the current page on each hint.
After the first change, bursts coalesce to at most one hint every 1.25 seconds
per stream. A reconnect always starts with a fresh snapshot hint.
There is no event replay or raw agent payload. Refresh the node list separately.
`--watch --json` writes one JSON object per changed first page, including the
initial page. Ctrl+C stops the watcher. On stream termination, reopen the inbox
with a valid session. Up to two streams and 120 requests per minute per device.

| HTTP | Client response |
| --- | --- |
| 401 | Obtain a fresh device grant |
| 403 | Check the local connection, channel and permissions |
| 404 | Refresh the list. Hidden tasks and missing tasks look the same |
| 409 | Wait for the task to finish before reading its result |
| 422 | Correct the filters. Duplicate and unknown list parameters are rejected |
| 429 | Reduce activity and respect `Retry-After` when present |
| 503 | Wait for dispatcher startup to finish |

For client development, `uv run --frozen python scripts/client_schema.py --check`
compares the checked-in schema with a local in-memory instance. Omit `--check`
to refresh the file after an intentional contract change. Review the diff before
generating SDKs.
