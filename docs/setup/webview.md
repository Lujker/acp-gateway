# Personal WebView

[Русский](webview.ru.md) · [Local inbox](client-hub.md) · [Documentation](../README.md)

> In development since 0.4.0. Use the dispatcher and CLI from this branch.
> The public 0.3.0 packages provide local read access only.

Use your phone or desktop browser to see task status, read a saved answer
or start a new turn on one of your computers. You decide what each device
can access. A grant lasts up to an hour and ends on logout, revocation or a
dispatcher restart. This is a self-hosted web client for a single owner.
Native apps and push delivery after closing the page are separate work.

## Configure an HTTPS origin

Choose a dedicated DNS name and configure TLS on a trusted local reverse
proxy. Add the following section to the dispatcher's `config.yaml`. WebView
is disabled by default.

```yaml
web:
  enabled: true
  origin: https://desk.example.org
  port: 8767
```

The origin is an HTTPS domain with an optional port, without a path or
trailing slash. The internal HTTP listener always binds to `127.0.0.1`.
Choose a port distinct from owner/MCP and connector ingress. Keep the
owner API, MCP and `/client-sessions` private. Give the hostname exclusively
to this client, including across ports. Only serve it over HTTPS externally.

Example [Caddy site](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)
sharing the dispatcher's loopback interface.

```caddyfile
desk.example.org {
    reverse_proxy 127.0.0.1:8767
}
```

Preserve the original Host including any nonstandard port, Origin, Cookie
and Set-Cookie. Disable caching, request body and cookie logging, and
buffering for `/api/v1/events`. Keep certificate validation enabled.

