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

This example uses an Ubuntu dispatcher, a Windows PC running Hermes Desktop
and a private Telegram bot. Install [uv](https://docs.astral.sh/uv/getting-started/installation/)
and run the following in a terminal on **both machines** for a fresh installation.

```sh
uv tool install --python 3.12 "acp-gateway==0.2.8"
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

[All commands in 0.2.8](https://github.com/Lujker/acp-gateway/blob/v0.2.8/docs/setup/telegram.md) ·
[Recovery guide](docs/setup/telegram-recovery.md)

## Development preview

The [personal task inbox](docs/setup/client-hub.md) in `feature/client-hub`
brings CLI, Telegram and MCP history into one terminal view. Filter for failed
delivery or pending human decisions and open a saved answer by ID. The preview
also includes [OpenAPI for local readers](docs/client-v1.openapi.json) and
domain names for the dispatcher and enrolled computers.

## Versions and support

[Stable 0.2.8](docs/releases/0.2.8.md) improves recovery after a short
disconnect and interrupted Claude Code turns. [Upgrade both ends](docs/setup/update-0.2.8.ru.md)
to enable stream recovery. Back up your data before switching to a development
build. The source branch includes unreleased features.

Hermes Desktop is the recommended starting point. Managed [Codex](docs/setup/codex-managed.md)
and [Claude Code](docs/setup/claude-code-managed.md) are experimental.
[Goose integration](docs/setup/goose-attach.md) and [support limits](docs/project-status.md)
have their own guides.

[Build from source](docs/development.md) · [Roadmap](road-map.md) ·
[Report an issue](https://github.com/Lujker/acp-gateway/issues) · [MIT license](LICENSE)

If ACP Gateway helps you work away from your desk, you can
[**support development via Tribute**](https://web.tribute.tg/d/WsB).
