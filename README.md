# ACP Gateway

**Ask an agent on your computer to do a task from Telegram.** Review approval
requests on your phone and come back to the saved answer later.

[![MIT license](https://img.shields.io/badge/license-MIT-78f3cc)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-blue.svg)](pyproject.toml)
[![PyPI](https://img.shields.io/pypi/v/acp-gateway)](https://pypi.org/project/acp-gateway/)
[![Support via Tribute](https://img.shields.io/badge/♥_Support-Tribute-ffb5ce)](https://web.tribute.tg/d/WsB)

[Quick start](#quick-start) · [Telegram commands](docs/setup/telegram.md) · [Documentation](docs/README.md) · [Releases](https://github.com/Lujker/acp-gateway/releases)

## From your phone to your PC

Suppose you left a test run on your home computer. Open the bot, select
that computer and ask Hermes which test failed. Review any access request
in the chat. If you miss the notification, retrieve the answer with
`/result JOB_ID` without submitting the task twice.

```mermaid
flowchart LR
    TG[Telegram] --> D[Your dispatcher]
    CLI[CLI] --> D
    MCP[MCP] --> D
    D <--> H[Home PC · connector + agent]
    D <--> W[Work PC · connector + agent]
```

Each connector opens an outbound connection. Agents run on their own machines.
Your dispatcher stores dialogues, jobs and results. Keep it under your control.

| Interface | What you can do |
| --- | --- |
| Telegram | Pick a PC and dialogue, send tasks, review approvals and retrieve results |
| CLI | Configure the gateway, inspect jobs and respond to approvals |
| MCP | Submit tasks and read results. Human approvals stay in Telegram or CLI |

## Quick start

Start with **one owner**, a dispatcher on Ubuntu, a Windows PC running
Hermes Desktop and a private Telegram bot. Managed Codex and Claude Code
are experimental. [Check support and limitations](docs/project-status.md).

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run
the following on **both machines** for a fresh installation.

```sh
uv tool install --python 3.12 "acp-gateway==0.2.8"
uv tool update-shell
```

Reopen the terminal if needed. Check the version with `acpgw version --json`.

1. **On the server**, run `acpgw setup`. Configure the listener, owner and
   [Telegram allowlist](docs/setup/telegram.md). Keep the owner API on loopback.
   Start the dispatcher and provide a WSS endpoint for the connector.
2. **On the PC**, run `acpgw connect`. Verify and approve the
   [pairing request](docs/setup/connector-pairing.md), then
   [configure Hermes](docs/setup/windows-connector.md).
3. **In a private bot chat**, send `/start`, select the PC and agent in
   `/computers`, then send `/new`. Ask a question and check `/jobs` for the result.

[Full walkthrough (RU)](docs/setup/self-install-pypi.ru.md) ·
[Docker dispatcher (RU)](docs/setup/vps-docker.ru.md) ·
[Maintenance and recovery](docs/setup/maintenance.md)

## Already installed?

[Stable 0.2.8](docs/releases/0.2.8.md) improves recovery after a short
disconnect and interrupted Claude Code turns. [Upgrade both ends](docs/setup/update-0.2.8.ru.md)
for recovery support. Development builds on `main` include unreleased changes.
Keep a backup before trying a newer database schema.

| If you need to… | Use |
| --- | --- |
| Find a running task | `/jobs active` |
| Check whether a reply was delivered | `/delivery JOB_ID` |
| Read a saved answer | `/result JOB_ID` |
| Return to an existing dialogue | `/switch ID` |

## Development and support

[Build from source](docs/development.md) · [Roadmap](road-map.md) ·
[Report an issue](https://github.com/Lujker/acp-gateway/issues) · [MIT license](LICENSE)

If ACP Gateway helps you work away from your desk, you can
[support development via Tribute](https://web.tribute.tg/d/WsB).