**Docker** runs `gateway` in its own network namespace. A host proxy cannot
use the container's loopback by publishing port 8767. A dedicated, trusted
TLS proxy can share `network_mode: "service:gateway"` and forward only to
`127.0.0.1:8767`. Publish the proxy's TLS port on the gateway service. Protect
that proxy as a local peer since it can also reach the private listener.
See [Compose networking](https://docs.docker.com/compose/how-tos/networking/)
and the [existing Docker deployment](vps-docker.ru.md). These examples
do not modify an existing deployment.

Check configuration before a planned restart. After startup, `addresses`
alone is offline. With `--check` it checks only enabled public WSS and
WebView endpoints with DNS and system certificate validation, without a
credential or redirects. `web-ready` identifies the shell. `auth-required`
indicates an HTTP 401 challenge on an anonymous WSS attempt. It does not
verify the identity or registration of a particular computer.

```console
acpgw config check
acpgw addresses
acpgw addresses --check --json
```

## Pair and revoke

Run one command in a private terminal on the dispatcher. Scan the QR code
or add `--link` for manual entry. Check the displayed name and rights, then
type the six digits on your device into that terminal. Press Enter without
a code to cancel. A link can be claimed once in two minutes. A wrong code
invalidates it. Keep links, comparison codes and screenshots private.

```console
acpgw devices pair Phone
acpgw devices pair Tablet --computer home --channel web --channel telegram --results --nodes --ttl-minutes 30
acpgw devices list
acpgw devices revoke 0123456789abcdef01234567
```

Replace the example ID with the full device ID from the list. Signing out
or revoking access closes the event stream and blocks future requests.
Previously viewed or copied information remains on the device. Running
jobs continue after sign-out. Remove `web` and its approver-channel entry
from the configuration before going back to 0.3.0.

| Option | Scope |
| --- | --- |
| `--channel` | Repeat for `web` (default), `cli`, `mcp` or `telegram`. Each includes status from the selected owner channels across devices. Telegram requires an enrolled and still allowlisted owner chat. |
| `--computer` | A stable computer ID or a configured alias. Required for control. |
| `--results` | Saved prompts and answers, plus optional short previews. |
| `--nodes` | Computer inventory within the grant. |
| `--control` | Launch an advertised agent on the specified PC and manage jobs started by this same grant. Requires `web`. |
| `--approve` | One-time decisions for that grant. Requires `--control --results` and policy opt-in. |
| `--handoff` | Transfer or receive one pending decision. Requires `--approve` on both devices. |
| `--ttl-minutes` | 1–60, default 15. |

## Allow actions

```console
acpgw devices pair WorkPhone --computer home --control --results --nodes
```

A new task runs a real agent and can incur model-provider charges. Only
the latest completed turn can be continued. A new pairing gets a new
identity. The device cannot control earlier sessions or other channels.

To accept one-time decisions, explicitly add `web` to the existing
`policy.approver_channels`. Keep all previously selected channels. Example
for a dispatcher with `cli` as its only current approver.

```yaml
policy:
  approver_channels: [cli, web]
```

```console
acpgw devices pair Reviewer --computer home --results --control --approve
```

Check the action and all parameters before choosing allow once or reject.
An incomplete or masked disclosure cannot be allowed through WebView.
Another authorized human can settle the request first. No persistent
authorization or unattended execution mode is exposed.

The bell enables generic status notifications while the page is open,
subject to browser support and permission. The local `acpgw inbox -i`
also provides attention (`a`), running (`w`), preview (`v`) and grant
details (`i`) shortcuts.

On the 0.5.0 development branch a grant with `--nodes` includes the
[route map](mesh.md) in **Computers**. Choose a PC to see its current or
last known path and when it connected or dropped. In the interactive
terminal inbox, press `m` for the map.

## Open one task on another device

**Copy task link** gives you a URL such as `https://desk.example.org/#task=3419f52be1ab`.
It contains only the task ID. The destination checks its current grant before showing
the task, even outside the first page. A link does not pair devices or grant access.
The list of available approvers and the deadline are a snapshot. Opening a new CLI
watcher after all original watchers left, or adding a Telegram chat, cannot take
over an old request.

To pass one decision to a second browser, pair **both** devices with the same
computer under the web approval policy above. Each device also gains permission
to launch its own tasks and see results for that scope. Only grant this to devices
you trust with those actions.

```console
acpgw devices pair Laptop --computer home --results --control --approve --handoff
acpgw devices pair Phone --computer home --results --control --approve --handoff
```

1. Keep both pages online. On the creating device, open the pending decision,
   choose the recipient, compare its ID in **Device**, and confirm the transfer.
2. Open the task link on the recipient. Only this device can answer this request
   now. The original owner can still stop the task or withdraw the request.
   Withdrawal closes this request without approving it. The agent may continue.
3. The same deadline applies, capped by both grants. Losing either grant or
   45 seconds without device control activity makes the transfer unusable.
   A page refresh after that gap cannot restore it. Restarting clears all grants.
   Other tasks, follow-ups and future decisions stay with their original owner.

## Task history

Open a task and expand **Task history** to see a disconnect, permission
decisions and delivery on one timeline. A status-only session can use it
without reading any prompts or answers. Relay counts, when granted, come
from the connector at the time of the event. The panel loads on demand.
The [terminal view](client-hub.md#follow-one-task-through-a-disconnect)
shows the same facts. History never reissues or acknowledges a task.
If [PC result recovery](result-recovery.md) is enabled, an interrupted task
can also show when the dispatcher received the final answer after a restart.

## Client contract

The owner API and local [bearer contract](../client-v1.openapi.json) stay
on loopback. The web listener exposes its own resources and a cookie-bound
view of the v1 reads. Device names, job IDs and origins are never credentials.

1. The local CLI issues a two-minute invitation under `/client-sessions/pair`.
   The browser removes the one-use URL fragment and posts it as `ticket` to
   `/pair/claim`. The signed-in owner confirms the phone code locally.
   Polling `POST /pair/finish` returns 202 while waiting. Success exchanges
   the temporary proof for a new Secure, HttpOnly, SameSite=Strict, host-only
   session cookie. See [OWASP session guidance](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).
2. Read `GET /api/v1/me` to display the grant. Send its ID as `X-ACP-Device`
   on subsequent fetches, including all control writes. Every POST requires
   the configured Origin, `X-ACP-Client: 1` and `Content-Type: application/json`.
   The server checks authorization after reading the bounded body. See
   [OWASP origin checks](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).
3. Read `/api/v1/tasks`, `/api/v1/tasks/{id}/result` and `/api/v1/nodes`.
   `preview=true` requires `results`. Only finished prompts up to 512 characters
   qualify for a redacted excerpt of at most 120 characters. Treat SSE
   `refresh` events on `/api/v1/events` as hints to re-read current state.
4. Every write under `/control/v1` includes a fresh `request_id` of 32 lowercase
   hexadecimal characters. A matching repeat returns the same receipt, a
   pending request returns 202 and different input using an existing ID
   returns 409. Each grant retains up to 256 operations in memory. If the
   connection breaks, read the receipt and task list. Never automatically
   resend a prompt with an unknown outcome. `POST /logout` ends the grant.

| Path under `/control/v1` | Use |
| --- | --- |
| `GET /agents` | Currently selectable addresses and new-task policy. |
| `POST /tasks` | `agent` and `prompt` (1–6000 characters, subject to policy). |
| `GET /tasks/{id}` | Owned actions, eligible recipients, or the one explicitly transferred decision. |
| `POST /tasks/{id}/handoff` | Owner submits `approval_id`, `target_id` and the selected current `presence`. |
| `POST /tasks/{id}/withdraw` | Owner closes the transfer by `approval_id` without authorizing the action. |
| `POST /tasks/{id}/continue` | A fresh `prompt` against the latest completed turn. |
| `POST /tasks/{id}/cancel` | Stop the owned job. Completed actions may remain in effect. |
| `POST /tasks/{id}/decide` | Specific `approval_id` and `decision` of `allow_once` or `reject_once`. |
| `GET /operations/{request_id}` | Read the in-memory receipt for this grant. |

Approval cards use the server-rendered JSON string in `input_text`.
Display it verbatim next to `kind` and `title`, including in the final
confirmation. Re-parsing can round long numeric identifiers. If `restricted`
is true, the server will refuse an allow decision.

An accepted operation returns `job_id` and `status` at acceptance. Read
the task itself for current state. The browser never supplies an actor,
an upstream session ID, a working directory or a shell command endpoint.
