# Documentation

[ACP Gateway](../README.md) · [По-русски](../README.ru.md) · [Offline demo](index.html) · [Project status](project-status.md) · [Roadmap](../road-map.md)

Start with the installation guide for your deployment. Setup guides explain
how to operate the product; item journals record decisions and verification.
Historical documents are not current installation instructions.

## Install and connect

| Task | Guide |
| --- | --- |
| Install via uv/PyPI: Ubuntu dispatcher + Windows/Hermes | [Step-by-step guide (Russian)](setup/self-install-pypi.ru.md) |
| Use the interactive setup sections | [Setup and CLI menu](setup/interactive.md) |
| Connect a PC using a domain name | [Server address and pairing routes](setup/connector-pairing.md#connecting-by-domain-name), [по-русски](setup/self-install-pypi.ru.md#подключение-по-домену) |
| Connect a Windows PC | [Windows connector](setup/windows-connector.md) |
| Deploy a native VPS dispatcher with Hermes PCs | [Native deployment (Russian)](setup/vps-native-hermes.ru.md) |
| Use Docker for a dispatcher and Linux/WSL connectors | [VPS runbook](setup/vps-acceptance.md), [Russian](setup/vps-acceptance.ru.md) |
| Run the dispatcher in Docker behind the host's reverse proxy, or move a native dispatcher into Docker | [Docker dispatcher (Russian)](setup/vps-docker.ru.md) |
| Configure autostart | [Services](setup/service.md) |
| Upgrade to 0.3.0 | [Release notes](releases/0.3.0.md), [published files and checksums](releases/0.3.0-publication.md), [database backup and rollback (Russian)](setup/update-0.3.0.ru.md) |
| Pair a personal browser on the development branch | [WebView](setup/webview.md), [по-русски](setup/webview.ru.md) |
| Connect through trusted neighbors on the development branch | [Connector mesh](setup/mesh.md), [по-русски](setup/mesh.ru.md), [0.5.0 notes](releases/0.5.0.md) |
| Recover after an interruption on the reliability branch | [Verify the PC result](setup/result-recovery.md), [по-русски](setup/result-recovery.ru.md) |
| Read a PC report on Android while the dispatcher is offline | [Android controller](setup/android-lan.md), [по-русски](setup/android-lan.ru.md) |
| Check whether a phone and another device can use the same local link | [Radio comparison](setup/radio-study.md), [по-русски](setup/radio-study.ru.md) |
| Agree on device roles and revoke membership offline on the dynamic mesh branch | [Device groups](setup/mesh-groups.md), [по-русски](setup/mesh-groups.ru.md) |
| Approve a discovery key on two paired computers | [Pair consent](setup/mesh-links.md), [по-русски](setup/mesh-links.ru.md) |
| Enable a confirmed group pair for one LAN hop | [Use your own relay](setup/mesh-group-lan.md), [по-русски](setup/mesh-group-lan.ru.md) |
| Choose between two approved relays without extra probes | [Adaptive fallbacks](setup/mesh-adaptive.md), [по-русски](setup/mesh-adaptive.ru.md) |
| Find a pinned neighbor after its local IP changes on the dynamic mesh branch | [LAN discovery](setup/mesh-lan.md), [по-русски](setup/mesh-lan.ru.md) |
| Save test counters on a disconnected PC on the dynamic mesh branch | [One local task](setup/offline.md), [по-русски](setup/offline.ru.md) |
| Use two computers without a dispatcher on the dynamic mesh branch | [One shared report](setup/offline-share.md), [по-русски](setup/offline-share.ru.md) |
| Ask for one run and decide on the original PC | [Local confirmation](setup/offline-confirm.md), [по-русски](setup/offline-confirm.ru.md) |
| Check a selected Goose or Hermes endpoint on your other PC | [One agent check](setup/offline-agent.md), [по-русски](setup/offline-agent.ru.md) |
| Deliver one test report when WSS returns | [Offline delivery](setup/offline-delivery.md), [по-русски](setup/offline-delivery.ru.md) |
| Send a saved agent check to the dispatcher | [Agent check delivery](setup/offline-agent-delivery.md), [по-русски](setup/offline-agent-delivery.ru.md) |
| Prepare for a local process crash or roll back schema 18 | [Dispatcher standby](setup/standby.md), [по-русски](setup/standby.ru.md) |
| Browse tasks, grant local readers and use domain names | [Personal inbox](setup/client-hub.md), [по-русски](setup/client-hub.ru.md), [OpenAPI](client-v1.openapi.json) |
| Previous release 0.2.8 | [Release notes](releases/0.2.8.md), [publication and deployment](releases/0.2.8-publication.md) |
| Connector fixes in 0.2.6 | [Release notes](releases/0.2.6.md), [publication](releases/0.2.6-publication.md) |
| Historical upgrade to 0.2.3 / 0.2.2 | [0.2.3](setup/update-0.2.3.ru.md), [0.2.2](setup/update-0.2.2.ru.md) |
| Updates out of the box (since 0.2.2) | [Normal setup and first start](setup/updates-out-of-box.md) |
| Telegram updates in the 0.2.1 manual opt-in path | [Independent updater setup](setup/remote-updates.md) |
| Update, inspect or recover an installation | [Maintenance](setup/maintenance.md) |

## Use and troubleshoot

| Task | Guide |
| --- | --- |
| Telegram bot, commands and approval controls | [Telegram](setup/telegram.md), [памятка на русском](setup/telegram-operations.ru.md) |
| Telegram delivery and status recovery | [Delivery and recovery](setup/telegram-recovery.md) |
| CLI and local HTTP/SSE API | [Gateway](setup/gateway.md) |
| Expose agents to Hermes through MCP | [Hermes MCP](setup/hermes.md) |
| Connect existing Hermes Desktop | [Hermes attach](setup/hermes-attach.md) |
| Test the experimental managed Codex CLI adapter | [Codex managed](setup/codex-managed.md) |
| Test the experimental managed Claude Code CLI adapter | [Claude Code managed](setup/claude-code-managed.md) |
| Run a managed Codex/Claude CLI inside explicit WSL from Windows | [Managed agents in WSL](setup/windows-wsl-managed.md) |
| Configure a direct Goose connection | [Work Goose](setup/work-goose.md), [Goose attach](setup/goose-attach.md) |
| Discover agents and manage profiles from Telegram | [Agent onboarding and profiles](setup/telegram-agent-profiles.md) |
| Manage agent tools and host setup | [Host CLI](setup/host-cli.md) |
| Inspect health and logs | [Observability](setup/observability.md) |
| Configure request and history limits | [Rate limits](setup/rate-limits.md), [Retention](setup/retention.md) |

## Develop and verify

- [Development, tests and source builds](development.md).
- [Architecture](architecture.md): design and topology; historical target sections
  should be read together with [current project status](project-status.md).
- [Distribution formats](setup/distribution.md) and [standalone binaries](setup/binary.md).
- [Recorded-mock CLI laboratory](setup/cli-lab.md).
- [Acceptance checklist](setup/p48-acceptance.md),
  [Hermes VPS acceptance (Russian)](setup/vps-hermes-acceptance.ru.md).

## Plan and evidence

- [ACP in the unified AI business (Russian)](items/ai-business-strategy.ru.md):
  practicum, universal AI Assistant + agent and future remote-control reuse; not
  a delivered integration or a replacement for the current engineering queue.

- [Roadmap](../road-map.md): the single status board; the final section is the current queue.
- [Codex/Claude resumption checkpoint (Russian)](plans/p4.13-resumption.ru.md):
  shipped implementation, historical evidence and future native chat list/attach.
- [Work mode for remote development P4.13.1 (Russian)](plans/p4.13-work-mode.ru.md):
  implemented safe/work profiles, native auto mode and cancel/resume; acceptance provisionally closed.
- [Decision journal](../road-notes.md): dated findings and owner decisions.
- [Future AI-agent practicum and business brief (Russian)](items/business-practicum.ru.md):
  approved educational concept, pilot gates and open economics; not a launched
  service, a sales commitment or a change to the implementation queue.
- [Connector-first pairing P4.17 (Russian)](items/connector-pairing.ru.md) and its
  [technical plan (Russian)](plans/p4.17-connector-pairing.ru.md): implemented in 0.2.2; acceptance provisionally closed on 2026-10-27.
- [Updates out of the box P4.15.1 (Russian)](items/updates-out-of-box.ru.md): delivered in 0.2.2; shipped updater acceptance provisionally closed, remaining features tracked in P4.19.
- [Agent onboarding P4.18 (Russian)](items/agent-onboarding.ru.md): shipped discovery; acceptance provisionally closed.
- [Operational improvements P4.19 (Russian)](items/ops-improvements.ru.md): completed ACL/CI fixes and open work.
- [VK channel](items/vk-bot.ru.md) and [Goose alternative](items/goose-alternative.ru.md):
  future requirements, not current runtime support.
- [Telegram implementation and checks (Russian)](items/telegram-ui.ru.md).
- [Planned Telegram usability improvements: P2.4 (Russian)](items/telegram-usability.ru.md).
- [Project review and verified fixes (Russian)](items/project-review-2026-10-14.ru.md).
- [Delivery and update evidence (Russian)](items/p48-delivery-plan.ru.md).
- [Dispatcher/connector updates from Telegram: development stages (Russian)](items/remote-connector-management.ru.md).
- [User/workspace ownership](items/dispatcher-accounts-and-dialogues.ru.md),
  [scenarios](items/scenarios-and-schedules.ru.md),
  [client API/mobile](items/client-api-and-mobile.ru.md),
  [harness adapters](items/connector-harness-adapters.ru.md): requirements and evidence
  in Russian; managed Codex/Claude are shipped, additional integrations remain proposals.

## Historical references

- [Frozen 0.2.0rc1 installation guide (Russian)](setup/self-install-0.2.0rc1.ru.md):
  applies to that artifact only.
- [Original project plan (Russian)](archive/2026-10-06-initial-plan.md).
- [README before the 2026-10-14 cleanup](archive/2026-10-14-readme.md):
  retained for provenance, not for installation.

Keep the root README short. Put operational instructions in `setup/`, current
implementation evidence and future items in `items/`, and superseded material
in `archive/`. Keep roadmap and journal entry points at their established root
paths so existing links and workflows continue to work.
