# ![ACP Gateway](docs/banner.svg)

**English** · [Русский](README.ru.md) &nbsp; / &nbsp; [Website](https://lujker.github.io/acp-gateway/?lang=en) · [Quick start](#quick-start) · [Docs](docs/README.md) · [Releases](https://github.com/Lujker/acp-gateway/releases) · [Support](https://web.tribute.tg/d/WsB)

**Run tasks on your computers from Telegram.** Pick a PC and an agent, review
permission requests on your phone and return to the saved answer later.

[![MIT license](https://img.shields.io/badge/license-MIT-78f3cc)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-9ac7ff)](https://pypi.org/project/acp-gateway/)
[![PyPI](https://img.shields.io/pypi/v/acp-gateway?color=9ac7ff)](https://pypi.org/project/acp-gateway/)
[![Support via Tribute](https://img.shields.io/badge/♥_Support-Tribute-ffb5ce)](https://web.tribute.tg/d/WsB)

## Try a conversation

You left a build running at home. In a private Telegram chat, select the home
PC and ask **“Which test failed in the last build?”** If the agent asks to read
the report, check the file path before allowing it. Lost the reply? Use
`/jobs` to find its ID, then `/result JOB_ID` to read the saved answer.

[**Try the interactive demo**](https://lujker.github.io/acp-gateway/?lang=en) · [Download for offline use](docs/index.html)

Try both approval choices and recover a saved reply in English or Russian.
The example runs in your browser without a bot, account or model call.

## How it works

The same package runs in two roles. Your **dispatcher** stores dialogues,
jobs and results. A **connector** on each PC opens an outbound connection
to the dispatcher. Your agent runs on the PC with its local tools and files.

| Interface | What you can do |
| --- | --- |
| [Telegram](docs/setup/telegram.md) | Choose a PC, agent, dialogue and supported model, send work and review permissions |
| [CLI](docs/setup/interactive.md) | Set up the gateway, inspect jobs and respond to requests |
| [MCP](docs/setup/hermes.md) | Submit tasks and read results. A human handles approvals in Telegram or the CLI |

The gateway is designed for **one trusted owner**. Messages pass through your
chosen channel and dispatcher. Agents may use remote models. Keep credentials
out of chats and leave the owner API on localhost.

## Quick start

> **Upgrading from 0.2.8?** [Back up the dispatcher first](docs/setup/update-0.3.0.ru.md).
> On first startup, 0.3.0 upgrades the database from schema 10 to 12.
> To roll back, restore the previous program and its matching backup.

This example uses an Ubuntu dispatcher, a Windows PC running Hermes Desktop
and a private Telegram bot. Install [uv](https://docs.astral.sh/uv/getting-started/installation/)
and run the following in a terminal on **both machines** for a fresh installation.

```sh
uv tool install --python 3.12 "acp-gateway==0.3.0"
uv tool update-shell
```

Open a new terminal and verify the installation with `acpgw version --json`.

1. **On the server**, run `acpgw setup`. Choose the server role, configure
   a WSS endpoint and add your Telegram ID to the bot allowlist. Explicitly
   [create the owner](docs/setup/connector-pairing.md#dispatcher-owner-bootstrap)
   and start the dispatcher service.
2. **On the PC**, run `acpgw connect`. Enter the owner ID and the dispatcher
   address. Use your domain, such as `gw.example.net`, for the default route
   on port 443. For a custom path, enter the full address, for example
   `wss://gw.example.net/acpgw/connect`. The PC needs no inbound port.
   Compare the request ID, target and verification value in `/pairing`
   with the [local pairing screen](docs/setup/connector-pairing.md#new-connector)
   before approval. Configure [Hermes](docs/setup/hermes-attach.md#interactive-setup-development)
   under the same Windows account and start the connector.
3. **In the bot chat**, send `/start`, select the PC and agent in `/computers`,
   then use `/new`. Ask a question and check `/jobs` for the result.
   Using an agent may incur charges from its model provider.

[Full walkthrough (RU)](docs/setup/self-install-pypi.ru.md) ·
[Docker on a VPS (RU)](docs/setup/vps-docker.ru.md) ·
[Services](docs/setup/service.md) · [Pairing](docs/setup/connector-pairing.md)

## Everyday commands

| Task | Command |
| --- | --- |
| See active jobs | `/jobs active` |
| Find pending approvals | `/approvals` |
| Check delivery of a reply | `/delivery JOB_ID` |
| Read a saved answer | `/result JOB_ID` |
| Return to a dialogue | `/switch ID` |

[All Telegram commands](docs/setup/telegram.md) · [Recovery guide](docs/setup/telegram-recovery.md)

## One inbox for Telegram, CLI and MCP

On the dispatcher, open the [task inbox](docs/setup/client-hub.md) to read
a saved answer, find pending approvals or check which replies may have been
lost. Opening a task leaves its delivery status alone and never repeats a run.

```sh
acpgw inbox -i
acpgw inbox --attention
acpgw inbox --watch --json
```

Use [temporary read-only access](docs/setup/client-hub.md) for a local
client. [OpenAPI](docs/client-v1.openapi.json) describes the available
requests and events. Run `acpgw addresses` to check the advertised WSS
address and computer aliases offline.

## In development · 0.4.0 and 0.5.0

[Pair a browser by QR code](docs/setup/webview.md) to check tasks on your
phone. Device access expires and can be revoked. Task control requires
a separate grant for one computer. The published 0.3.0 packages still
provide the local inbox described above.

**0.5.0** adds [trusted connector routes](docs/setup/mesh.md). If a
computer loses its direct connection, it can reach the same dispatcher
through neighbors you chose. See which path is in use from your phone
or press `m` in `acpgw inbox -i`. Mesh is off by default.

![Example connection from the dispatcher through two relays to the home PC](docs/setup/images/mesh.png)

### If a connection drops

The reliability branch adds a [timeline for each task](docs/setup/client-hub.md#follow-one-task-through-a-disconnect).
You can see where a connection failed, who can answer a pending approval
and whether the PC [saved a final answer](docs/setup/result-recovery.md).
An uncertain operation stays interrupted. Check the original PC before repeating it.

For a lost network path, see [relay diagnostics](docs/setup/mesh.md#mesh-diagnostics).
For a dispatcher process crash on a working host, see
[local standby and backup requirements](docs/setup/standby.md).
These features are under review. The first normal start upgrades the database
to schema 18, including when standby is off.

On the dynamic mesh development branch, a paired PC can
[save a test summary without the dispatcher](docs/setup/offline.md).
This opt-in action runs locally and can return a saved result after a restart.
A second option [finds an approved relay after its IP changes](docs/setup/mesh-lan.md)
on the same LAN. If the dispatcher itself goes down, you can
[share one prepared report with your other PC](docs/setup/offline-share.md)
during a timed session. Only read access is granted by default.
An [experimental Android controller](docs/setup/android-lan.md) can read the
same report over Wi-Fi and recover its ID after a lost reply. Device testing
is still pending.
You can [check a specific Goose or Hermes endpoint](docs/setup/offline-agent.md)
from your other PC without starting a conversation or calling a model.
You can also [send one test report](docs/setup/offline-delivery.md) or
[send one agent check](docs/setup/offline-agent-delivery.md) when the secure
connection returns. Each type needs separate permission on both machines.
While disconnected the connector can [retry sooner after a network change](docs/setup/mesh.md#when-a-connection-returns).
A working session stays on its current route.

On the same branch you can [agree on members and roles for your own PCs](docs/setup/mesh-groups.md).
Both computers confirm the roster. Role checks work offline and leave
network and task permissions unchanged. After both sides
[approve a discovery key](docs/setup/mesh-links.md), you can
[select the group for a LAN hop](docs/setup/mesh-group-lan.md).
The relay can then change addresses without editing the route.
With two relays, [follow the same task through five interruptions](docs/setup/mesh-adaptive.md).
The connector can learn from past connections without background probes.

If you tried an earlier build of this branch, read the
[local journal v2 upgrade notes](docs/setup/offline.md) before updating.
The first access closes old grants and stops pending work.

## Versions and support

[What's new in 0.3.0](docs/releases/0.3.0.md) · [Upgrade and rollback](docs/setup/update-0.3.0.ru.md)

Hermes Desktop is the recommended starting point. Managed [Codex](docs/setup/codex-managed.md)
and [Claude Code](docs/setup/claude-code-managed.md) are experimental.
[Goose integration](docs/setup/goose-attach.md) and [support limits](docs/project-status.md)
have their own guides.

[Build from source](docs/development.md) · [Roadmap](road-map.md) ·
[Report an issue](https://github.com/Lujker/acp-gateway/issues) · [MIT license](LICENSE)

If ACP Gateway helps you work away from your desk, you can
[**support development via Tribute**](https://web.tribute.tg/d/WsB).
